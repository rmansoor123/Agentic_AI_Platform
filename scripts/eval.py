"""CLI for eval-service: python scripts/eval.py AGENT [AGENT ...] [--concurrency N]. Agents run one after another."""

import argparse
import os
import sys
import time

import httpx

p = argparse.ArgumentParser()
p.add_argument("agents", nargs="+")
p.add_argument("--concurrency", type=int, default=3)
p.add_argument(
    "--dataset", default="support-regression@latest", help="several: separate with commas, one for each agent"
)
a = p.parse_args()
identity = f"http://127.0.0.1:{os.environ.get('PORT_IDENTITY', '18001')}"
evals = f"http://127.0.0.1:{os.environ.get('PORT_EVAL', '18010')}"


def headers() -> dict[str, str]:
    r = httpx.post(
        identity + "/v1/dev/token", json={"org_id": "org_demo", "user_id": "usr_admin"}
    ).raise_for_status()
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


worst = 1.0
for agent in a.agents:
    body = {"agent": agent, "dataset": a.dataset, "concurrency": a.concurrency}
    run = httpx.post(evals + "/v1/runs", json=body, headers=headers()).raise_for_status().json()["run_id"]
    while (out := httpx.get(f"{evals}/v1/runs/{run}", headers=headers()).raise_for_status().json())[
        "status"
    ] == "running":
        time.sleep(2)
    print(f"\n{agent}  {out['status']}  {run}")
    for k, v in out["metrics"].items():
        print(f"  {k:28}{v}")
    for r in out["results"]:
        if not r["passed"]:
            print(
                f"  FAIL {r['case_id']}: {'; '.join(r['failures'])}\n       said: {r['answer'][:240]!r}\n       trace: {r['trace_ids']}"
            )
    worst = min(worst, out["metrics"].get("task_success", 0))
sys.exit(worst < 0.9)
