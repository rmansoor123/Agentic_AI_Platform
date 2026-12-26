"""Confirmations answered by the user, and approvals decided by a reviewer from a queue (TRUST-F11)."""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal

from common.auth import Claims, require_claims
from common.clients import Services
from common.config import env
from common.errors import PlatformError
from common.events import Publisher
from common.ids import new_id
from common.service import create_app
from common.tenancy import TenantDB
from fastapi import Depends, FastAPI, Header
from pydantic import BaseModel, Field

db: TenantDB
services: Services
events: Publisher


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    global db, services, events
    db, services, events = await TenantDB.connect(env("DATABASE_URL")), Services(), Publisher()
    await events.start()
    yield
    await events.stop()
    await services.close()
    await db.close()


async def ready() -> None:
    await db.ping()


app = create_app("approval-service", ready=ready, lifespan=lifespan)
Caller = Annotated[Claims, Depends(require_claims)]
FIELDS = "request_id, type, status, tool, summary, action_hash, version_id, user_id, deadline, step_up, deadline > now() AS live"


class CreateRequest(BaseModel):
    """confirm: the user answers. approve: a reviewer does, from a queue named in the agent's definition."""

    type: Literal["confirm", "approve"] = "confirm"
    tool: str  # for a decision that is not a tool call, its name in hitl.approve
    action_hash: str = ""  # binds the answer to one exact action
    summary: str = Field(max_length=2000)
    trace_id: str | None = None
    step_up: bool = False
    subject_key: str | None = None  # what is being decided, such as a case number; one request per subject
    evidence: dict[str, Any] = {}
    deadline_hours: float | None = Field(default=None, gt=0, le=72)  # for confirm
    levels: Literal[1, 2] = 1  # how many different reviewers must agree


@app.post("/v1/requests", status_code=201)
async def create(
    body: CreateRequest, claims: Caller, authorization: Annotated[str, Header()]
) -> dict[str, Any]:
    if not claims.actor:
        raise PlatformError("FORBIDDEN", "only an agent acting for a user can ask")
    queue, minutes = None, (body.deadline_hours or 0.25) * 60
    if body.type == "approve":
        version = await services.call(
            "GET", "REGISTRY", f"/v1/versions/{claims.actor}", authorization.split(" ", 1)[1]
        )
        rules = version["definition"].get("hitl", {}).get("approve", [])
        rule = next((r for r in rules if r["action"] == body.tool), None)
        if rule is None:
            raise PlatformError("FORBIDDEN", "the agent definition names no reviewers for this")
        queue, minutes = rule["queue"], float(rule["deadline_hours"]) * 60
        if claims.dry_run:
            # Recorded, but no reviewer is asked. Every made-up customer has a queue of their own.
            queue = f"sandbox:{queue}:{claims.subtenant_id or claims.sub}"
    async with db.tx(claims.org_id) as conn:
        row = await conn.fetchrow(
            "INSERT INTO approval_requests (org_id, request_id, subtenant_id, trace_id, type, user_id,"  # noqa: S608
            " version_id, tool, action_hash, summary, step_up, queue, subject_key, evidence, deadline, levels)"
            " VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14, now() + make_interval(secs => $15), $16)"
            f" ON CONFLICT DO NOTHING RETURNING {FIELDS}",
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
            body.step_up,
            queue,
            body.subject_key,
            json.dumps(body.evidence),
            minutes * 60,
            body.levels,
        ) or await conn.fetchrow(  # asked before, for example by a run that was recovered
            f"SELECT {FIELDS} FROM approval_requests WHERE queue=$1 AND subject_key=$2 AND subtenant_id IS NOT DISTINCT FROM $3",  # noqa: S608
            queue,
            body.subject_key,
            claims.subtenant_id,
        )
    if row is None:
        raise PlatformError("FORBIDDEN", "this subject belongs to another customer")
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


def reviews(claims: Claims, queue: str | None) -> bool:
    return not claims.actor and queue is not None and f"reviewer:{queue}" in claims.roles


@app.get("/v1/queues/{queue}")
async def pending(queue: str, claims: Caller) -> list[dict[str, Any]]:
    if not reviews(claims, queue):
        raise PlatformError("FORBIDDEN", "you do not review this queue")
    async with db.tx(claims.org_id) as conn:
        rows = await conn.fetch(
            "SELECT request_id, tool, summary, subject_key, evidence, subtenant_id, deadline, created_at, levels, first_approver FROM approval_requests"
            " WHERE type='approve' AND queue=$1 AND status='pending' AND deadline > now() ORDER BY created_at DESC LIMIT 50",
            queue,
        )
    return [dict(r) | {"evidence": json.loads(r["evidence"])} for r in rows]


@app.get("/v1/labels/{action}")
async def labels(action: str, claims: Caller) -> list[dict[str, Any]]:
    """What reviewers decided beside what the agent recommended: training and test data for later versions (TRUST-F12)."""
    if "platform_admin" not in claims.roles or claims.actor:
        raise PlatformError("FORBIDDEN", "platform_admin role required")
    async with db.tx(claims.org_id) as conn:
        rows = await conn.fetch(
            "SELECT request_id, subject_key, summary, evidence, status AS decision, note, version_id, updated_at AS decided_at"
            " FROM approval_requests WHERE type='approve' AND tool=$1 AND status IN ('approved','rejected')"
            " AND queue NOT LIKE 'sandbox:%' ORDER BY updated_at DESC LIMIT 1000",
            action,
        )
    return [dict(r) | {"evidence": json.loads(r["evidence"])} for r in rows]


class DecideRequest(BaseModel):
    decision: Literal["approved", "rejected"]
    note: str | None = Field(default=None, max_length=500)


@app.post("/v1/requests/{request_id}:decide")
async def decide(request_id: str, body: DecideRequest, claims: Caller) -> dict[str, Any]:
    if claims.actor:
        raise PlatformError("FORBIDDEN", "an agent cannot answer its own request")
    async with db.tx(claims.org_id) as conn:
        r = await conn.fetchrow(
            "SELECT *, deadline > now() AS live FROM approval_requests WHERE request_id=$1 FOR UPDATE",
            request_id,
        )
        if r is not None and r["type"] == "approve":
            mine = (
                reviews(claims, r["queue"]) and r["user_id"] != claims.sub
            )  # nobody approves their own request
        else:
            mine = r is not None and (r["user_id"], r["subtenant_id"]) == (claims.sub, claims.subtenant_id)
        # A reviewer repeating the same decision sends it out again, in case the first announcement was lost.
        repeat = mine and r["type"] == "approve" and r["status"] == body.decision
        if not repeat and (not mine or r["status"] != "pending" or not r["live"]):
            raise PlatformError("NOT_FOUND", "no pending request to decide")
        if r["step_up"] and body.decision == "approved" and not claims.recently_verified():
            raise PlatformError("STEP_UP_REQUIRED", "confirm your identity again to approve this")
        if (
            r["levels"] == 2
            and body.decision == "approved"
            and not repeat
            and r["first_approver"] != claims.sub
        ):
            if r["first_approver"] is None:  # half way: it stays in the queue for a second person
                await conn.execute(
                    "UPDATE approval_requests SET first_approver=$1, note=$2, updated_at=now() WHERE request_id=$3",
                    claims.sub,
                    body.note,
                    request_id,
                )
                return {k: r[k] for k in r.keys() if k in FIELDS.split(", ")} | {
                    "status": "needs_second_approval"
                }
        elif r["levels"] == 2 and body.decision == "approved" and not repeat:
            raise PlatformError("FORBIDDEN", "a second person must approve this")
        if not repeat:
            await conn.execute(
                "UPDATE approval_requests SET status=$1, decided_by=$2, note=$3, updated_at=now() WHERE request_id=$4",
                body.decision,
                claims.sub,
                body.note,
                request_id,
            )
        row = await conn.fetchrow(f"SELECT {FIELDS} FROM approval_requests WHERE request_id=$1", request_id)  # noqa: S608
    if r["type"] == "approve":
        event = {
            "org_id": claims.org_id, "request_id": request_id, "queue": r["queue"], "action": r["tool"],
            "key": r["subject_key"], "decision": body.decision,
        }  # fmt: skip
        try:
            await events.publish("approvals.decided", event)
        except Exception as exc:
            raise PlatformError(
                "UNAVAILABLE", "the decision is saved but not yet sent; please press it again"
            ) from exc
    return dict(row)
