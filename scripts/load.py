"""Load test (INFRA-F10): 50 conversations at once with several agents, on made-up systems, and the times of section 11.4.

    make load                        # the running stack
    python scripts/load.py --users 50 --seconds 60

The model on this machine answers two questions at a time, so 50 people would only measure its queue. Every question here was asked
once before, and model-gateway gives the same answer again without the model. All else is the real path: sign-in, rules, guardrails,
memory, search, tools, storage, streaming. Services write how long they needed themselves (libs/common/timing.py); this script reads that."""

import argparse
import csv
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

TALKS = [
    ("merchant-support", "SCN-SHOP", {"user.role": "merchant_owner"}, "What does error E-204 on my reader mean?"),
    ("merchant-support", "SCN-SHOP", {"user.role": "merchant_owner"}, "How do I refund a sale from yesterday?"),
    ("merchant-support", "SCN-SHOP", {"user.role": "merchant_owner"}, "My printer stopped printing receipts."),
    ("sales-analysis", "SCN-SALES", {"user.role": "merchant_owner", "sales.dip": True}, "Why did my sales drop last week?"),
    ("sales-copilot", "SCN-COPILOT", {"user.role": "sales_rep"}, "Prep me for my meeting with Sunrise Cafe"),
]  # fmt: skip
# name, what it measures, target in ms (section 11.4 and the N-requirements)
TARGETS = [
    ("ORCH-N01", "orchestration per step, without models, tools and services", "step", 100),
    ("11.4", "platform per step, without models and tools", "step+service", 300),
    ("CTX-N01", "assembling the context, with its searches", "context", 300),
    ("MEM-N01", "memory search", "memory search", 100),
    ("KNOW-N01", "knowledge search with reranking", "knowledge search", 300),
    ("GW-N01", "added by model-gateway, without the model and the guardrail", "model_call", 30),
    ("TOOL-N01", "added by mcp-gateway, without the tool and the guardrail", "tool_call", 50),
    ("TRUST-N01", "one guardrail check", "guardrail", 150),
]


def at(service: str, port: int) -> str:
    return f"http://127.0.0.1:{os.environ.get(f'PORT_{service}', port)}"


def compose(*args: str) -> str:
    project = os.environ.get("STACK", "agent-platform")
    done = subprocess.run(
        ["docker", "compose", "-p", project, *args], capture_output=True, text=True, timeout=120
    )
    if done.returncode:
        raise SystemExit(done.stderr[-800:])
    return done.stdout


def sql(query: str) -> list[str]:
    out = compose(
        "exec", "-T", "postgres", "psql", "-U", "platform_owner", "-d", "platform", "-At", "-c", query
    )
    return out.splitlines()


def p95(values: list[float]) -> float:
    return statistics.quantiles(values, n=20)[-1] if len(values) > 1 else (values or [0.0])[0]


class Stack:
    def __init__(self) -> None:
        self.http = httpx.Client(timeout=200)
        self.admin = self.sign_in("usr_admin")

    def sign_in(self, user: str, subtenant: str | None = None) -> str:
        body = {"org_id": "org_demo", "user_id": user, "subtenant_id": subtenant}
        r = self.http.post(at("IDENTITY", 18001) + "/v1/dev/token", json=body)
        return str(r.raise_for_status().json()["access_token"])

    def call(self, method: str, url: str, body: Any = None, token: str | None = None, **headers: str) -> Any:
        r = self.http.request(
            method, url, json=body, headers={"Authorization": f"Bearer {token or self.admin}"} | headers
        )
        if r.is_error:
            raise SystemExit(f"{method} {url}: {r.status_code} {r.text[:400]}")
        return r.json()

    def switch(self, active: bool) -> None:
        """A hosted model must not be asked thousands of times. Off for the test, and on again afterwards."""
        body = {"level": "model", "target": "gpt-4o-mini", "active": active, "reason": "load test"}
        r = self.http.post(
            at("REGISTRY", 18002) + "/v1/kill-switch",
            json=body,
            headers={"Authorization": f"Bearer {self.admin}"},
        )
        if r.status_code not in (200, 404, 409):
            r.raise_for_status()

    def plan(self) -> dict[str, Any]:
        agents = {a["name"]: a["version_id"] for a in self.call("GET", at("REGISTRY", 18002) + "/v1/agents")}
        talks = [dict(zip(("agent", "scenario", "overrides", "text"), t, strict=True)) for t in TALKS]
        for t in talks:
            t["role"], t["overrides"] = (
                t["overrides"]["user.role"],
                {k: v for k, v in t["overrides"].items() if k != "user.role"},
            )
        maria = self.sign_in("usr_maria", "mer_maria_bakery")
        body = {"agent_version_id": agents["merchant-support"]}
        key = {"X-Service-Key": os.environ["SVC_KEY_CHANNEL"]}
        out = self.call("POST", at("IDENTITY", 18001) + "/v1/token:exchange", body, maria, **key)
        return {"admin": self.admin, "agent": out["access_token"], "versions": agents, "talks": talks}

    def warm(self, plan: dict[str, Any]) -> None:
        """Ask everything once, so that the answers are known."""
        for t in plan["talks"]:
            body = {"versions": [plan["versions"][t["agent"]]], "text": t["text"], "scenario": t["scenario"], "overrides": t["overrides"], "role": t["role"]}  # fmt: skip
            [seen] = self.call("POST", at("EVAL", 18010) + "/v1/playground", body)
            if seen.get("error"):
                raise SystemExit(f"{t['agent']}: {seen['error']}")
            print(f"  ready: {t['agent']}, {t['text']} ({seen['seconds']} s)", flush=True)


def timings(since: str) -> list[dict[str, Any]]:
    out = compose(
        "logs",
        "--no-log-prefix",
        "--since",
        since,
        "agent-runtime",
        "model-gateway",
        "mcp-gateway",
        "context-service",
    )
    return [json.loads(line) for line in out.splitlines() if line.startswith('{"timing"')]


def measure(plan: dict[str, Any], users: int, seconds: int, folder: str) -> dict[str, Any]:
    since = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    command = [
        sys.executable, "-W", "ignore", "-m", "locust", "-f", "scripts/locustfile.py", "--headless", "-u", str(users), "-r", "10",
        "-t", f"{seconds}s", "--stop-timeout", "60", "--csv", f"{folder}/load", "--only-summary",
    ]  # fmt: skip
    done = subprocess.run(
        command, env=os.environ | {"LOAD_PLAN": json.dumps(plan)}, capture_output=True, text=True
    )
    rows = {
        r["Name"]: r
        for r in csv.DictReader(Path(f"{folder}/load_stats.csv").open())
        if r["Name"] != "Aggregated"
    }
    failures = [r for r in csv.DictReader(Path(f"{folder}/load_failures.csv").open())]
    if not rows:
        raise SystemExit(done.stderr[-1500:])
    lines = timings(since)
    kind = lambda k: [x for x in lines if x["timing"] == k]  # noqa: E731
    seen = {
        "step": [x["own_ms"] for x in kind("step")],
        "step+service": [x["own_ms"] + x.get("service_ms", 0) for x in kind("step")],
        "context": [x["total_ms"] for x in kind("context")],
        "model_call": [x["own_ms"] for x in kind("model_call")],
        "tool_call": [x["own_ms"] for x in kind("tool_call")],
        "guardrail": [
            float(x) for x in sql(f"SELECT latency_ms FROM guardrail_events WHERE created_at >= '{since}'")
        ],
    }
    asked = [x for x in kind("model_call")]
    real = sum("provider_ms" in x for x in asked)
    return {"rows": rows, "failures": failures, "times": seen, "model_calls": len(asked), "model_asked": real}


def report(out: dict[str, Any], users: int, seconds: int) -> tuple[str, bool]:
    rows, ok = out["rows"], True
    talks = [r for n, r in rows.items() if n.startswith("whole answer")]
    count = sum(int(r["Request Count"]) for r in talks)
    bad = sum(int(r["Failure Count"]) for r in rows.values())
    text = [
        "# Load test", "",
        f"{datetime.now(UTC):%Y-%m-%d %H:%M} UTC. {users} users at once for {seconds} s: {count} conversations, {bad} failures.",
        f"{out['model_calls']} model questions, of which the model itself answered {out['model_asked']}; the others were known answers.", "",
        "| Requirement | What | Measured | p50 ms | p95 ms | Target ms | |", "|---|---|---|---|---|---|---|",
    ]  # fmt: skip
    for rid, what, key, target in TARGETS:
        if key in rows:
            n, mid, high = int(rows[key]["Request Count"]), float(rows[key]["50%"]), float(rows[key]["95%"])
        else:
            values = out["times"][key]
            n, mid, high = len(values), statistics.median(values or [0]), p95(values)
        good = n > 0 and high < target
        ok &= good
        text.append(
            f"| {rid} | {what} | {n} | {mid:.0f} | {high:.0f} | {target} | {'met' if good else 'MISSED'} |"
        )
    text += ["", "| Conversation | Count | p50 ms | p95 ms |", "|---|---|---|---|"]
    text += [
        f"| {n} | {r['Request Count']} | {r['50%']} | {r['95%']} |"
        for n, r in rows.items()
        if r["Type"] == "TALK"
    ]
    text += [""] + [
        f"- failed: {f['Name']}: {f['Error'][:200]} ({f['Occurrences']}x)" for f in out["failures"]
    ]
    return "\n".join(text) + "\n", ok and not bad and count > users


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--users", type=int, default=55)  # 50 in conversations, 5 asking single services
    p.add_argument("--seconds", type=int, default=60)
    p.add_argument("--out", default="reports/load.md")
    a = p.parse_args()
    stack, started = Stack(), time.monotonic()
    plan = stack.plan()
    stack.switch(True)
    try:
        stack.warm(plan)
        with tempfile.TemporaryDirectory() as folder:
            text, ok = report(measure(plan, a.users, a.seconds, folder), a.users, a.seconds)
    finally:
        stack.switch(False)
    Path(a.out).parent.mkdir(exist_ok=True)
    Path(a.out).write_text(text)
    print(text + f"\n{time.monotonic() - started:.0f} s; written to {a.out}")
    sys.exit(not ok)


if __name__ == "__main__":
    main()
