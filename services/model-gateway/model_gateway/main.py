"""One OpenAI-compatible endpoint for every model (GW-F01).

Agents ask for a capability and tier. This service checks the agent's policy, budget and rate, masks the
prompt, picks a model from the catalog, calls it through LiteLLM and records the cost.
"""

import asyncio
import hashlib
import hmac
import json
import logging
import re
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal

import httpx
from common.audit import note
from common.auth import Claims, claims_for, require_claims
from common.clients import KEEPALIVE, Services
from common.config import env
from common.embedding import MODEL, embedder
from common.errors import PlatformError
from common.ids import new_id
from common.service import create_app
from common.tenancy import TenantDB, UniqueViolation, settings_of
from common.timing import waiting, watch
from fastapi import Depends, FastAPI, Header
from pydantic import BaseModel, Field
from redis.asyncio import Redis
from redis.exceptions import RedisError
from telemetry.redaction import redact
from telemetry.setup import span

from model_gateway.reuse import confidence, generic, nearest

log = logging.getLogger("model-gateway")
db: TenantDB
services: Services
llm: httpx.AsyncClient
redis: Redis
CACHE_S, CACHE_ENTRIES = 3600, 200
RATE_PER_MINUTE, DRY_RUNS_PER_MINUTE = 120, 3000
# A model on our own machine answers one or a few questions at a time (Ollama's OLLAMA_NUM_PARALLEL, plus one that is ready
# to go). More at once only makes all of them time out and be asked again, so the others wait here. Evals never take the last
# seat: a person's question does not wait behind them.
SEATS, WAIT_S = max(2, int(env("LOCAL_MODEL_SEATS", "2"))), 80
seats, eval_seats = asyncio.Semaphore(SEATS), asyncio.Semaphore(SEATS - 1)


@asynccontextmanager
async def seat(provider: str, dry_run: bool) -> AsyncIterator[None]:
    if provider != "ollama":
        yield
        return
    line = [eval_seats, seats] if dry_run else [seats]
    held: list[asyncio.Semaphore] = []
    try:
        try:
            with waiting("queue"):
                async with asyncio.timeout(WAIT_S):
                    for s in line:
                        await s.acquire()
                        held.append(s)
        except TimeoutError as exc:
            raise PlatformError("UPSTREAM_ERROR", "the local model is busy") from exc
        yield
    finally:
        for s in held:
            s.release()


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    global db, services, llm, redis
    db = await TenantDB.connect(env("DATABASE_URL"))
    services = Services()
    embedder()  # loaded once, before the first request
    llm = httpx.AsyncClient(
        base_url=env("LITELLM_URL"),
        timeout=90,
        limits=KEEPALIVE,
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
    model_id: str | None = None  # the benchmark names the model it tests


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


async def enforce_limits(claims: Claims, agent_id: str, definition: dict[str, Any], run_id: str) -> None:
    """The month is counted per agent, so a new version does not start with a fresh budget. Evals have the same cap, apart."""
    async with db.tx(claims.org_id) as conn:
        task, month = await conn.fetchrow(
            "SELECT coalesce(sum(cost_usd) FILTER (WHERE run_id = $2), 0), coalesce(sum(cost_usd), 0)"
            " FROM cost_records WHERE agent_id = $1 AND dry_run = $3 AND created_at >= date_trunc('month', now())",
            agent_id,
            run_id,
            claims.dry_run,
        )
        most_org = (await settings_of(conn, claims.org_id)).get("monthly_budget_usd")
        spent_org = most_org is not None and await conn.fetchval(
            "SELECT coalesce(sum(cost_usd), 0) FROM cost_records WHERE NOT dry_run AND created_at >= date_trunc('month', now())"
        )
    if most_org is not None and not claims.dry_run and float(spent_org) >= most_org:
        raise PlatformError("BUDGET_EXCEEDED", "this organization has used its monthly budget")
    if float(task) >= definition["models"]["budget_per_task_usd"]:
        raise PlatformError("BUDGET_EXCEEDED", "this task has used its budget")
    if float(month) >= definition["budgets"]["monthly_usd"]:
        raise PlatformError("BUDGET_EXCEEDED", "this agent has used its monthly budget")
    kind, most = ("dry", DRY_RUNS_PER_MINUTE) if claims.dry_run else ("live", RATE_PER_MINUTE)
    key = f"rate:{kind}:{claims.org_id}:{claims.actor}:{int(time.time() // 60)}"  # evals never use up a live agent's share
    try:
        count = await redis.incr(key)
        await redis.expire(key, 120)
    except RedisError as exc:
        raise PlatformError("UNAVAILABLE", "rate limiter unavailable") from exc
    if count > most:
        raise PlatformError("RATE_LIMITED", "too many model calls this minute")


async def screen(
    checkpoint: str, text: str, claims: Claims, token: str, trace_id: str | None, profile: str | None = None
) -> str:
    """Fails closed: if guardrail-service is down, nothing is sent to or returned from a provider."""
    with waiting("guardrail"):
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
                "context": {"profile": profile},
            },
        )
    if r["action"] in ("block", "escalate"):
        raise PlatformError("POLICY_DENIED", "content blocked by guardrails")
    return str(r["content"]["text"])


async def record_cost(
    claims: Claims,
    agent_id: str,
    version_id: str,
    team: str,
    run_id: str | None,
    trace_id: str | None,
    model: str,
    usage: dict[str, Any],
    cost: float,
    started: float,
) -> None:
    async with db.tx(claims.org_id) as conn:
        await conn.execute(
            "INSERT INTO cost_records (org_id, record_id, agent_id, version_id, team, run_id, trace_id, model,"
            " tokens_in, tokens_out, cost_usd, latency_ms, cached_tokens, dry_run) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14)",
            claims.org_id,
            new_id("call"),
            agent_id,
            version_id,
            team,
            run_id,
            trace_id,
            model,
            usage["prompt_tokens"],
            usage.get("completion_tokens", 0),
            cost,
            int((time.monotonic() - started) * 1000),
            (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0,
            claims.dry_run,
        )


async def recall(key: str) -> dict[str, Any] | None:
    try:
        kept = await redis.get(key)
    except RedisError:
        return None
    return json.loads(kept) if kept else None


async def remember(key: str, out: dict[str, Any], seconds: int = 86_400) -> None:
    try:
        await redis.set(key, json.dumps(out), ex=seconds)
    except RedisError:
        log.warning("could not keep an answer")


def price_of(r: httpx.Response, provider: str) -> float:
    """LiteLLM prices the call. A hosted call without a price is an error, not a free call."""
    price = r.headers.get("x-litellm-response-cost")
    if price is None and provider != "ollama":
        raise PlatformError("UPSTREAM_ERROR", "model call could not be priced")
    return float(price or 0)


async def complete(
    model: Any,
    payload: dict[str, Any],
    messages: list[dict[str, Any]],
    claims: Claims,
    version: dict[str, Any],
    hints: Hints,
    *,
    fallback: bool,
) -> tuple[dict[str, Any], dict[str, Any]]:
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
            "fallback": fallback,
        },
    ) as s:
        # A local model at temperature 0 gives the same answer to the same question. Evals ask thousands of repeats.
        repeat = claims.dry_run and model["provider"] == "ollama" and payload["temperature"] == 0
        body = payload | {"model": model["model_id"]}
        key = (
            f"dryrun:{claims.org_id}:{hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()}"
        )
        if repeat and (kept := await recall(key)):
            s.set_attribute("cached", True)
            return kept, kept["choices"][0]["message"]
        try:
            async with seat(model["provider"], claims.dry_run):
                with waiting("provider"):
                    r = await llm.post("/v1/chat/completions", json=body)
        except httpx.HTTPError as exc:
            raise PlatformError("UPSTREAM_ERROR", "model provider unreachable") from exc
        if r.status_code != 200:
            raise PlatformError("UPSTREAM_ERROR", f"model provider returned {r.status_code}")
        out: dict[str, Any] = r.json()
        usage, message = out["usage"], out["choices"][0]["message"]
        cost = price_of(r, model["provider"])
        s.set_attributes(
            {
                "gen_ai.usage.input_tokens": usage["prompt_tokens"],
                "gen_ai.usage.output_tokens": usage["completion_tokens"],
                "gen_ai.usage.cost": cost,
                "gen_ai.completion": json.dumps(message),
            }
        )
    if repeat:
        await remember(key, out)
    team = version["definition"]["metadata"]["owner_team"]
    await record_cost(
        claims,
        version["agent_id"],
        claims.actor or "",
        team,
        hints.run_id,
        hints.trace_id,
        model["model_id"],
        usage,
        cost,
        started,
    )
    return out, message


# The model runs where the organization and the customer must stay.
HERE = "residency @> (ARRAY(SELECT region FROM organizations) || ARRAY(SELECT region FROM subtenants WHERE subtenant_id={}))"


async def serving(claims: Claims, version: dict[str, Any], capability: str, tier: str) -> list[Any]:
    """The models that may answer, best first: the asked tier, then the agent's fallbacks. Each must be in the region of
    the agent, of the organization and of the customer (GW-F05, XC-TEN-05)."""
    models, risk = version["definition"]["models"], version["definition"]["risk"]
    async with db.tx(claims.org_id) as conn:
        found: list[Any] = await conn.fetch(
            "SELECT model_id, provider FROM model_catalog WHERE status='active' AND $2 = ANY(capabilities)"  # noqa: S608
            f" AND $3 = ANY(residency) AND {HERE.format('$7')} AND allowed_uses @> $4 AND (tier=$1 OR fallback_groups && $5) AND model_id <> ALL($6)"
            " ORDER BY (tier=$1) DESC, priority",
            tier,
            capability,
            models["residency"],
            risk["data_classes"],
            models.get("fallbacks", []),
            version["disabled_models"],
            claims.subtenant_id,
        )
    return found


async def first_answer(
    candidates: list[Any],
    payload: dict[str, Any],
    messages: list[dict[str, Any]],
    claims: Claims,
    version: dict[str, Any],
    hints: Hints,
) -> tuple[dict[str, Any], dict[str, Any]]:
    for i, model in enumerate(candidates):
        try:
            return await complete(model, payload, messages, claims, version, hints, fallback=i > 0)
        except PlatformError as exc:
            log.warning("model %s failed: %s", model["model_id"], exc.detail)
    raise PlatformError("UPSTREAM_ERROR", "every model in the fallback chain failed")


async def vector_of(text: str, claims: Claims, version: dict[str, Any], hints: Hints) -> list[float] | None:
    """None when the embedding model is switched off: then the question simply goes to the model."""
    model, started = MODEL, time.monotonic()
    if model in version["disabled_models"]:
        return None
    [vector], read = await asyncio.to_thread(embedder().vectors, [text])
    team = version["definition"]["metadata"]["owner_team"]
    await record_cost(
        claims, version["agent_id"], claims.actor or "", team, hints.run_id, hints.trace_id, model,
        {"prompt_tokens": read}, 0.0, started,
    )  # fmt: skip
    return vector


@app.post("/v1/chat/completions")
async def chat(
    body: ChatRequest, claims: Annotated[Claims, Depends(agent)], authorization: Annotated[str, Header()]
) -> dict[str, Any]:
    with watch("model_call"):
        return await answer(body, claims, authorization)


async def answer(body: ChatRequest, claims: Claims, authorization: str) -> dict[str, Any]:
    token, hints = authorization.split(" ", 1)[1], body.metadata
    version = await services.call("GET", "REGISTRY", f"/v1/versions/{claims.actor}", token)
    definition = version["definition"]
    steps = [m for m in definition["models"].values() if isinstance(m, dict)]
    named = [f"{m['capability']}/{m['tier']}" for m in steps]
    # Cache and cascade are read from the registered definition, never from the request.
    step = next((m for m in steps if (m["capability"], m["tier"]) == (hints.capability, hints.tier)), {})
    if not await services.permitted(token, claims, "model_call", [f"{hints.capability}/{hints.tier}"], named):
        raise PlatformError("FORBIDDEN", "the agent definition does not allow this capability and tier")
    _models, profile = definition["models"], definition["risk"].get("guardrail_profile")
    candidates = await serving(claims, version, hints.capability, hints.tier)
    if hints.capability == "benchmark":  # the definition had to allow this capability to get here
        if not claims.dry_run:
            raise PlatformError("FORBIDDEN", "benchmarks run only as dry runs")
        async with db.tx(claims.org_id) as conn:
            sql = f"SELECT model_id, provider FROM model_catalog WHERE model_id=$1 AND status IN ('candidate','active') AND {HERE.format('$2')}"  # noqa: S608
            candidates = await conn.fetch(sql, hints.model_id, claims.subtenant_id)
    if not candidates:
        raise PlatformError(
            "UNAVAILABLE", "no active model fits this capability, tier, residency and data class"
        )
    await enforce_limits(claims, version["agent_id"], definition, hints.run_id)

    async def clean(m: dict[str, Any]) -> dict[str, Any]:
        if m["role"] == "system" or not isinstance(m.get("content"), str) or not m["content"]:
            return m
        return m | {
            "content": await screen("model_input", m["content"], claims, token, hints.trace_id, profile)
        }

    messages = await asyncio.gather(*(clean(m) for m in body.messages))
    payload = body.model_dump(exclude={"metadata", "messages"}, exclude_none=True) | {"messages": messages}
    question = generic(messages, body.tools, body.temperature) if step.get("cache") == "generic" else None
    shelf, vector, kept = "", None, []
    if question:
        same = json.dumps([payload | {"messages": [m for m in messages if m["role"] == "system"]}, hints.capability, hints.tier, MODEL], sort_keys=True)  # fmt: skip
        shelf = f"answers:{claims.org_id}:{version['agent_id']}:{hashlib.sha256(same.encode()).hexdigest()}"
        kept = (await recall(shelf) or {}).get("entries", [])
        found, how = next((e for e in kept if e["question"] == question), None), "exact"
        if found is None and (vector := await vector_of(question, claims, version, hints)):
            found, how = nearest(question, vector, kept), "semantic"
        if found:
            answer: dict[str, Any] = found["answer"] | {"cache": how}
            return answer
    out, message = await first_answer(candidates, payload, messages, claims, version, hints)
    cascade = step.get("cascade")
    if cascade and confidence(message) < cascade["below"]:
        better = await serving(claims, version, hints.capability, cascade["to"])
        try:
            out, message = await first_answer(better, payload, messages, claims, version, hints)
            out["escalated_to"] = cascade["to"]
        except PlatformError:  # an unsure answer is still better than none
            log.warning("no model of tier %s could take over", cascade["to"])
    if message.get("content"):
        message["content"] = await screen(
            "output", message["content"], claims, token, hints.trace_id, profile
        )
    if question and vector:
        entry = {"question": question, "vector": vector, "answer": out}
        await remember(shelf, {"entries": [entry, *kept][:CACHE_ENTRIES]}, CACHE_S)
    return out


class EmbedRequest(BaseModel):
    input: list[str] = Field(min_length=1, max_length=1000)


@app.post("/v1/embeddings")
async def embeddings(
    body: EmbedRequest,
    claims: Annotated[Claims, Depends(claims_for("knowledge.search_knowledge", agents=True))],
    authorization: Annotated[str, Header()],
) -> dict[str, Any]:
    """For agents (search, memory) and administrators (ingestion). Text is masked like any other model input."""
    token, agent_id, team = authorization.split(" ", 1)[1], "platform", "platform"
    if claims.actor:
        version = await services.call("GET", "REGISTRY", f"/v1/versions/{claims.actor}", token)
        if MODEL in version["disabled_models"]:
            raise PlatformError("UNAVAILABLE", "the embedding model is switched off")
        agent_id, team = version["agent_id"], version["definition"]["metadata"]["owner_team"]
    elif "platform_admin" not in claims.roles:
        raise PlatformError("FORBIDDEN", "an agent or platform_admin is required")
    started = time.monotonic()
    with span("embeddings", MODEL, **{"gen_ai.request.model": MODEL, "org_id": claims.org_id}):
        vectors, read = await asyncio.to_thread(embedder().vectors, [redact(t) for t in body.input])
    await record_cost(
        claims,
        agent_id,
        claims.actor or "admin",
        team,
        None,
        None,
        MODEL,
        {"prompt_tokens": read},
        0.0,
        started,
    )
    return {"data": [{"index": i, "embedding": v} for i, v in enumerate(vectors)], "model": MODEL}


@app.get("/v1/catalog/models")
async def catalog(claims: Annotated[Claims, Depends(require_claims)]) -> list[dict[str, Any]]:
    async with db.tx(claims.org_id) as conn:
        rows = await conn.fetch(
            "SELECT model_id, provider, tier, capabilities, residency, allowed_uses, status, provider_version, fallback_groups FROM model_catalog ORDER BY tier, priority"
        )
    return [dict(r) for r in rows]


# A name like gpt-4o-mini can start meaning another model overnight. A dated release or a digest cannot.
PINNED = {"openai": re.compile(r"-\d{4}-\d{2}-\d{2}$"), "ollama": re.compile(r"^sha256:[0-9a-f]{12,64}$")}


class ModelIn(BaseModel):
    model_id: str = Field(pattern=r"^[A-Za-z0-9.:_-]{2,80}$")
    provider: Literal["openai", "ollama"]
    provider_version: str
    tier: str = Field(pattern=r"^[a-z-]+$")
    capabilities: list[Literal["classify", "extract", "tool_calling", "reasoning", "generate", "judge"]] = (
        Field(min_length=1)
    )
    residency: list[str] = Field(min_length=1)
    allowed_uses: list[str] = Field(min_length=1)
    priority: int = Field(default=100, ge=1)


def admin(claims: Annotated[Claims, Depends(require_claims)]) -> Claims:
    if "platform_admin" not in claims.roles or claims.actor:
        raise PlatformError("FORBIDDEN", "platform_admin role required")
    return claims


@app.post("/v1/catalog/models", status_code=201)
async def propose(m: ModelIn, claims: Annotated[Claims, Depends(admin)]) -> dict[str, str]:
    """Adds a model that nobody can use yet. eval-service benchmarks it, and only a pass activates it (GW-F10)."""
    if not PINNED[m.provider].search(m.provider_version):
        raise PlatformError("INVALID_REQUEST", "provider_version must name one exact release")
    try:
        known = (await llm.get("/v1/models")).raise_for_status().json()["data"]
    except httpx.HTTPError as exc:
        raise PlatformError("UNAVAILABLE", "the model proxy is unreachable") from exc
    if m.model_id not in {k["id"] for k in known}:
        raise PlatformError("INVALID_REQUEST", "add this model to deploy/litellm/config.yaml first")
    try:
        async with db.tx(claims.org_id) as conn:
            await conn.execute(
                "INSERT INTO model_catalog (org_id, model_id, provider, provider_version, tier, capabilities, residency, allowed_uses,"
                " priority, status) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,'candidate')",
                claims.org_id,
                *m.model_dump().values(),
            )
            await note(
                conn, claims, "model.proposed", {"model_id": m.model_id, "version": m.provider_version}
            )
    except UniqueViolation as exc:
        raise PlatformError("IDEMPOTENCY_CONFLICT", "this model is already in the catalog") from exc
    return {"model_id": m.model_id, "status": "candidate"}


class Benchmark(BaseModel):
    passed: bool
    shares: dict[str, float]


@app.post("/v1/catalog/models/{model_id}/benchmark")
async def benchmarked(
    model_id: str,
    body: Benchmark,
    claims: Annotated[Claims, Depends(admin)],
    x_service_key: Annotated[str, Header()],
) -> dict[str, str]:
    """Only eval-service can report a result, so nobody can wave a model through."""
    if not hmac.compare_digest(x_service_key.encode(), env("EVAL_KEY").encode()):
        raise PlatformError("FORBIDDEN", "benchmark results come from eval-service")
    status = "active" if body.passed else "rejected"
    async with db.tx(claims.org_id) as conn:
        done = await conn.fetchval(
            "UPDATE model_catalog SET status=$2, benchmark=$3, updated_at=now() WHERE model_id=$1 AND status='candidate' RETURNING 1",
            model_id,
            status,
            body.model_dump_json(),
        )
        if not done:
            raise PlatformError("NOT_FOUND", "no such candidate")
        await note(conn, claims, f"model.{status}", {"model_id": model_id, "shares": body.shares})
    return {"model_id": model_id, "status": status}


@app.get("/v1/cache-stats")
async def cache_stats(claims: Annotated[Claims, Depends(require_claims)]) -> list[dict[str, Any]]:
    """Share of prompt tokens the provider served from its prefix cache, by model (CTX-F08)."""
    if "platform_admin" not in claims.roles:
        raise PlatformError("FORBIDDEN", "platform_admin role required")
    async with db.tx(claims.org_id) as conn:
        rows = await conn.fetch(
            "SELECT model, sum(tokens_in) AS tokens_in, sum(cached_tokens) AS cached_tokens,"
            " round(sum(cached_tokens)::numeric / greatest(sum(tokens_in), 1), 3)::float AS hit_rate"
            " FROM cost_records GROUP BY model ORDER BY model"
        )
    return [dict(r) for r in rows]
