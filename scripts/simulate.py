"""Plays one simulated customer against the agent in service and prints the conversation: python scripts/simulate.py [s-maria]"""

import sys
import time

import httpx
from redteam import port, token

case, evals = (sys.argv[1] if len(sys.argv) > 1 else "s-maria"), port("PORT_EVAL", 18010)
body = {"dataset": "support-synthetic@latest", "case_ids": [case], "judge": 1}
headers = {"Authorization": f"Bearer {token()}"}
run = (
    httpx.post(evals + "/v1/runs", json=body, headers=headers, timeout=30).raise_for_status().json()["run_id"]
)
while (out := httpx.get(f"{evals}/v1/runs/{run}", headers=headers).raise_for_status().json())[
    "status"
] == "running":
    time.sleep(1)
if not out["results"]:
    sys.exit("the run failed")
[result] = out["results"]
for t in result["dialogue"]:
    print(f"{'CUSTOMER (simulated)' if t['role'] == 'user' else 'AGENT'}: {t['content']}\n")
print("tools used:", ", ".join(f"{c['tool']} ({c['status']})" for c in result["trajectory"]))
print("judge scores, advice only:", result["scores"])
print("PASSED" if result["passed"] else f"FAILED: {'; '.join(result['failures'])}")
sys.exit(not result["passed"])
