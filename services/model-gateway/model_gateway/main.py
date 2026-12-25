"""One OpenAI-compatible endpoint for every model (GW-F01).

Agents ask for a capability and tier. This service checks the agent's policy, budget and rate, masks the
prompt, picks a model from the catalog, calls it through LiteLLM and records the cost.
"""

import asyncio
import json
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any

import httpx
from common.auth import Claims, require_claims
from common.clients import Services
from common.config import env
from common.errors import PlatformError
from common.ids import new_id
from common.service import create_app
from common.tenancy import TenantDB
from fastapi import Depends, FastAPI, Header
from pydantic import BaseModel
from redis.asyncio import Redis
from redis.exceptions import RedisError
from telemetry.setup import span

db: TenantDB
services: Services
llm: httpx.AsyncClient
redis: Redis
RATE_PER_MINUTE = 120


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    global db, services, llm, redis
    db = await TenantDB.connect(env("DATABASE_URL"))
    services = Services()
    llm = httpx.AsyncClient(
        base_url=env("LITELLM_URL"),
        timeout=90,
        headers={"Authorization": f"Bearer {env('LITELLM_MASTER_KEY')}"},
    )
    redis = Redis.from_url(env("REDIS_URL"), socket_timeout=2, socket_connect_timeout=2)
    yield
    await redis.aclose()
    await llm.aclose()
    await services.close()
    await db.close()


async def ready() -> None:
    await db.ping()
    (await llm.get("/health/liveliness", timeout=3)).raise_for_status()


app = create_app("model-gateway", ready=ready, lifespan=lifespan)


class Hints(BaseModel):
    capability: str
    tier: str
    run_id: str
    trace_id: str | None = None


class ChatRequest(BaseModel):
    messages: list[dict[str, Any]]
    metadata: Hints
    tools: list[dict[str, Any]] | None = None
    response_format: dict[str, Any] | None = None
    max_tokens: int = 800
    temperature: float = 0


def agent(claims: Annotated[Claims, Depends(require_claims)]) -> Claims:
    if not claims.actor:
        raise PlatformError("FORBIDDEN", "models are only available to a registered agent")
    return claims


async def enforce_limits(claims: Claims, definition: dict[str, Any], run_id: str) -> None:
    async with db.tx(claims.org_id) as conn:
        task, month = await conn.fetchrow(
            "SELECT coalesce(sum(cost_usd) FILTER (WHERE run_id = $2), 0), coalesce(sum(cost_usd), 0)"
            " FROM cost_records WHERE version_id = $1 AND created_at >= date_trunc('month', now())",
            claims.actor,
            run_id,
        )
    if float(task) >= definition["models"]["budget_per_task_usd"]:
        raise PlatformError("BUDGET_EXCEEDED", "this task has used its budget")
    if float(month) >= definition["budgets"]["monthly_usd"]:
        raise PlatformError("BUDGET_EXCEEDED", "this agent has used its monthly budget")
    key = f"rate:{claims.org_id}:{claims.actor}:{int(time.time() // 60)}"
    try:
        count = await redis.incr(key)
        await redis.expire(key, 120)
    except RedisError as exc:
        raise PlatformError("UNAVAILABLE", "rate limiter unavailable") from exc
    if count > RATE_PER_MINUTE:
        raise PlatformError("RATE_LIMITED", "too many model calls this minute")


async def screen(checkpoint: str, text: str, claims: Claims, token: str, trace_id: str | None) -> str:
    """Fails closed: if guardrail-service is down, nothing is sent to or returned from a provider."""
    r = await services.call(
        "POST",
        "GUARDRAIL",
        "/v1/check",
        token,
        {
            "checkpoint": checkpoint,
            "agent_version_id": claims.actor,
            "trace_id": trace_id,
            "org_id": claims.org_id,
            "content": {"text": text},
        },
    )
    if r["action"] in ("block", "escalate"):
        raise PlatformError("POLICY_DENIED", "content blocked by guardrails")
    return str(r["content"]["text"])


@app.post("/v1/chat/completions")
async def chat(
    body: ChatRequest, claims: Annotated[Claims, Depends(agent)], authorization: Annotated[str, Header()]
) -> dict[str, Any]:
    token, hints = authorization.split(" ", 1)[1], body.metadata
    version = await services.call("GET", "REGISTRY", f"/v1/versions/{claims.actor}", token)
    definition = version["definition"]
    wanted = {"capability": hints.capability, "tier": hints.tier}
    if wanted not in [m for m in definition["models"].values() if isinstance(m, dict)]:
        raise PlatformError("FORBIDDEN", "the agent definition does not allow this capability and tier")
    async with db.tx(claims.org_id) as conn:
        model = await conn.fetchrow(
            "SELECT model_id, provider FROM model_catalog WHERE status='active' AND tier=$1 AND $2 = ANY(capabilities)"
            " AND $3 = ANY(residency) AND allowed_uses @> $4 ORDER BY priority LIMIT 1",
            hints.tier,
            hints.capability,
            definition["models"]["residency"],
            definition["risk"]["data_classes"],
        )
    if model is None:
        raise PlatformError(
            "UNAVAILABLE", "no active model fits this capability, tier, residency and data class"
        )
    await enforce_limits(claims, definition, hints.run_id)

    async def clean(m: dict[str, Any]) -> dict[str, Any]:
        if m["role"] == "system" or not isinstance(m.get("content"), str) or not m["content"]:
            return m
        return m | {"content": await screen("input", m["content"], claims, token, hints.trace_id)}

    messages = await asyncio.gather(*(clean(m) for m in body.messages))
    payload = body.model_dump(exclude={"metadata", "messages"}, exclude_none=True) | {
        "model": model["model_id"],
        "messages": messages,
    }
    started = time.monotonic()
    with span(
        "chat",
        model["model_id"],
        **{
            "gen_ai.request.model": model["model_id"],
            "gen_ai.system": model["provider"],
            "gen_ai.prompt": json.dumps(messages),
            "agent.version_id": claims.actor,
            "org_id": claims.org_id,
        },
    ) as s:
        try:
            r = await llm.post("/v1/chat/completions", json=payload)
        except httpx.HTTPError as exc:
            raise PlatformError("UPSTREAM_ERROR", "model provider unreachable") from exc
        if r.status_code != 200:
            raise PlatformError("UPSTREAM_ERROR", f"model provider returned {r.status_code}")
        out: dict[str, Any] = r.json()
        usage, message = out["usage"], out["choices"][0]["message"]
        # LiteLLM prices the call. A hosted call without a price is an error, not a free call.
        price = r.headers.get("x-litellm-response-cost")
        if price is None and model["provider"] != "ollama":
            raise PlatformError("UPSTREAM_ERROR", "model call could not be priced")
        cost = float(price or 0)
        s.set_attributes(
            {
                "gen_ai.usage.input_tokens": usage["prompt_tokens"],
                "gen_ai.usage.output_tokens": usage["completion_tokens"],
                "gen_ai.usage.cost": cost,
                "gen_ai.completion": json.dumps(message),
            }
        )
    async with db.tx(claims.org_id) as conn:
        await conn.execute(
            "INSERT INTO cost_records (org_id, record_id, agent_id, version_id, team, run_id, trace_id, model,"
            " tokens_in, tokens_out, cost_usd, latency_ms) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12)",
            claims.org_id,
            new_id("call"),
            version["agent_id"],
            claims.actor,
            definition["metadata"]["owner_team"],
            hints.run_id,
            hints.trace_id,
            model["model_id"],
            usage["prompt_tokens"],
            usage["completion_tokens"],
            cost,
            int((time.monotonic() - started) * 1000),
        )
    if message.get("content"):
        message["content"] = await screen("output", message["content"], claims, token, hints.trace_id)
    return out


@app.get("/v1/catalog/models")
async def catalog(claims: Annotated[Claims, Depends(require_claims)]) -> list[dict[str, Any]]:
    async with db.tx(claims.org_id) as conn:
        rows = await conn.fetch(
            "SELECT model_id, provider, tier, capabilities, residency, allowed_uses, status FROM model_catalog ORDER BY tier, priority"
        )
    return [dict(r) for r in rows]
