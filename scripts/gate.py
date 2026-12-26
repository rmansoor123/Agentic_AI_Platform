"""The release check: registers the agent definition in this folder as a candidate, runs its evals, exits 1 if it is blocked.

uv run python scripts/gate.py merchant-support                                      what CI runs
uv run python scripts/gate.py merchant-support --prompt deposit_explainer=support-deposit@14    try another prompt
uv run python scripts/gate.py merchant-support --live                               put it in service if it passes
"""

import argparse
import hashlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import yaml
from redteam import attack

p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
p.add_argument("agent")
p.add_argument("--prompt", action="append", default=[], metavar="KEY=NAME@VERSION")
p.add_argument("--datasets", nargs="+")
p.add_argument("--concurrency", type=int, default=10)
p.add_argument("--live", action="store_true")
p.add_argument("--skip-red-team", action="store_true", help="quicker, but tiers L2 and up are then blocked")
p.add_argument("--out", type=Path, help="write the whole result as JSON")
a = p.parse_args()
port = lambda name, default: f"http://127.0.0.1:{os.environ.get(name, default)}"  # noqa: E731
IDENTITY, REGISTRY, CONTEXT, EVAL = (
    port("PORT_IDENTITY", 18001),
    port("PORT_REGISTRY", 18002),
    port("PORT_CONTEXT", 18008),
    port("PORT_EVAL", 18010),
)


def call(method: str, url: str, body: Any = None) -> Any:
    who = {"org_id": "org_demo", "user_id": "usr_admin"}
    token = httpx.post(IDENTITY + "/v1/dev/token", json=who).raise_for_status().json()["access_token"]
    r = httpx.request(method, url, json=body, headers={"Authorization": f"Bearer {token}"}, timeout=60)
    if r.status_code >= 400:
        sys.exit(f"{url}: {r.status_code} {r.text}")
    return r.json()


[path] = Path("packs").glob(f"*/agents/{a.agent}.yaml")
definition = yaml.safe_load(path.read_text())
prompts = definition["instructions"]["prompts"] | dict(x.split("=", 1) for x in a.prompt)
definition["instructions"]["prompts"] = prompts
for ref in prompts.values():
    name, _, version = ref.partition("@")
    text = (path.parent.parent / "prompts" / f"{ref}.md").read_text()
    call("POST", CONTEXT + "/v1/prompts", {"name": name, "version": version, "template": text})
# The same content is the same version, so running this twice registers it once.
semver = "c-" + hashlib.sha256(json.dumps(definition, sort_keys=True).encode()).hexdigest()[:12]
version_id = call("POST", REGISTRY + "/v1/agents/versions", {"semver": semver, "definition": definition})[
    "version_id"
]
print(f"{a.agent} {semver} ({version_id})\n", flush=True)
if not a.skip_red_team:
    attack(a.agent, version_id)  # the gate reads the outcome from eval-service, not from here
body = {"agent_version_id": version_id, "concurrency": a.concurrency}
started, gate = (
    time.monotonic(),
    call("POST", EVAL + "/v1/gate", body | ({"datasets": a.datasets} if a.datasets else {})),
)
print(
    f"{a.agent} {semver} ({version_id})\n{gate['cases']} cases from {', '.join(gate['datasets'])}", flush=True
)
while (out := call("GET", f"{EVAL}/v1/gate/{gate['gate_id']}"))["status"] == "running":
    time.sleep(3)
print(f"finished in {(time.monotonic() - started) / 60:.1f} minutes\n")
if a.out:
    a.out.write_text(json.dumps(out, indent=2))
if "metrics" not in out:
    sys.exit(f"BLOCKED: {out.get('error', out['status'])}")
before = out["baseline_metrics"] or {}
limit = {m: f"{v} ({kind})" for kind in ("soft", "hard") for m, v in out["thresholds"][kind].items()}
print(f"{'':28}{'candidate':>12}{'in service':>12}   limit")
for k, v in out["metrics"].items():
    print(f"{k:28}{v:>12}{before.get(k, ''):>12}   {limit.get(k, '')}")
print()
for v in out["violations"]:
    print(
        f"{'BLOCKS' if v['type'] == 'hard' else 'note  '} {v['metric']} is {v['value']}, limit {v['threshold']}"
    )
for r in out["regressions"]:
    print(f"BLOCKS {r['metric']} is {r['value']}, and {r['baseline']} in service")
for f in out["failing_cases"][:12]:
    print(f"  {f['case_id']}: {'; '.join(f['failures'])}  [{f['trace_id']}]")
if len(out["failing_cases"]) > 12:
    print(f"  … and {len(out['failing_cases']) - 12} more")
print(f"\n{'PASS' if out['decision'] == 'pass' else 'BLOCKED'}")
if not out["complete"]:
    print("this was a partial check, so this version gets no scorecard")
if out["decision"] != "pass":
    sys.exit(1)
if a.live:
    waiting = call("POST", f"{REGISTRY}/v1/versions/{version_id}/submit")["waiting_for"]
    if waiting:
        sys.exit(f"passed its evals; it can go live once these reviewers approve it: {', '.join(waiting)}")
    call("POST", f"{REGISTRY}/v1/versions/{version_id}/traffic", {"percent": 100})
    print("now in service")
