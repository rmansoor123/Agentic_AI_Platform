"""Audit entries for things that have no table of their own. Call it inside the transaction that does the thing."""

import json
from typing import Any

from common.auth import Claims
from common.ids import new_id


async def note(
    conn: Any, claims: Claims, kind: str, detail: dict[str, Any], trace_id: str | None = None
) -> str:
    event_id = new_id("aud")
    await conn.execute(
        "INSERT INTO audit_events (org_id, event_id, kind, actor, trace_id, detail) VALUES ($1,$2,$3,$4,$5,$6)",
        claims.org_id,
        event_id,
        kind,
        claims.sub,
        trace_id,
        json.dumps(detail),
    )
    return event_id
