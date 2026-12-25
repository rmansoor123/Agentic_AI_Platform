"""User confirmations. Reviewer approvals (type=approve) arrive in M3."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal

from common.auth import Claims, require_claims
from common.config import env
from common.errors import PlatformError
from common.ids import new_id
from common.service import create_app
from common.tenancy import TenantDB
from fastapi import Depends, FastAPI
from pydantic import BaseModel

db: TenantDB


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    global db
    db = await TenantDB.connect(env("DATABASE_URL"))
    yield
    await db.close()


async def ready() -> None:
    await db.ping()


app = create_app("approval-service", ready=ready, lifespan=lifespan)
Caller = Annotated[Claims, Depends(require_claims)]
FIELDS = (
    "request_id, status, tool, summary, action_hash, version_id, user_id, deadline, deadline > now() AS live"
)


class CreateRequest(BaseModel):
    type: Literal["confirm"] = "confirm"
    tool: str
    action_hash: str  # binds the answer to one exact action
    summary: str
    trace_id: str | None = None


@app.post("/v1/requests", status_code=201)
async def create(body: CreateRequest, claims: Caller) -> dict[str, Any]:
    if not claims.actor:
        raise PlatformError("FORBIDDEN", "only an agent acting for a user can ask for confirmation")
    async with db.tx(claims.org_id) as conn:
        row = await conn.fetchrow(
            "INSERT INTO approval_requests (org_id, request_id, subtenant_id, trace_id, type, user_id,"  # noqa: S608
            " version_id, tool, action_hash, summary, deadline)"
            f" VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10, now() + interval '15 minutes') RETURNING {FIELDS}",
            claims.org_id,
            new_id("apr"),
            claims.subtenant_id,
            body.trace_id,
            body.type,
            claims.sub,
            claims.actor,
            body.tool,
            body.action_hash,
            body.summary,
        )
    return dict(row)


@app.get("/v1/requests/{request_id}")
async def get(request_id: str, claims: Caller) -> dict[str, Any]:
    async with db.tx(claims.org_id) as conn:
        row = await conn.fetchrow(
            f"SELECT {FIELDS} FROM approval_requests WHERE request_id = $1 AND user_id = $2"  # noqa: S608
            " AND subtenant_id IS NOT DISTINCT FROM $3",
            request_id,
            claims.sub,
            claims.subtenant_id,
        )
    if row is None:
        raise PlatformError("NOT_FOUND", "no such request")
    return dict(row)


class DecideRequest(BaseModel):
    decision: Literal["approved", "rejected"]


@app.post("/v1/requests/{request_id}:decide")
async def decide(request_id: str, body: DecideRequest, claims: Caller) -> dict[str, Any]:
    if claims.actor:
        raise PlatformError("FORBIDDEN", "an agent cannot answer its own confirmation")
    async with db.tx(claims.org_id) as conn:
        row = await conn.fetchrow(
            "UPDATE approval_requests SET status = $1, decided_by = $2, updated_at = now()"  # noqa: S608
            " WHERE request_id = $3 AND user_id = $2 AND subtenant_id IS NOT DISTINCT FROM $4"
            f" AND status = 'pending' AND deadline > now() RETURNING {FIELDS}",
            body.decision,
            claims.sub,
            request_id,
            claims.subtenant_id,
        )
    if row is None:
        raise PlatformError("NOT_FOUND", "no pending request to decide")
    return dict(row)
