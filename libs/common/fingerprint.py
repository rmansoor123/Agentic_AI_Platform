"""What a security reviewer approves about a tool, as one hash. A changed description or schema needs a new review, because
a model follows a tool's description (TRUST-F32)."""

import hashlib
import json
from typing import Any

SEEN = ("name", "description", "input_schema", "output_fields", "risk_tier")


def fingerprint(tool: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps({k: tool[k] for k in SEEN}, sort_keys=True).encode()).hexdigest()
