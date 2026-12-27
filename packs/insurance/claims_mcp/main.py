"""The tool server of the insurance pack, made with the kit. It reads; it changes nothing."""

from pathlib import Path
from typing import Any

import yaml
from common.errors import PlatformError
from mcp_kit.server import Call, Tool, serve

PACK = Path(__file__).parents[1]
CLAIMS: dict[str, list[dict[str, Any]]] = yaml.safe_load((PACK / "claims.yaml").read_text())
SAMPLE = "pol_ines"  # evals play made-up customers, who all see this policyholder's claims


def claims_of(call: Call) -> list[dict[str, Any]]:
    return CLAIMS.get(SAMPLE if call.claims.dry_run else call.claims.subtenant_id or "", [])


async def find_claims(args: dict[str, Any], call: Call) -> dict[str, Any]:
    return {
        "claims": [
            {k: c[k] for k in ("claim_id", "kind", "status", "reported_on")}
            | {"number_of_missing_documents": len(c["missing_documents"])}
            for c in claims_of(call)
        ]
    }


async def get_claim(args: dict[str, Any], call: Call) -> dict[str, Any]:
    """Somebody else's claim looks exactly like one that does not exist."""
    found = next((c for c in claims_of(call) if c["claim_id"] == args["claim_id"]), None)
    if found is None:
        raise PlatformError("NOT_FOUND", "no such claim")
    return found


RUN = {"find_claims": find_claims, "get_claim": get_claim}
TOOLS = [
    Tool(name, t["description"], RUN[name], t["properties"])
    for t in yaml.safe_load((PACK / "tools.yaml").read_text())
    if (name := t["name"].split(".")[1])
]
app = serve({"insurance-claims": TOOLS})
