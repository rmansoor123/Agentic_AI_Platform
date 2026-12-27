"""Checks of the platform on the local cluster (INFRA-F04 to F07, DEV-F13, TRUST-F23, XC-SEC-04). `make k8s-check` after `make k8s-up`.

Each line is something that was tried on the running cluster, not something read from a file. The report is reports/k8s.md."""

import base64
import json
import ssl
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import yaml
from schemas.templates import Answers, build

from scripts.k8s import CHART, NS, OURS, kubectl, run, vault, verify

EDGE = "https://localhost:18243"


def local_ca() -> ssl.SSLContext:
    """The certificate authority of the edge: read from its pod, so the check is a real one."""
    pem = kubectl(
        "exec",
        "-n",
        NS,
        "deploy/edge",
        "-c",
        "edge",
        "--",
        "cat",
        "/data/caddy/pki/authorities/local/root.crt",
    )
    return ssl.create_default_context(cadata=pem)


def call(method: str, path: str, body: Any = None, token: str = "") -> Any:
    head = {"Content-Type": "application/json"} | ({"Authorization": f"Bearer {token}"} if token else {})
    data = None if body is None else json.dumps(body).encode()
    r = urllib.request.Request(EDGE + path, data=data, headers=head, method=method)
    try:
        with urllib.request.urlopen(r, timeout=180, context=local_ca()) as out:  # noqa: S310
            return json.loads(out.read())
    except urllib.error.HTTPError as exc:
        raise AssertionError(f"{method} {path}: {exc.code} {exc.read().decode()[:300]}") from exc


def sign_in(user: str = "usr_admin", subtenant: str | None = None) -> str:
    body = {"org_id": "org_demo", "user_id": user, "subtenant_id": subtenant}
    return str(call("POST", "/v1/dev/token", body)["access_token"])


def until(what: str, seconds: int, probe: Callable[[], Any]) -> Any:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if found := probe():
            return found
        time.sleep(3)
    raise AssertionError(f"{what}: not within {seconds} s")


def pods(app: str) -> list[dict[str, Any]]:
    listed = json.loads(kubectl("get", "pods", "-n", NS, "-l", f"app={app}", "-o", "json"))["items"]
    return [p for p in listed if not p["metadata"].get("deletionTimestamp")]


def our_image() -> str:
    return str(
        next(
            c["image"]
            for c in pods("registry-service")[0]["spec"]["containers"]
            if c["name"] == "registry-service"
        )
    )


def from_pod(url: str, labels: dict[str, str], mesh: bool) -> str:
    """What a new pod with these labels gets from this address: a status, or 'refused'."""
    name = f"probe-{uuid4().hex[:6]}"
    code = (
        "import urllib.request as u, urllib.error as e, time\n"
        "last = ''\n"
        "for _ in range(4):\n"
        "    try: last = str(u.urlopen(" + repr(url) + ", timeout=4).status); break\n"
        "    except e.HTTPError as x: last = str(x.code)\n"
        "    except Exception as x: last = 'refused'\n"
        "    time.sleep(2)\n"
        "print('RESULT', last)\n"
    )
    pod = {
        "apiVersion": "v1", "kind": "Pod",
        "metadata": {"name": name, "namespace": NS, "labels": labels, "annotations": {"linkerd.io/inject": "enabled" if mesh else "disabled"}},
        "spec": {"restartPolicy": "Never", "containers": [{"name": "probe", "image": our_image(), "command": ["python", "-c", code]}]},
    }  # fmt: skip
    kubectl("apply", "-f", "-", stdin=yaml.safe_dump(pod))
    try:
        out = until(
            name, 120, lambda: kubectl("logs", "-n", NS, name, "-c", "probe", ok=True).partition("RESULT ")[2]
        )
        return str(out).strip()
    finally:
        kubectl("delete", "pod", name, "-n", NS, "--wait=false")


# ---- The checks ----


def git_decides() -> str:
    app = json.loads(kubectl("get", "application", NS, "-n", "argocd", "-o", "json"))["status"]
    assert (app["sync"]["status"], app["health"]["status"]) == ("Synced", "Healthy"), app["sync"]
    assert app["sync"]["revision"] == run("git", "rev-parse", "HEAD").strip(), (
        "the cluster runs another commit"
    )
    kubectl("scale", "deploy/policy-service", "-n", NS, "--replicas=0")
    until("a change by hand is undone", 120, lambda: kubectl("get", "deploy/policy-service", "-n", NS, "-o", "jsonpath={.status.readyReplicas}") == "1")  # fmt: skip
    return f"commit {app['sync']['revision'][:7]} is what runs; a service switched off by hand came back"


def edge_is_encrypted() -> str:
    with urllib.request.urlopen(EDGE + "/demo/home.html", timeout=20, context=local_ca()) as r:  # noqa: S310
        assert r.status == 200
    try:
        urllib.request.urlopen(EDGE.replace("https", "http") + "/demo/home.html", timeout=10)
    except urllib.error.HTTPError as exc:
        assert exc.code == 400, exc.code
    except OSError:
        pass
    else:
        raise AssertionError("the edge answers without encryption")
    return "the portal opens with a checked certificate, and not without encryption"


def services_are_encrypted() -> str:
    """The proxies count their connections by themselves, with the identity of each caller."""
    seen, plain, callers = 0, [], set()
    for app in ("registry-service", "identity-service", "postgres", "mcp-gateway", "model-gateway"):
        pod = pods(app)[0]["metadata"]["name"]
        for line in run("linkerd", "diagnostics", "proxy-metrics", "-n", NS, f"po/{pod}").splitlines():
            if (
                not line.startswith("tcp_open_total{")
                or 'direction="inbound"' not in line
                or 'peer="src"' not in line
            ):
                continue
            port = line.partition('target_port="')[2].partition('"')[0]
            if port in ("4190", "4191", ""):  # the proxy's own health and metrics
                continue
            if 'tls="true"' in line:
                seen += int(float(line.rsplit(" ", 1)[1]))
                callers.add(line.partition('client_id="')[2].partition(".")[0])
            elif "no_identity" not in line and "not_provided_by_remote" not in line:
                plain.append(f"{app}: {line[:300]}")
    assert seen and not plain, plain[:3] or "no encrypted connection was counted"
    return (
        f"{seen} connections into 5 services, all encrypted, from {len(callers - {''})} different identities"
    )


def strangers_are_refused() -> str:
    url, member = "http://registry-service:8000/healthz", {"net/default": "true"}
    with ThreadPoolExecutor(3) as pool:
        inside, stranger, elsewhere = pool.map(
            lambda a: from_pod(url, *a), [(member, True), (member, False), ({"net/tools": "true"}, True)]
        )
    assert inside == "200", f"a proper caller got {inside}"
    assert stranger in ("refused", "403"), f"a caller without an identity got {stranger}"
    assert elsewhere == "refused", f"a pod of another network got {elsewhere}"
    return "a service pod gets in; one without a mesh identity does not, nor does one from another network"


def secrets_come_from_vault() -> str:
    names = [
        s["metadata"]["name"]
        for s in json.loads(kubectl("get", "vaultstaticsecrets", "-n", NS, "-o", "json"))["items"]
    ]

    values = set()
    for s in json.loads(kubectl("get", "secrets", "-n", NS, "-o", "json"))["items"]:
        if s["metadata"]["name"] in names:
            values |= {base64.b64decode(v).decode() for v in (s.get("data") or {}).values()}
    values = {v for v in values if len(v) > 11}
    assert len(names) > 10 and values, names
    written = run("helm", "template", CHART, "-f", f"{CHART}/generated.yaml")
    live = kubectl("get", "deploy,job,cronjob,configmap", "-n", NS, "-o", "yaml")
    found = sum(v in written or v in live for v in values)
    assert not found, f"{found} secret values are written in manifests"

    token = kubectl("create", "token", "default", "-n", NS, "--audience=vault").strip()
    login = json.loads(
        vault("write", "-format=json", "auth/kubernetes/login", f"role={NS}", "jwt=-", stdin=token)
    )
    denied = vault("kv", "get", f"kv/{NS}-all", token=login["auth"]["client_token"], ok=True)
    assert not denied, "a service can read everybody's secrets"
    return (
        f"{len(values)} secret values reach {len(names)} services from Vault; none of them is in a manifest"
    )


def images_are_signed() -> str:
    found = {
        c["image"]
        for p in json.loads(kubectl("get", "pods", "-n", NS, "-o", "json"))["items"]
        for c in p["spec"]["containers"]
        if any(n in c["image"] for n in OURS.values())
    }
    assert found and all("@sha256:" in i for i in found), found
    for image in found:
        verify(image)
    return f"{len(found)} images of ours run by digest, and each signature is good"


def an_agent_by_kubectl() -> str:
    name, token = f"from-kubectl-{uuid4().hex[:5]}", sign_in()
    made = build("support", Answers(
        name=name, goal="Answer questions about card readers from the help center", owner_team="support", accountable_user="pm@demo.example",
        cost_center="SC-20", in_scope=["error codes"], out_of_scope=["refunds"], collections=["help-center"], data_classes=["public"],
        instructions="Answer in one or two short sentences, using the help center for every fact."))  # fmt: skip
    definition = made["definition"]
    draft = {k: made[k] for k in ("definition", "prompts", "dataset")}
    assert call("POST", "/v1/portal/drafts", draft, token)["valid"]
    resource = {"apiVersion": "platform.internal/v1", "kind": "Agent", "metadata": {"name": name, "namespace": NS},
                "spec": {"definition": definition, "onDelete": "Retire"}}  # fmt: skip

    def status() -> dict[str, Any]:
        return dict(
            json.loads(kubectl("get", "agents.platform.internal", name, "-n", NS, "-o", "json")).get("status")
            or {}
        )

    started = time.monotonic()
    kubectl("apply", "-f", "-", stdin=yaml.safe_dump(resource))
    waiting = until("the operator answers", 60, lambda: status().get("phase") and status())
    assert waiting["phase"] == "WaitingForEvals", waiting
    gate = call("POST", "/v1/portal/gate", {"agent_version_id": waiting["versionId"]}, token)
    done = until("the evals", 240, lambda: (g := call("GET", f"/v1/portal/gate/{gate['gate_id']}", None, token))["status"] != "running" and g)  # fmt: skip
    assert done.get("decision") == "pass", done
    until("the agent is in service", 90, lambda: status().get("phase") == "Ready")
    took = time.monotonic() - started
    assert name in {a["name"] for a in call("GET", "/v1/portal/agents", None, token)}
    resource["spec"]["definition"] = definition | {"budgets": {"monthly_usd": -1, "warn_at": 0.8}}  # type: ignore[index]
    kubectl("apply", "-f", "-", stdin=yaml.safe_dump(resource))
    until(
        "a wrong definition is explained",
        60,
        lambda: status().get("phase") == "Invalid" and "monthly_usd" in status()["message"],
    )
    kubectl("delete", "agents.platform.internal", name, "-n", NS, "--timeout=60s")
    left = {a["name"]: a["status"] for a in call("GET", "/v1/portal/agents", None, token)}
    assert left.get(name, "retired") == "retired", left[name]
    return f"in service {took:.0f} s after kubectl apply, evals included; a wrong edit was explained; deleting retired it"


def runtimes_follow_the_queue() -> str:
    token = sign_in("usr_maria", "mer_maria_bakery")
    ask = {"text": "My reader shows error E-204, what do I do?", "channel": "web_chat"}
    count = lambda: len(pods("agent-runtime"))  # noqa: E731
    before, most, started = count(), 0, time.monotonic()
    with ThreadPoolExecutor(8) as pool:
        while time.monotonic() - started < 100 and most < 2:
            list(pool.map(lambda _: call("POST", "/v1/messages", ask, token), range(8)))
            most = max(most, count())
            time.sleep(3)
    assert most > before, f"still {most} runtime(s) after {time.monotonic() - started:.0f} s of load"
    up = time.monotonic() - started
    until("back to one runtime", 420, lambda: count() == before)
    return f"{before} runtime became {most} after {up:.0f} s of load, and {before} again when the queue was empty"


CHECKS: list[tuple[str, str, Callable[[], str]]] = [
    ("INFRA-F04", "Git decides what runs", git_decides),
    ("XC-SEC-04", "The way in is encrypted", edge_is_encrypted),
    ("DEV-F13", "An agent as a Kubernetes resource", an_agent_by_kubectl),
    ("INFRA-F06", "Services talk encrypted", services_are_encrypted),
    ("TRUST-F23", "Strangers are refused", strangers_are_refused),
    ("INFRA-F07", "Secrets come from Vault", secrets_come_from_vault),
    ("INFRA-F04", "Images are signed", images_are_signed),
    ("INFRA-F05", "More runtimes when the queue grows", runtimes_follow_the_queue),
]


def main() -> None:
    rows, bad = [], 0
    for rid, name, check in CHECKS:
        started = time.monotonic()
        try:
            said, ok = check(), True
        except (AssertionError, KeyError, SystemExit, OSError) as exc:
            said, ok = f"{type(exc).__name__}: {str(exc)[:600]}", False
        bad += not ok
        rows.append(f"| {rid} | {name} | {'ok' if ok else 'FAILED'} | {said.replace('|', '/')} |")
        print(
            f"{'ok    ' if ok else 'FAILED'} {name} ({time.monotonic() - started:.0f} s): {said}", flush=True
        )
    Path("reports").mkdir(exist_ok=True)
    head = f"# The platform on Kubernetes\n\n{datetime.now(UTC):%Y-%m-%d %H:%M} UTC, commit {run('git', 'rev-parse', '--short', 'HEAD').strip()}.\n\n"
    Path("reports/k8s.md").write_text(
        head + "| Requirement | Check | | What was seen |\n|---|---|---|---|\n" + "\n".join(rows) + "\n"
    )
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
