"""Prints how well search finds the right sections, asking each question as written and split into its parts (KNOW-F09, F11)."""

import sys

import httpx
from redteam import port, token

rows = []
for rewrite in (False, True):
    headers = {"Authorization": f"Bearer {token()}"}
    r = httpx.post(
        port("PORT_EVAL", 18010) + "/v1/retrieval", json={"rewrite": rewrite}, headers=headers, timeout=180
    )
    out = r.raise_for_status().json()
    rows.append(out)
    print(f"{'split into parts' if rewrite else 'as written':18}{out['metrics']}")
print(f"{rows[1]['dataset']}, collection versions {rows[1]['index_versions']}")
for miss in rows[1]["misses"]:
    print(f"  {miss['case_id']} missed {', '.join(miss['missing'])}")
sys.exit(rows[1]["metrics"]["recall_at_5"] < 0.85)
