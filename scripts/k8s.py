"""The platform on a Kubernetes cluster on this machine (INFRA-F04 to F07, DEV-F13).

    make k8s-up       # cluster, mesh, Vault, KEDA, Argo CD, signed images, and then Argo CD installs what is committed in git
    make k8s-check    # encryption between services, secrets, scaling, network rules
    make k8s-down     # removes the cluster and its registry; the compose stacks are not touched

Everything stays in this project: tools in .tools/, keys and access in .k8s/ (both ignored by git). Your own ~/.kube/config is not
used or changed. The cluster needs about 14 GB of memory for Docker, so stop the compose stacks first."""

import argparse
import base64
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
HOME = ROOT / ".k8s"
NS, CLUSTER, REGISTRY, GIT = (
    "agent-platform",
    "agent-platform",
    "agent-platform-registry",
    "agent-platform-git",
)
REGISTRY_PORT = 18250
CHART = "deploy/helm/agent-platform"
OURS = {"agent-platform:dev": "agent-platform", "agent-platform-sandbox:dev": "agent-platform-sandbox"}
GATEWAY_API = "https://github.com/kubernetes-sigs/gateway-api/releases/download/v1.4.1/standard-install.yaml"
CHARTS = {  # release: (chart, repository, version, namespace, values)
    "vault": ("vault", "https://helm.releases.hashicorp.com", "0.35.0", "vault", {
        "injector": {"enabled": False}, "server": {"dataStorage": {"size": "1Gi"}, "resources": {"limits": {"memory": "256Mi"}}}}),
    "vso": ("vault-secrets-operator", "https://helm.releases.hashicorp.com", "2.0.0", "vault", {
        "defaultVaultConnection": {"enabled": True, "address": "http://vault.vault.svc:8200"}}),
    "keda": ("keda", "https://kedacore.github.io/charts", "2.21.2", "keda", {}),
    "argocd": ("argo-cd", "https://argoproj.github.io/argo-helm", "10.20.14", "argocd", {
        "dex": {"enabled": False}, "notifications": {"enabled": False}, "applicationSet": {"replicas": 0},
        "configs": {"params": {"server.insecure": True}, "cm": {"timeout.reconciliation": "30s"}}}),
}  # fmt: skip
ENV = os.environ | {
    "PATH": f"{ROOT / '.tools'}:{os.environ['PATH']}", "KUBECONFIG": str(HOME / "config"), "HELM_CONFIG_HOME": str(HOME / "helm"),
    "HELM_CACHE_HOME": str(HOME / "helm-cache"), "HELM_DATA_HOME": str(HOME / "helm-data"), "COSIGN_YES": "true",
}  # fmt: skip


def run(
    *args: str, stdin: str | bytes | None = None, ok: bool = False, env: dict[str, str] | None = None
) -> str:
    raw = stdin.encode() if isinstance(stdin, str) else stdin
    done = subprocess.run(args, input=raw, capture_output=True, env=ENV | (env or {}), cwd=ROOT)
    if done.returncode and not ok:
        sys.exit(f"{' '.join(args[:6])}: {(done.stderr or done.stdout).decode()[-2500:]}")
    return done.stdout.decode()


def kubectl(*args: str, **kw: Any) -> str:
    return run("kubectl", *args, **kw)


def apply(*things: dict[str, Any]) -> None:
    kubectl("apply", "--server-side", "--force-conflicts", "-f", "-", stdin=yaml.safe_dump_all(things))


def say(text: str) -> None:
    print(f"[{time.monotonic() - STARTED:4.0f} s] {text}", flush=True)


STARTED = time.monotonic()


# ---- The cluster and what every platform on it needs ----


def cluster() -> None:
    HOME.mkdir(mode=0o700, exist_ok=True)
    if CLUSTER not in run("kind", "get", "clusters").split():
        run("kind", "create", "cluster", "--config", "deploy/k8s/kind.yaml", "--wait", "120s")
    run("kind", "export", "kubeconfig", "--name", CLUSTER)
    for name, args in (
        (REGISTRY, ["-p", f"127.0.0.1:{REGISTRY_PORT}:5000", "registry:2.8.3"]),
        # Argo CD reads git. This project has no server for it yet, so a small one offers the local repository, read-only.
        (GIT, ["-v", f"{ROOT / '.git'}:/repo/agent-platform.git:ro", "--entrypoint", "git", "alpine/git:2.49.1", "-c", "safe.directory=*",
               "daemon", "--reuseaddr", "--export-all", "--base-path=/repo", "/repo"]),
    ):  # fmt: skip
        if not run("docker", "ps", "-aq", "-f", f"name=^{name}$").strip():
            run(
                "docker",
                "run",
                "-d",
                "--restart",
                "unless-stopped",
                "--name",
                name,
                "--network",
                "kind",
                "-m",
                "256m",
                *args,
            )
        run("docker", "start", name)
    # The node fetches localhost:18250/… from the registry container.
    hosts = f'[host."http://{REGISTRY}:5000"]\n'
    node, folder = f"{CLUSTER}-control-plane", f"/etc/containerd/certs.d/localhost:{REGISTRY_PORT}"
    run(
        "docker",
        "exec",
        "-i",
        node,
        "sh",
        "-c",
        f"mkdir -p {folder} && cat > {folder}/hosts.toml",
        stdin=hosts,
    )


def images() -> dict[str, str]:
    """Ours go through a registry: scanned, listed, signed, and then used by digest. Others are copied from this machine."""
    if not (HOME / "cosign.key").exists():
        (HOME / "cosign.password").write_text(secrets.token_hex(24))
        (HOME / "cosign.password").chmod(0o600)
        run("cosign", "generate-key-pair", "--output-key-prefix", str(HOME / "cosign"), env=signing())
    out = {}
    for local, name in OURS.items():
        ref = f"localhost:{REGISTRY_PORT}/{name}"
        run("docker", "tag", local, f"{ref}:dev")
        run("docker", "push", "-q", f"{ref}:dev")
        found = json.loads(run("docker", "image", "inspect", f"{ref}:dev"))[0]["RepoDigests"]
        out[local] = pinned = next(d for d in found if d.startswith(f"{ref}@"))
        parts = HOME / f"{name}.spdx.json"
        run(
            "syft",
            "scan",
            f"registry:{pinned}",
            "-q",
            "-o",
            f"spdx-json={parts}",
            env={"SYFT_REGISTRY_INSECURE_USE_HTTP": "true"},
        )
        quiet = [
            "--tlog-upload=false",
            "--use-signing-config=false",
            "--allow-http-registry",
        ]  # no public log: the images are private
        run("cosign", "sign", "--key", str(HOME / "cosign.key"), *quiet, pinned, env=signing())
        run(
            "cosign",
            "attest",
            "--key",
            str(HOME / "cosign.key"),
            "--type",
            "spdxjson",
            "--predicate",
            str(parts),
            *quiet,
            pinned,
            env=signing(),
        )
        verify(pinned)
    node = f"{CLUSTER}-control-plane"
    there = run("docker", "exec", node, "ctr", "-n", "k8s.io", "images", "ls", "-q")
    values = yaml.safe_load((ROOT / CHART / "generated.yaml").read_text())["services"]
    for image in sorted({s["image"] for s in values.values()} - OURS.keys()):
        if image.split("/")[-1].split("@")[0] in there:
            continue
        if run("docker", "image", "inspect", image, ok=True).strip() in ("", "[]"):
            run("docker", "pull", "-q", image)
        with subprocess.Popen(["docker", "save", image], stdout=subprocess.PIPE) as save:
            into = ["docker", "exec", "-i", node, "ctr", "-n", "k8s.io", "images", "import", "--local", "-"]
            done = subprocess.run(into, stdin=save.stdout, capture_output=True)
        if (
            done.returncode
        ):  # an image kept in several parts cannot be copied this way; the node then fetches it itself
            say(f"{image}: the cluster downloads it ({done.stderr.decode().strip()[-120:]})")
    return out


def signing() -> dict[str, str]:
    return {"COSIGN_PASSWORD": (HOME / "cosign.password").read_text()}


def verify(image: str) -> None:
    run(
        "cosign",
        "verify",
        "--key",
        str(HOME / "cosign.pub"),
        "--insecure-ignore-tlog=true",
        "--allow-http-registry",
        image,
    )


def mesh() -> None:
    kubectl("apply", "--server-side", "-f", GATEWAY_API)
    if not kubectl("get", "deploy", "-n", "linkerd", "-o", "name", ok=True):
        kubectl("apply", "--server-side", "-f", "-", stdin=run("linkerd", "install", "--crds"))
        kubectl(
            "apply",
            "--server-side",
            "-f",
            "-",
            stdin=run("linkerd", "install", "--set", "proxy.nativeSidecar=true"),
        )
    kubectl("rollout", "status", "-n", "linkerd", "deploy", "--timeout=300s")
    meshed = {"linkerd.io/inject": "enabled"}
    only = {
        "config.linkerd.io/default-inbound-policy": "all-authenticated"
    }  # a caller without a mesh identity is refused
    for name, notes in ((NS, meshed | only), ("keda", meshed), ("vault", {}), ("argocd", {})):
        apply({"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": name, "annotations": notes}})


def charts() -> None:
    for release, (chart, repo, version, ns, values) in CHARTS.items():
        with tempfile.NamedTemporaryFile("w", suffix=".yaml") as f:
            yaml.safe_dump(values, f)
            f.flush()
            run(
                "helm",
                "upgrade",
                "--install",
                release,
                chart,
                "--repo",
                repo,
                "--version",
                version,
                "-n",
                ns,
                "-f",
                f.name,
            )


# ---- Secrets: made here once, kept in Vault, never in a file that git sees ----


def vault(*args: str, stdin: str | None = None, token: str = "", ok: bool = False) -> str:
    return kubectl("exec", "-i", "-n", "vault", "vault-0", "--", "sh", "-c", 'read -r VAULT_TOKEN; export VAULT_TOKEN; exec vault "$@"', "sh", *args,
                   stdin=f"{token}\n{stdin or ''}", ok=ok)  # fmt: skip


def fresh_secrets() -> dict[str, str]:
    with tempfile.TemporaryDirectory() as folder:
        file = Path(folder) / "env"
        run(sys.executable, "scripts/gen_env.py", str(file))
        made = dict(line.split("=", 1) for line in file.read_text().splitlines() if "=" in line)
    mine = ROOT / ".env"
    own = (
        dict(line.split("=", 1) for line in mine.read_text().splitlines() if "=" in line)
        if mine.exists()
        else {}
    )
    return made | {k: own[k] for k in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY") if own.get(k)}


def fill_vault() -> None:
    kubectl("wait", "-n", "vault", "pod/vault-0", "--for=jsonpath={.status.phase}=Running", "--timeout=300s")
    keys = HOME / "vault.json"
    for _ in range(60):
        state = vault("status", "-format=json", ok=True)
        if state:
            break
        time.sleep(2)
    now = json.loads(state)
    if not now["initialized"]:
        text = vault("operator", "init", "-key-shares=1", "-key-threshold=1", "-format=json")
        keys.touch(mode=0o600)
        keys.write_text(text)
    opened = json.loads(keys.read_text())
    root = opened["root_token"]
    if json.loads(vault("status", "-format=json", ok=True))["sealed"]:
        vault("operator", "unseal", opened["unseal_keys_b64"][0])
    if "kv/" not in json.loads(vault("secrets", "list", "-format=json", token=root)):
        vault("secrets", "enable", "-path=kv", "kv-v2", token=root)
    if "kubernetes/" not in json.loads(vault("auth", "list", "-format=json", token=root)):
        vault("auth", "enable", "kubernetes", token=root)
    vault("write", "auth/kubernetes/config", "kubernetes_host=https://kubernetes.default.svc", token=root)
    vault(
        "policy", "write", NS, "-", token=root, stdin=f'path "kv/data/{NS}/*" {{ capabilities = ["read"] }}\n'
    )
    vault("write", f"auth/kubernetes/role/{NS}", "bound_service_account_names=default", f"bound_service_account_namespaces={NS}",
          f"policies={NS}", "audience=vault", "ttl=10m", token=root)  # fmt: skip
    saved = vault("kv", "get", "-format=json", f"kv/{NS}-all", token=root, ok=True)
    have = json.loads(saved)["data"]["data"] if saved else {}
    every = fresh_secrets() | have
    vault("kv", "put", f"kv/{NS}-all", "-", token=root, stdin=json.dumps(every))
    made = yaml.safe_load((ROOT / CHART / "generated.yaml").read_text())
    needs = {n: s["secrets"] for n, s in (made["services"] | made["jobs"]).items() if s.get("secrets")}
    needs |= {"scaler": ["DB_PW_SCALER"], "agent-operator": ["SVC_KEY_OPERATOR"]}
    for name, keys_ in needs.items():
        vault("kv", "put", f"kv/{NS}/{name}", "-", token=root, stdin=json.dumps({k: every[k] for k in keys_}))


# ---- The platform, by Argo CD from git ----


def platform(pins: dict[str, str]) -> None:
    kubectl("rollout", "status", "-n", "argocd", "deploy", "--timeout=300s")
    branch = run("git", "rev-parse", "--abbrev-ref", "HEAD").strip()
    if run("git", "status", "--porcelain", "--", "deploy", "docker-compose.yml").strip():
        say(
            "careful: deploy/ has changes that are not committed, and Argo CD installs only what is committed"
        )
    source = {
        "repoURL": f"git://{GIT}/agent-platform.git", "targetRevision": branch, "path": CHART,
        "helm": {"valueFiles": ["values.yaml", "generated.yaml"], "valuesObject": {"images": pins}},
    }  # fmt: skip
    policy = {
        "automated": {"prune": True, "selfHeal": True},
        "syncOptions": ["ServerSideApply=true"],
        "retry": {"limit": 5},
    }
    # KEDA decides about the number of runtimes, not git.
    differ = [
        {"group": "apps", "kind": "Deployment", "name": "agent-runtime", "jsonPointers": ["/spec/replicas"]}
    ]
    apply({
        "apiVersion": "argoproj.io/v1alpha1", "kind": "Application", "metadata": {"name": NS, "namespace": "argocd"},
        "spec": {"project": "default", "source": source, "destination": {"server": "https://kubernetes.default.svc", "namespace": NS},
                 "syncPolicy": policy, "ignoreDifferences": differ},
    })  # fmt: skip
    for _ in range(300):
        app = json.loads(kubectl("get", "application", NS, "-n", "argocd", "-o", "json")).get("status", {})
        sync, health = app.get("sync", {}).get("status"), app.get("health", {}).get("status")
        if (sync, health) == ("Synced", "Healthy"):
            return say(f"Argo CD: {sync}, {health}, commit {app['sync']['revision'][:7]}")
        time.sleep(3)
    said = app.get("operationState", {}).get("message", "") or json.dumps(app.get("conditions", []))
    pods = kubectl("get", "pods", "-n", NS, "--no-headers")
    sys.exit(
        f"not ready after 15 minutes: {sync}, {health}. {said}\n"
        + "\n".join(p for p in pods.splitlines() if "Running" not in p)
    )


def seed() -> None:
    kubectl("delete", "job", "seed-now", "-n", NS, "--ignore-not-found")
    kubectl("create", "job", "seed-now", "--from=cronjob/seed", "-n", NS)
    for _ in range(200):
        job = json.loads(kubectl("get", "job", "seed-now", "-n", NS, "-o", "json"))["status"]
        if job.get("succeeded"):
            return
        if any(c["type"] == "Failed" and c["status"] == "True" for c in job.get("conditions", [])):
            break
        time.sleep(3)
    sys.exit(
        "seeding failed: " + kubectl("logs", "-n", NS, "job/seed-now", "-c", "seed", "--tail=30", ok=True)
    )


def up() -> None:
    run("sh", "deploy/k8s/tools.sh")
    for step in (cluster, mesh):
        step()
        say(f"{step.__name__} ready")
    pins = images()
    say("images signed, checked and in the cluster")
    charts()
    say("Vault, KEDA and Argo CD installed")
    fill_vault()
    say("secrets are in Vault")
    platform(pins)
    seed()
    password = base64.b64decode(
        kubectl(
            "get", "secret", "-n", "argocd", "argocd-initial-admin-secret", "-o", "jsonpath={.data.password}"
        )
    )
    (HOME / "argocd.password").write_bytes(password)
    (HOME / "argocd.password").chmod(0o600)
    say(
        "ready. Portal: https://localhost:18243/demo/home.html (a certificate of this machine's own, so the browser asks once)"
    )
    print(
        "Argo CD: make k8s-argocd, then http://localhost:18246 (admin, password in .k8s/argocd.password)\nkubectl: export KUBECONFIG=.k8s/config"
    )


def down() -> None:
    run("kind", "delete", "cluster", "--name", CLUSTER)
    for name in (REGISTRY, GIT):
        run("docker", "rm", "-f", "-v", name, ok=True)
    for file in ("vault.json", "argocd.password"):
        (HOME / file).unlink(missing_ok=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("what", choices=["up", "down", "seed", "platform"])
    {"up": up, "down": down, "seed": seed, "platform": lambda: platform(images())}[p.parse_args().what]()
