"""Policy decisions: asks OPA, records every answer. Any failure is an error, never an allow."""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any

import httpx
from common.auth import Claims, require_claims
from common.config import env
from common.errors import PlatformError
from common.ids import new_id
from common.service import create_app
from common.tenancy import TenantDB
from fastapi import Depends, FastAPI
from pydantic import BaseModel
from telemetry.redaction import redact

db: TenantDB
opa: httpx.AsyncClient


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    global db, opa
    db = await TenantDB.connect(env("DATABASE_URL"))
    opa = httpx.AsyncClient(base_url=env("OPA_URL"), timeout=2)
    yield
    await opa.aclose()
    await db.close()


async def ready() -> None:
    await db.ping()
    (await opa.get("/health")).raise_for_status()


app = create_app("policy-service", ready=ready, lifespan=lifespan)


class DecideRequest(BaseModel):
    subject: dict[str, Any]
    action: dict[str, Any]
    context: dict[str, Any]
    trace_id: str | None = None


class Decision(BaseModel):
    outcome: str
    reasons: list[str]
    policy_version: str
    decision_id: str


@app.post("/v1/decide")
async def decide(body: DecideRequest, claims: Annotated[Claims, Depends(require_claims)]) -> Decision:
    if body.subject.get("org_id") != claims.org_id:
        raise PlatformError("FORBIDDEN", "subject belongs to another organization")
    try:
        r = await opa.post(
            "/v1/data/platform/tools/decision", json={"input": body.model_dump(exclude={"trace_id"})}
        )
        r.raise_for_status()
        result = r.json()["result"]
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        raise PlatformError("UNAVAILABLE", "no policy decision available") from exc
    decision = Decision(decision_id=new_id("pdc"), **result)
    async with db.tx(claims.org_id) as conn:
        await conn.execute(
            "INSERT INTO policy_decisions (org_id, decision_id, trace_id, subject, action, outcome, reasons,"
            " policy_version) VALUES ($1,$2,$3,$4,$5,$6,$7,$8)",
            claims.org_id,
            decision.decision_id,
            body.trace_id,
            redact(json.dumps(body.subject)),
            redact(json.dumps(body.action)),
            decision.outcome,
            decision.reasons,
            decision.policy_version,
        )
    return decision
