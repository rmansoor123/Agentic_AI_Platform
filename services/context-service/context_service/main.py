"""Builds the briefing for one model step and stores exactly what was sent (CTX-F01, F02, F09, F10)."""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any

from common.auth import Claims, require_claims
from common.clients import Services
from common.config import env
from common.errors import PlatformError
from common.ids import new_id
from common.pack import vocabulary
from common.service import create_app
from common.tenancy import TenantDB, UniqueViolation, owned_session
from common.timing import watch
from common.vault import seal_json, unseal_json
from fastapi import Depends, FastAPI, Header
from pydantic import BaseModel, Field
from schemas.definition import tools_for
from telemetry.setup import span

from context_service.assemble import OverBudget, assemble, tokens
from context_service.recall import candidates, compress, isolate, live_topics, terms

db: TenantDB
services: Services


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    global db, services
    db, services = await TenantDB.connect(env("DATABASE_URL")), Services()
    yield
    await services.close()
    await db.close()


async def ready() -> None:
    await db.ping()


app = create_app("context-service", ready=ready, lifespan=lifespan)
Caller = Annotated[Claims, Depends(require_claims)]


class State(BaseModel):
    messages: list[dict[str, Any]] = []
    tool_results: dict[str, Any] = {}
    scratch: dict[str, Any] = {}


class AssembleRequest(BaseModel):
    org_id: str
    subtenant_id: str | None = None
    trace_id: str
    agent_version_id: str
    run_id: str
    session_id: str | None = None
    step: str
    branch: str
    prompt: str  # key under instructions.prompts in the definition
    history: list[dict[str, Any]] = []
    state: State = State()
    query: str


@app.post("/v1/context:assemble")
async def assemble_context(
    body: AssembleRequest, claims: Caller, authorization: Annotated[str, Header()]
) -> dict[str, Any]:
    with watch("context"):
        return await assembled(body, claims, authorization)


async def assembled(body: AssembleRequest, claims: Claims, authorization: str) -> dict[str, Any]:
    if (body.org_id, body.subtenant_id, body.agent_version_id) != (
        claims.org_id,
        claims.subtenant_id,
        claims.actor,
    ):
        raise PlatformError("FORBIDDEN", "context can only be built for the calling agent and its tenant")
    version = await services.call(
        "GET", "REGISTRY", f"/v1/versions/{claims.actor}", authorization.split(" ", 1)[1]
    )
    definition = version["definition"]
    ref = definition["instructions"]["prompts"].get(body.prompt)
    if ref is None:
        raise PlatformError("INVALID_REQUEST", f"the definition pins no prompt called {body.prompt}")
    name, _, prompt_version = ref.partition("@")
    async with db.tx(claims.org_id) as conn:
        if body.session_id:
            await owned_session(conn, body.session_id, claims.sub, claims.subtenant_id)
        template = await conn.fetchval(
            "SELECT template FROM prompts WHERE name=$1 AND version=$2 AND status='approved'",
            name,
            prompt_version,
        )
    if template is None:
        raise PlatformError("NOT_FOUND", f"prompt {ref} is not in the registry or not approved")
    allowed = tools_for(definition, body.branch)
    tools = [
        {k: g[k] for k in ("name", "description", "input_schema")}
        for g in version["grants"]
        if g["name"] in allowed
    ]
    recipe = definition["context"]
    token = authorization.split(" ", 1)[1]
    forbidden = vocabulary().forbidden(
        rules if isinstance(rules := recipe.get("isolation", {}).get(body.branch), list) else []
    )
    steps, results = body.state.messages, body.state.tool_results
    with span("assemble_context", body.step):
        memories, knowledge, dropped = await candidates(
            services, token, body.query, body.session_id, recipe.get("sources", {}).get(body.branch, {}),
            forbidden, live_topics(steps, results),
        )  # fmt: skip
        chosen = definition["models"]
        summarizer = chosen.get("router") or chosen.get("extraction") or chosen["default"]
        hints = summarizer | {"run_id": body.run_id, "trace_id": body.trace_id}
        after = recipe.get("compression", {}).get("history_summary_after_turns", 10)
        summary, history = await compress(
            db, services, token, claims, body.session_id, body.history, after, hints
        )
        try:
            messages, sections, trimmed = assemble(
                prompt=template,
                prompt_ref=ref,
                tools=sorted(tools, key=lambda t: t["name"]),
                profile={"roles": claims.roles},
                history=isolate(history, forbidden),
                steps=steps,
                results=results,
                query=body.query,
                summary=vocabulary().without(summary, forbidden),
                memories=memories,
                knowledge=knowledge,
                glossary=terms(body.query) if recipe.get("glossary") else None,
                budgets=recipe.get("sections"),
                total=recipe["budget_tokens"],
            )
        except OverBudget as exc:
            raise PlatformError(
                "INVALID_REQUEST", f"context is over the agent's token budget ({exc})"
            ) from exc
        total = tokens(messages) + tokens(tools)
        snapshot = new_id("snp")
        async with db.tx(claims.org_id) as conn:
            await conn.execute(
                "INSERT INTO context_snapshots (org_id, snapshot_id, trace_id, run_id, step, version_id, subtenant_id,"
                " messages, sections) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)",
                claims.org_id,
                snapshot,
                body.trace_id,
                body.run_id,
                body.step,
                claims.actor,
                claims.subtenant_id,
                await seal_json(conn, claims.org_id, claims.subtenant_id, messages),
                json.dumps(sections),
            )
    return {
        "messages": messages,
        "tools": sorted(tools, key=lambda t: t["name"]),
        "sections": sections,
        "total_tokens": total,
        "excluded": dropped + trimmed,
        "memories": [{"memory_id": m["id"], "text": m["text"]} for m in memories],
        "snapshot_id": snapshot,
    }


@app.get("/v1/snapshots")
async def snapshots(trace_id: str, claims: Caller, step: str | None = None) -> list[dict[str, Any]]:
    if "platform_admin" not in claims.roles:
        raise PlatformError("FORBIDDEN", "platform_admin role required")
    async with db.tx(claims.org_id) as conn:
        rows = await conn.fetch(
            "SELECT snapshot_id, step, messages, sections, created_at FROM context_snapshots WHERE trace_id=$1"
            " AND ($2::text IS NULL OR step=$2) ORDER BY created_at",
            trace_id,
            step,
        )
        return [
            dict(r)
            | {"messages": await unseal_json(conn, r["messages"]), "sections": json.loads(r["sections"])}
            for r in rows
        ]


@app.get("/v1/prompts")
async def prompts(claims: Caller) -> list[dict[str, Any]]:
    """Every prompt version, without its text."""
    if "platform_admin" not in claims.roles or claims.actor:
        raise PlatformError("FORBIDDEN", "platform_admin role required")
    async with db.tx(claims.org_id) as conn:
        rows = await conn.fetch(
            "SELECT name || '@' || version AS prompt, status, created_at FROM prompts ORDER BY name, created_at"
        )
    return [dict(r) for r in rows]


@app.get("/v1/prompts/{ref}")
async def one_prompt(ref: str, claims: Caller) -> dict[str, str]:
    if "platform_admin" not in claims.roles or claims.actor:
        raise PlatformError("FORBIDDEN", "platform_admin role required")
    name, _, version = ref.partition("@")
    async with db.tx(claims.org_id) as conn:
        text = await conn.fetchval("SELECT template FROM prompts WHERE name=$1 AND version=$2", name, version)
    if text is None:
        raise PlatformError("NOT_FOUND", "no such prompt")
    return {"prompt": ref, "template": text}


class PromptIn(BaseModel):
    name: str = Field(pattern=r"^[a-z0-9-]+$")
    version: str = Field(pattern=r"^\d+(\.\d+)?$")
    template: str = Field(min_length=1)


@app.post("/v1/prompts", status_code=201)
async def put_prompt(p: PromptIn, claims: Caller) -> dict[str, str]:
    """Versions are immutable; repeating an identical one is a no-op."""
    if "platform_admin" not in claims.roles or claims.actor:
        raise PlatformError("FORBIDDEN", "platform_admin role required")
    try:
        async with db.tx(claims.org_id) as conn:
            await conn.execute(
                "INSERT INTO prompts (org_id, name, version, template) VALUES ($1,$2,$3,$4)",
                claims.org_id,
                p.name,
                p.version,
                p.template,
            )
    except UniqueViolation as exc:
        async with db.tx(claims.org_id) as conn:
            old = await conn.fetchval(
                "SELECT template FROM prompts WHERE name=$1 AND version=$2", p.name, p.version
            )
        if old != p.template:
            raise PlatformError(
                "IDEMPOTENCY_CONFLICT", "prompt versions are immutable: use a new version"
            ) from exc
    return {"prompt": f"{p.name}@{p.version}"}
