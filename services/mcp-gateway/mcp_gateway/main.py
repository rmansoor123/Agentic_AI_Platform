"""The only path to tools: grants, validation, policy, confirmation, idempotency, filtering, records."""

import hashlib
import json
import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from fnmatch import fnmatchcase
from typing import Any
from urllib.parse import urlsplit

import httpx
import httpx2
import jsonschema
from common.auth import Claims, verify
from common.clients import Services
from common.config import env
from common.errors import PlatformError
from common.ids import new_id
from common.service import create_app
from common.tenancy import TenantDB
from common.timing import waiting, watch
from fastapi import FastAPI
from mcp import Client
from mcp import types as t
from mcp.client.streamable_http import streamable_http_client
from mcp.server import Server
from mcp.server.transport_security import TransportSecuritySettings
from redis.asyncio import Redis
from redis.exceptions import RedisError
from schemas.pack import OPEN_CLASSES
from telemetry.redaction import redact
from telemetry.setup import remote_trace, span

from mcp_gateway.breaker import Breaker
from mcp_gateway.idempotency import Idempotency
from mcp_gateway.visible import visible

log = logging.getLogger("mcp-gateway")
db: TenantDB
http: httpx.AsyncClient
idem: Idempotency
breaker: Breaker
redis: Redis
services: Services
WRITE_TIERS = {"T2", "T3", "T4"}
AGENT_PER_MINUTE, TOOL_PER_MINUTE = 300, 30
DRY_RUNS_PER_MINUTE = 3000  # evals play hundreds of conversations at once, in the sandbox only


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def caller(ctx: Any) -> tuple[Claims, str]:
    token = (ctx.request.headers.get("authorization") or "").removeprefix("Bearer ")
    claims = verify(token, env("JWT_PUBLIC_KEY"))
    if not claims.actor or claims.scopes:
        raise PlatformError("FORBIDDEN", "tools are only available to a registered agent acting for a user")
    return claims, token


async def api(method: str, base: str, path: str, token: str, body: Any = None) -> dict[str, Any]:
    try:
        r = await http.request(
            method, env(base) + path, json=body, headers={"Authorization": f"Bearer {token}"}
        )
    except httpx.HTTPError as exc:
        raise PlatformError("UNAVAILABLE", f"{base.removesuffix('_URL').lower()} unavailable") from exc
    if r.status_code >= 400:
        raise PlatformError(
            "UNAVAILABLE" if r.status_code >= 500 else "FORBIDDEN", f"{path} returned {r.status_code}"
        )
    out: dict[str, Any] = r.json()
    return out


async def version_of(claims: Claims, token: str) -> dict[str, Any]:
    return await api("GET", "REGISTRY_URL", f"/v1/versions/{claims.actor}", token)


async def list_tools(ctx: Any, _: Any) -> t.ListToolsResult:
    claims, token = caller(ctx)
    try:
        version = await version_of(claims, token)
    except PlatformError as exc:
        if exc.code != "FORBIDDEN":
            raise
        return t.ListToolsResult(
            tools=[]
        )  # revoked or switched off: nothing to offer, and each call is denied
    return t.ListToolsResult(
        tools=[
            t.Tool(name=g["name"], description=g["description"], input_schema=g["input_schema"])
            for g in version["grants"]
            if g["name"] not in version["disabled_tools"]
            and (claims.limits is None or g["name"] in claims.limits)
        ]
    )


async def invoke(grant: dict[str, Any], args: dict[str, Any], token: str) -> dict[str, Any]:
    # Analysis code may need longer than a lookup. The definition says so, up to a minute.
    limit = min(grant["constraints"].get("timeout_s") or 10, 60)
    auth = httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=limit)
    async with auth, Client(streamable_http_client(grant["server_url"], http_client=auth)) as mcp:
        result = await mcp.call_tool(grant["name"].split(".", 1)[1], args, read_timeout_seconds=limit)
    if result.is_error or not isinstance(result.structured_content, dict):
        raise PlatformError("UPSTREAM_ERROR", "the tool reported an error")
    return {k: v for k, v in result.structured_content.items() if k in grant["output_fields"]}


async def guard(
    checkpoint: str,
    data: dict[str, Any],
    claims: Claims,
    token: str,
    version: dict[str, Any],
    trace_id: str | None,
) -> dict[str, Any] | None:
    """The screened data, or None if it must not pass. An unreachable guardrail raises, so nothing passes unchecked."""
    with waiting("guardrail"):
        r = await api(
            "POST", "GUARDRAIL_URL", "/v1/check", token,
            {
                "checkpoint": checkpoint, "agent_version_id": claims.actor, "trace_id": trace_id, "org_id": claims.org_id,
                "content": {"data": data}, "context": {"risk_tier": version["risk_tier"]},
            },
        )  # fmt: skip
    return None if r["action"] in ("block", "escalate") else r["content"]["data"]


async def too_many(claims: Claims, tool: str, limit: int) -> bool:
    """Per agent across all customers, and per tool for one customer (TOOL-F09)."""
    minute = int(time.time() // 60)
    who = f"{claims.org_id}:{claims.actor}{':dry' if claims.dry_run else ''}"
    try:
        for key, most in (
            (who, DRY_RUNS_PER_MINUTE if claims.dry_run else AGENT_PER_MINUTE),
            (f"{who}:{claims.subtenant_id}:{tool}", limit),
        ):
            name = f"toolrate:{key}:{minute}"
            count = await redis.incr(name)
            await redis.expire(name, 120)
            if count > most:
                return True
    except RedisError:
        return False  # reads still work without Redis; writes are refused by idempotency
    return False


async def run(
    name: str, args: dict[str, Any], meta: dict[str, Any], claims: Claims, token: str, warnings: list[str]
) -> dict[str, Any]:
    """Returns {"outcome": ..., ...}; the outcome names are the contract in spec 6.1."""
    for field, actual in (
        ("org_id", claims.org_id),
        ("subtenant_id", claims.subtenant_id),
        ("agent_version_id", claims.actor),
        ("on_behalf_of", claims.sub),
    ):
        if meta.get(field) not in (None, actual):
            return {"outcome": "denied", "reasons": [f"{field}_mismatch"]}
    version = await version_of(claims, token)
    grant = next((g for g in version["grants"] if g["name"] == name), None)
    if grant is None or (claims.limits is not None and name not in claims.limits):
        return {"outcome": "denied", "reasons": ["not_granted"]}
    if grant["deprecated"]:
        warnings.append(f"{name}@{grant['version']} is deprecated: {grant['deprecated']}")
    if name in version["disabled_tools"]:
        return {"outcome": "denied", "reasons": ["tool_disabled"]}
    if await too_many(claims, name, grant["constraints"].get("max_per_minute", TOOL_PER_MINUTE)):
        return {"outcome": "rate_limited"}
    errors = [
        f"{'/'.join(map(str, e.path)) or 'arguments'}: failed {e.validator}"
        for e in jsonschema.Draft202012Validator(grant["input_schema"]).iter_errors(args)
    ]
    if errors:
        return {"outcome": "invalid_arguments", "errors": errors}
    if domains := grant["constraints"].get("allowed_domains"):
        host = urlsplit(str(args.get("url", ""))).hostname or ""
        if not any(fnmatchcase(host, d) for d in domains):
            return {"outcome": "denied", "reasons": ["domain_not_allowed"]}
    if args:  # before the action is fingerprinted, so a confirmation covers exactly what will run
        screened = await guard("pre_tool", args, claims, token, version, meta.get("trace_id"))
        if screened is None:
            return {"outcome": "denied", "reasons": ["guardrail_blocked"]}
        args = screened
    write, key = grant["risk_tier"] in WRITE_TIERS, meta.get("idempotency_key")
    if write and not key:
        return {"outcome": "invalid_arguments", "errors": ["_meta/idempotency_key: required for this tool"]}

    action_hash = digest([claims.actor, claims.subtenant_id, name, args, key])
    confirmed = approved = False
    if approval_id := meta.get("confirmation_id"):
        a = await api("GET", "APPROVAL_URL", f"/v1/requests/{approval_id}", token)
        if a["action_hash"] != action_hash:
            return {"outcome": "denied", "reasons": ["confirmation_is_for_another_action"]}
        if a["status"] == "rejected":
            return {"outcome": "denied", "reasons": ["user_declined"]}
        granted = a["status"] == "approved" and a["live"]
        confirmed, approved = granted and a["type"] == "confirm", granted and a["type"] == "approve"
    limit = grant["constraints"].get("max_per_merchant_per_day", grant["constraints"].get("max_per_day"))
    hitl = version["definition"].get("hitl", {})
    context: dict[str, Any] = {
        "grants": [g["name"] for g in version["grants"]],
        "confirmed": confirmed,
        "approved": approved,
        "require_confirm": hitl.get("confirm", []),
        "require_approval": [a["action"] for a in hitl.get("approve", [])],
        "require_step_up": hitl.get("step_up", []),
        "max_arguments": grant["constraints"].get("max_arguments", {}),
    }
    redis_key = f"idem:{claims.org_id}:{claims.subtenant_id}:{claims.actor}:{name}:{key}"
    if limit is not None:
        async with db.tx(claims.org_id) as conn:
            # Only the current key is excluded, so a replay of an executed call is not counted twice.
            context["calls_today"] = await conn.fetchval(
                "SELECT count(DISTINCT idempotency_key) FROM tool_call_records WHERE tool=$1"
                " AND subtenant_id IS NOT DISTINCT FROM $2 AND idempotency_key IS DISTINCT FROM $3"
                " AND result_status IN ('success','upstream_error') AND created_at >= greatest(date_trunc('day', now()),"
                " (SELECT reset_at FROM limit_resets WHERE tool=$1 AND subtenant_id=$2))",
                name,
                claims.subtenant_id,
                key,
            )
        context["max_per_day"] = limit
    decision = await api(
        "POST",
        "POLICY_URL",
        "/v1/decide",
        token,
        {
            "subject": {
                "agent_id": version["agent_id"],
                "agent_version_id": claims.actor,
                "org_id": claims.org_id,
                "subtenant_id": claims.subtenant_id,
                "risk_tier": version["risk_tier"],
                "on_behalf_of": {"user_id": claims.sub, "roles": claims.roles},
            },
            "action": {"type": "tool_call", "tool": name, "tool_tier": grant["risk_tier"], "arguments": args},
            "context": context,
            "trace_id": meta.get("trace_id"),
        },
    )
    policy = {"policy": decision["outcome"]}
    if decision["outcome"] in ("confirm", "approve"):
        a = await api(
            "POST",
            "APPROVAL_URL",
            "/v1/requests",
            token,
            {
                "type": decision["outcome"],
                "tool": name,
                "action_hash": action_hash,
                "subject_key": action_hash if decision["outcome"] == "approve" else None,
                "step_up": "step_up_required" in decision["reasons"],
                "summary": grant["description"],
                "trace_id": meta.get("trace_id"),
                "deadline_hours": hitl.get("confirm_deadline_hours"),
            },
        )
        return policy | {
            "outcome": "confirmation_required" if decision["outcome"] == "confirm" else "approval_required",
            "request_id": a["request_id"],
            "summary": a["summary"],
            "expires_at": a["deadline"],
        }
    if decision["outcome"] != "allow":
        return policy | {"outcome": "denied", "reasons": decision["reasons"]}

    breaker_key = f"{claims.org_id}:{name}"
    if await breaker.is_open(breaker_key):
        return policy | {"outcome": "circuit_open"}
    # The server gets a token for this tool and this customer only, never the agent's own (TOOL-F03).
    tool_token = await services.exchange(token, tool=name)
    if write:
        prior = await idem.begin(redis_key, digest([name, args]))
        if prior.status == "conflict":
            return policy | {"outcome": "idempotency_conflict"}
        if prior.status == "in_progress":
            return policy | {"outcome": "in_progress"}
        if prior.status == "done" and prior.result is not None:
            return policy | prior.result | {"replayed": True}
    try:
        with waiting("tool"):
            raw = await invoke(grant, args, tool_token)
        await breaker.record(breaker_key, ok=True)
    except Exception:
        await breaker.record(breaker_key, ok=False)
        # Unknown whether a write took effect: store the failure so the same key can never run it again.
        result: dict[str, Any] = {"outcome": "upstream_error"}
    else:
        cleared = {*OPEN_CLASSES, *version["definition"]["risk"]["data_classes"]}
        try:
            seen = await guard(
                "tool_result",
                visible(raw, grant["field_classes"], cleared),
                claims,
                token,
                version,
                meta.get("trace_id"),
            )
        except PlatformError:
            seen = None
        # The action happened, so this is not a failure to retry; the agent just may not read the answer.
        result = (
            {"outcome": "success", "result": seen} if seen is not None else {"outcome": "result_withheld"}
        )
    if write:
        await idem.finish(redis_key, digest([name, args]), result)
    return policy | result


async def call_tool(ctx: Any, params: t.CallToolRequestParams) -> t.CallToolResult:
    claims, token = caller(ctx)
    args, meta, started = params.arguments or {}, dict(ctx.meta or {}), time.monotonic()
    warnings: list[str] = []
    with (
        watch("tool_call", tool=params.name),
        remote_trace(ctx.request.headers),
        span("execute_tool", params.name, **{"gen_ai.tool.name": params.name, "org_id": claims.org_id}) as s,
    ):
        try:
            out = await run(params.name, args, meta, claims, token, warnings)
        except PlatformError as exc:
            out = {"outcome": "denied" if exc.code == "FORBIDDEN" else "unavailable", "reasons": [exc.detail]}
        s.set_attribute("tool.outcome", out["outcome"])
        if warnings:
            s.set_attribute("tool.deprecated", warnings[0])
            log.warning("%s calls deprecated %s: %s", claims.actor, params.name, warnings[0])
    status = "replayed" if out.pop("replayed", False) else out["outcome"]
    async with db.tx(claims.org_id) as conn:
        await conn.execute(
            "INSERT INTO tool_call_records (org_id, call_id, subtenant_id, trace_id, idempotency_key, version_id,"
            " on_behalf_of, tool, redacted_inputs, policy_decision, result_status, latency_ms)"
            " VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12)",
            claims.org_id,
            new_id("call"),
            claims.subtenant_id,
            meta.get("trace_id"),
            meta.get("idempotency_key"),
            claims.actor,
            claims.sub,
            params.name,
            redact(json.dumps(args)),
            out.pop("policy", None),
            status,
            int((time.monotonic() - started) * 1000),
        )
    return t.CallToolResult(
        content=[t.TextContent(type="text", text=json.dumps(out))],
        structured_content=out,
        _meta={"warnings": warnings} if warnings else None,
    )


server = Server("mcp-gateway", on_list_tools=list_tools, on_call_tool=call_tool)
mcp_app = server.streamable_http_app(
    stateless_http=True,
    json_response=True,
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    global db, http, idem, breaker, redis, services
    services = Services(timeout_s=5)
    db = await TenantDB.connect(env("DATABASE_URL"))
    http = httpx.AsyncClient(timeout=5)
    redis = Redis.from_url(env("REDIS_URL"), socket_timeout=2, socket_connect_timeout=2)
    idem, breaker = Idempotency(redis), Breaker(redis)
    async with mcp_app.router.lifespan_context(mcp_app):
        yield
    await redis.aclose()
    await http.aclose()
    await services.close()
    await db.close()


async def ready() -> None:
    await db.ping()  # Redis is not required: reads still work without it


app = create_app("mcp-gateway", ready=ready, lifespan=lifespan)
app.mount("/", mcp_app)
