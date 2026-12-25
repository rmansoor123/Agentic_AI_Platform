"""Guardrail checks (spec 6.1). An error is a 503: the caller applies its fail mode."""

import json
import time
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
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from guardrail_service.engine import Engine

db: TenantDB
engine: Engine


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    global db, engine
    engine = Engine(env("RULE_PACKS", "packs/*/guardrails.yaml"))
    db = await TenantDB.connect(env("DATABASE_URL"))
    yield
    await db.close()


async def ready() -> None:
    await db.ping()


app = create_app("guardrail-service", ready=ready, lifespan=lifespan)


class Text(BaseModel):
    text: str = Field(max_length=100_000)


class CheckRequest(BaseModel):
    checkpoint: Literal["input", "output"]
    agent_version_id: str
    trace_id: str | None = None
    org_id: str
    content: Text
    context: dict[str, Any] = {}


class CheckResponse(BaseModel):
    action: Literal["allow", "mask", "block", "rewrite", "escalate"]
    content: Text
    findings: list[dict[str, Any]]
    event_id: str
    latency_ms: int


@app.post("/v1/check")
async def check(body: CheckRequest, claims: Annotated[Claims, Depends(require_claims)]) -> CheckResponse:
    if body.org_id != claims.org_id:
        raise PlatformError("FORBIDDEN", "content belongs to another organization")
    started = time.monotonic()
    action, text, findings = await run_in_threadpool(engine.check, body.checkpoint, body.content.text)
    result = CheckResponse.model_validate(
        {
            "action": action,
            "content": {"text": text},
            "findings": findings,
            "event_id": new_id("gev"),
            "latency_ms": int((time.monotonic() - started) * 1000),
        }
    )
    async with db.tx(claims.org_id) as conn:
        await conn.execute(
            "INSERT INTO guardrail_events (org_id, event_id, trace_id, version_id, checkpoint, action, findings,"
            " latency_ms) VALUES ($1,$2,$3,$4,$5,$6,$7,$8)",
            claims.org_id,
            result.event_id,
            body.trace_id,
            body.agent_version_id,
            body.checkpoint,
            action,
            json.dumps(findings),
            result.latency_ms,
        )
    return result
