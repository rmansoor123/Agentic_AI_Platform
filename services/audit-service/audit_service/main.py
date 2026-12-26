"""Reads the audit trail and proves nobody changed it. The database writes it, see migration 0013 (TRUST-F25)."""

import hashlib
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Annotated, Any

from common.audit import note
from common.auth import Claims, require_claims
from common.config import env
from common.errors import PlatformError
from common.service import create_app
from common.tenancy import TenantDB
from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field

from audit_service.timeline import reconstruct

db: TenantDB
SOURCES = {
    "policy_decisions": "decision_id",
    "tool_call_records": "call_id",
    "approval_requests": "request_id",
    "guardrail_events": "event_id",
    "kill_switches": "switch_id",
    "agent_identities": "version_id",
    "audit_events": "event_id",
    "scorecards": "scorecard_id",
    "experiments": "experiment_id",
}


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    global db
    db = await TenantDB.connect(env("DATABASE_URL"))
    yield
    await db.close()


async def ready() -> None:
    await db.ping()


app = create_app("audit-service", ready=ready, lifespan=lifespan)


def auditor(claims: Annotated[Claims, Depends(require_claims)]) -> Claims:
    if claims.actor or not {"platform_admin", "auditor"} & set(claims.roles):
        raise PlatformError("FORBIDDEN", "auditor role required")
    return claims


Auditor = Annotated[Claims, Depends(auditor)]


class Record(BaseModel):
    kind: str = Field(pattern=r"^[a-z][a-z_.]+$")
    trace_id: str | None = None
    detail: dict[str, Any] = {}


@app.post("/v1/records", status_code=201)
async def append(body: Record, claims: Auditor) -> dict[str, str]:
    async with db.tx(claims.org_id) as conn:
        return {"event_id": await note(conn, claims, body.kind, body.detail, body.trace_id)}


@app.get("/v1/traces/{trace_id}/audit")
async def timeline(trace_id: str, claims: Auditor) -> list[dict[str, Any]]:
    async with db.tx(claims.org_id) as conn:
        rows = await conn.fetch(
            "SELECT seq, kind, record_id, payload, hash, created_at FROM audit_log WHERE trace_id=$1 ORDER BY seq",
            trace_id,
        )
    if not rows:
        raise PlatformError("NOT_FOUND", "no audit entries for this trace")
    return [dict(r) | {"payload": json.loads(r["payload"])} for r in rows]


@app.get("/v1/interactions")
async def interactions(claims: Auditor) -> list[dict[str, Any]]:
    """The latest real conversations, to pick one from. No text."""
    async with db.tx(claims.org_id) as conn:
        rows = await conn.fetch(
            "SELECT r.trace_id, r.created_at, r.subtenant_id, r.status, r.outcome, a.name AS agent, v.semver AS version FROM runs r"
            " JOIN agent_versions v USING (org_id, version_id) JOIN agents a ON (a.org_id, a.agent_id) = (v.org_id, v.agent_id)"
            " WHERE NOT r.dry_run ORDER BY r.created_at DESC LIMIT 50"
        )
    return [dict(r) for r in rows]


@app.get("/v1/traces/{trace_id}/evidence")
async def evidence(trace_id: str, claims: Auditor) -> dict[str, Any]:
    """Everything recorded about one interaction, in order, with the versions that produced it (TRUST-F26).

    Reading it is itself recorded, because it shows what the customer wrote."""
    async with db.tx(claims.org_id) as conn:
        await conn.execute("SET LOCAL timezone = 'UTC'")
        pack = await reconstruct(conn, trace_id)
        await note(conn, claims, "evidence.viewed", {"trace_id": trace_id})
    body = json.dumps(pack, sort_keys=True, default=str)
    return pack | {
        "exported_by": claims.sub,
        "exported_at": datetime.now(UTC),
        "sha256": hashlib.sha256(body.encode()).hexdigest(),
    }


@app.get("/v1/verify")
async def verify_chain(claims: Auditor) -> dict[str, Any]:
    """Recomputes every hash, then compares each record with what was logged when it was written."""
    prev, expected, broken_at, head = "start", 1, None, None
    modified: list[str] = []
    missing: list[str] = []
    async with db.tx(claims.org_id) as conn:
        await conn.execute("SET LOCAL timezone = 'UTC'")
        async for r in conn.cursor(
            "SELECT seq, kind, record_id, payload::text AS body, prev_hash, hash FROM audit_log ORDER BY seq",
            prefetch=500,
        ):
            text = "|".join([prev, str(expected), r["kind"], r["record_id"], r["body"]])
            good = (r["seq"], r["prev_hash"], r["hash"]) == (
                expected,
                prev,
                hashlib.sha256(text.encode()).hexdigest(),
            )
            if not good:
                broken_at = r["seq"]
                break
            prev, expected, head = r["hash"], expected + 1, r["hash"]
        for table, key in SOURCES.items():
            rows = await conn.fetch(
                # Only columns that existed when the entry was written are compared.
                "WITH latest AS (SELECT DISTINCT ON (record_id) record_id, payload FROM audit_log WHERE kind=$1"  # noqa: S608
                f" ORDER BY record_id, seq DESC) SELECT l.record_id, t.{key} IS NULL AS gone FROM latest l"
                f" LEFT JOIN {table} t ON t.{key} = l.record_id WHERE t.{key} IS NULL OR l.payload <>"
                " (SELECT jsonb_object_agg(k, to_jsonb(t) -> k) FROM jsonb_object_keys(l.payload) k)",
                table,
            )
            missing += [f"{table}/{r['record_id']}" for r in rows if r["gone"]]
            modified += [f"{table}/{r['record_id']}" for r in rows if not r["gone"]]
    return {
        "ok": broken_at is None and not modified and not missing,
        "entries": expected - 1, "head": head, "broken_at": broken_at,
        "modified": modified[:100], "missing": missing[:100], "missing_count": len(missing),
    }  # fmt: skip
