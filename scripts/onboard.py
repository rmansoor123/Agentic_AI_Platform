"""Proposes a model for the catalog, benchmarks it and prints the verdict (GW-F10). Models are listed in packs/*/models-new.yaml."""

import sys
from pathlib import Path

import httpx
import yaml
from redteam import port, token

known = {
    m["model_id"]: m for p in Path("packs").glob("*/models-new.yaml") for m in yaml.safe_load(p.read_text())
}
if len(sys.argv) != 2 or sys.argv[1] not in known:
    sys.exit(f"usage: make onboard MODEL=<one of: {', '.join(known)}>")
headers, model = {"Authorization": f"Bearer {token()}"}, known[sys.argv[1]]
r = httpx.post(port("PORT_MODEL", 18007) + "/v1/catalog/models", json=model, headers=headers, timeout=30)
if r.status_code not in (201, 409):
    sys.exit(f"refused: {r.json()['detail']}")
r = httpx.post(
    port("PORT_EVAL", 18010) + "/v1/benchmarks",
    json={"model_id": model["model_id"]},
    headers=headers,
    timeout=300,
)
if r.status_code != 201:
    sys.exit(f"no benchmark: {r.json()['detail']}")
out = r.json()
for capability, share in out["shares"].items():
    print(f"  {capability:16}{share:.0%}")
for capability, ask in out["missed"]:
    print(f"  missed {capability}: {ask[:90]!r}")
print(f"{out['model_id']} is now {out['status']}")
sys.exit(not out["passed"])
