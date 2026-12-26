"""System of record for agents, versions, tools and grants."""

import hmac
import json
import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal

from common.audit import note
from common.auth import Claims, claims_for, require_claims
from common.clients import Services
from common.config import env
from common.errors import PlatformError
from common.events import Publisher
from common.ids import new_id
from common.service import create_app
from common.tenancy import ForeignKeyViolation, TenantDB, UniqueViolation
from fastapi import Depends, FastAPI, Header
from pydantic import BaseModel, Field

log = logging.getLogger("registry-service")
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


app = create_app("registry-service", ready=ready, lifespan=lifespan)
Caller = Annotated[Claims, Depends(require_claims)]


def admin(claims: Caller) -> Claims:
    if "platform_admin" not in claims.roles or claims.actor:
        raise PlatformError("FORBIDDEN", "platform_admin role required")
    return claims


Admin = Annotated[Claims, Depends(admin)]


Auth = Annotated[str, Header()]


async def announce(claims: Claims, change: str, target: str) -> None:
    """Tells the platform that something changed (REG-F05). Gateways read the registry on every call, so
    enforcement never depends on this message arriving."""
    event = {"org_id": claims.org_id, "change": change, "target": target, "by": claims.sub, "at": time.time()}
    try:
        await events.publish("registry.changes", event)
    except Exception:
        log.exception("could not announce %s of %s", change, target)


class Metadata(BaseModel):
    name: str = Field(pattern=r"^[a-z][a-z0-9-]+$")
    org_id: str
    owner_team: str = Field(min_length=1)
    accountable_user: str = Field(min_length=1)
    cost_center: str = Field(min_length=1)


class ToolIn(BaseModel):
    name: str = Field(pattern=r"^[a-z-]+\.[a-z_]+$")
    server_url: str
    description: str
    input_schema: dict[str, Any]
    output_fields: list[str]
    field_classes: dict[str, Literal["public", "merchant_confidential", "internal", "restricted"]] = {}
    risk_tier: str = Field(pattern=r"^T[0-4]$")
    owner_team: str = Field(min_length=1)
    cost_center: str = Field(min_length=1)


class VersionIn(BaseModel):
    semver: str
    definition: dict[str, Any]
    bypass_reason: str | None = Field(
        default=None, min_length=10, max_length=500
    )  # live at once, without evals


@app.put("/v1/tools")
async def put_tool(t: ToolIn, claims: Admin) -> dict[str, str]:
    async with db.tx(claims.org_id) as conn:
        await conn.execute(
            "INSERT INTO tools (org_id, name, server_url, description, input_schema, output_fields, risk_tier,"
            " owner_team, cost_center, field_classes) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10) ON CONFLICT (org_id, name) DO UPDATE"
            " SET server_url=$3, description=$4, input_schema=$5, output_fields=$6, risk_tier=$7, owner_team=$8,"
            " cost_center=$9, field_classes=$10, updated_at=now()",
            claims.org_id,
            t.name,
            t.server_url,
            t.description,
            json.dumps(t.input_schema),
            t.output_fields,
            t.risk_tier,
            t.owner_team,
            t.cost_center,
            json.dumps(t.field_classes),
        )
    await announce(claims, "tool", t.name)
    return {"name": t.name}


@app.get("/v1/tools")
async def tools(claims: Admin) -> list[dict[str, Any]]:
    """The tool catalog, with the agents in service that use each tool."""
    async with db.tx(claims.org_id) as conn:
        rows = await conn.fetch(
            "SELECT t.name, t.description, t.risk_tier, t.owner_team, t.server_url, t.input_schema, t.field_classes,"
            " t.updated_at, coalesce(u.agents, '{}') AS used_by FROM tools t LEFT JOIN ("
            "   SELECT g.org_id, g.tool_name, array_agg(DISTINCT a.name ORDER BY a.name) AS agents FROM tool_grants g"
            "   JOIN agent_versions v USING (org_id, version_id) JOIN agents a USING (org_id, agent_id)"
            "   WHERE v.stage='live' OR v.canary_percent>0 GROUP BY 1, 2"
            " ) u ON (u.org_id, u.tool_name) = (t.org_id, t.name) ORDER BY t.name"
        )
    return [dict(r) | {k: json.loads(r[k]) for k in ("input_schema", "field_classes")} for r in rows]


@app.post("/v1/agents/versions", status_code=201)
async def register(body: VersionIn, claims: Admin, authorization: Auth) -> dict[str, Any]:
    """Register an agent version and give it its own identity. Versions are immutable; repeating one is a no-op."""
    if body.bypass_reason and not claims.recently_verified():
        raise PlatformError("STEP_UP_REQUIRED", "confirm your identity again to skip the evals")
    out = await save_version(body, claims)
    token = authorization.split(" ", 1)[1]
    await services.call("POST", "IDENTITY", "/v1/agent-identities", token, {"version_id": out["version_id"]})
    await announce(claims, "version", out["version_id"])
    return out


# The agent takes its owner and risk tier from the version in service. A candidate changes neither.
ADOPT = (
    "UPDATE agents a SET owner_team=v.definition->'metadata'->>'owner_team', accountable_user=v.definition->'metadata'->>'accountable_user',"
    " cost_center=v.definition->'metadata'->>'cost_center', risk_tier=v.definition->'risk'->>'tier', updated_at=now()"
    " FROM agent_versions v WHERE v.version_id=$1 AND (a.org_id, a.agent_id) = (v.org_id, v.agent_id)"
)


async def save_version(body: VersionIn, claims: Claims) -> dict[str, Any]:
    try:
        meta = Metadata.model_validate(body.definition.get("metadata"))
        tier = body.definition["risk"]["tier"]
    except (ValueError, KeyError, TypeError) as exc:
        raise PlatformError(
            "INVALID_REQUEST", "definition needs metadata (with owner, cost center) and risk"
        ) from exc
    if meta.org_id != claims.org_id:
        raise PlatformError("FORBIDDEN", "definition belongs to another organization")
    wanted: dict[str, dict[str, Any]] = {
        next(iter(t)) if isinstance(t, dict) else t: (next(iter(t.values())) if isinstance(t, dict) else {})
        for t in body.definition.get("tools", [])
    }
    async with db.tx(claims.org_id) as conn:
        agent_id = await conn.fetchval(
            "INSERT INTO agents (org_id, agent_id, name, owner_team, accountable_user, cost_center, risk_tier)"
            " VALUES ($1,$2,$3,$4,$5,$6,$7) ON CONFLICT (org_id, name) DO UPDATE SET updated_at=now() RETURNING agent_id",
            claims.org_id,
            new_id("agt"),
            meta.name,
            meta.owner_team,
            meta.accountable_user,
            meta.cost_center,
            tier,
        )
        old = await conn.fetchrow(
            "SELECT version_id, definition FROM agent_versions WHERE agent_id=$1 AND semver=$2",
            agent_id,
            body.semver,
        )
        if old:
            if json.loads(old["definition"]) != body.definition:
                raise PlatformError("IDEMPOTENCY_CONFLICT", "versions are immutable: use a new semver")
            return {"agent_id": agent_id, "version_id": old["version_id"]}
        version_id = new_id("ver")
        await conn.execute(
            "INSERT INTO agent_versions (org_id, version_id, agent_id, semver, definition, status, stage, live_at)"
            " VALUES ($1,$2,$3,$4,$5,'active', CASE WHEN $6 THEN 'live' ELSE 'candidate' END, CASE WHEN $6 THEN now() END)",
            claims.org_id,
            version_id,
            agent_id,
            body.semver,
            json.dumps(body.definition),
            body.bypass_reason is not None,
        )
        if body.bypass_reason:
            await conn.execute(ADOPT, version_id)
            await note(
                conn, claims, "evals.bypassed", {"version_id": version_id, "reason": body.bypass_reason}
            )
        try:
            for tool, constraints in wanted.items():
                await conn.execute(
                    "INSERT INTO tool_grants (org_id, version_id, tool_name, constraints) VALUES ($1,$2,$3,$4)",
                    claims.org_id,
                    version_id,
                    tool,
                    json.dumps(constraints),
                )
        except ForeignKeyViolation as exc:
            raise PlatformError("INVALID_REQUEST", f"unregistered tool {tool}") from exc
    return {"agent_id": agent_id, "version_id": version_id}


class Traffic(BaseModel):
    percent: int = Field(ge=0, le=100)
    bypass_reason: str | None = Field(default=None, min_length=10, max_length=500)


@app.post("/v1/versions/{version_id}/traffic")
async def traffic(version_id: str, body: Traffic, claims: Admin) -> dict[str, Any]:
    """Give a version a share of new conversations, or all of them at 100. It must have passed its evals (ORCH-F11)."""
    if body.bypass_reason and not claims.recently_verified():
        raise PlatformError("STEP_UP_REQUIRED", "confirm your identity again to skip the evals")
    async with db.tx(claims.org_id) as conn:
        agent_id = await conn.fetchval(
            # Taking a version out must work even while it, its agent or everything is switched off.
            "SELECT v.agent_id FROM agent_versions v JOIN agents a USING (org_id, agent_id)"  # noqa: S608
            f" JOIN agent_identities i USING (org_id, version_id) WHERE v.version_id=$1 AND ($2 = 0 OR {USABLE}) FOR UPDATE OF a",
            version_id,
            body.percent,
        )
        if agent_id is None:
            raise PlatformError("NOT_FOUND", "no such usable version")
        latest = "SELECT decision FROM scorecards WHERE version_id=$1 ORDER BY created_at DESC LIMIT 1"
        if body.percent and not body.bypass_reason and await conn.fetchval(latest, version_id) != "pass":
            raise PlatformError("POLICY_DENIED", "this version has not passed its evals")
        await conn.execute(
            "UPDATE agent_versions SET canary_percent=0, updated_at=now() WHERE agent_id=$1 AND canary_percent>0",
            agent_id,
        )
        if body.percent == 100:
            change = (
                "UPDATE agent_versions SET stage='live', live_at=now(), updated_at=now() WHERE version_id=$1"
            )
            await conn.execute(change, version_id)
            await conn.execute(ADOPT, version_id)
        elif body.percent:
            change = "UPDATE agent_versions SET canary_percent=$2, updated_at=now() WHERE version_id=$1"
            await conn.execute(change, version_id, body.percent)
        detail = {
            "version_id": version_id,
            "percent": body.percent,
            "evals_skipped_because": body.bypass_reason,
        }
        await note(conn, claims, "version.traffic", detail)
    await announce(claims, f"traffic.{body.percent}", version_id)
    return {"version_id": version_id, "percent": body.percent}


class Scorecard(BaseModel):
    decision: Literal["pass", "fail"]
    baseline_version_id: str | None = None
    report: dict[str, Any]


@app.post("/v1/versions/{version_id}/scorecard", status_code=201)
async def attach(
    version_id: str, body: Scorecard, claims: Admin, x_service_key: Annotated[str, Header()]
) -> dict[str, str]:
    """Only eval-service can write a scorecard, so nobody can type in a pass (EVAL-F12)."""
    if not hmac.compare_digest(x_service_key.encode(), env("EVAL_KEY").encode()):
        raise PlatformError("FORBIDDEN", "scorecards come from eval-service")
    scorecard_id = new_id("evr")
    try:
        async with db.tx(claims.org_id) as conn:
            await conn.execute(
                "INSERT INTO scorecards (org_id, scorecard_id, version_id, baseline_version_id, decision, report)"
                " VALUES ($1,$2,$3,$4,$5,$6)",
                claims.org_id,
                scorecard_id,
                version_id,
                body.baseline_version_id,
                body.decision,
                json.dumps(body.report),
            )
    except ForeignKeyViolation as exc:
        raise PlatformError("NOT_FOUND", "no such version") from exc
    return {"scorecard_id": scorecard_id}


@app.get("/v1/agents/{name}/versions")
async def versions(name: str, claims: Admin) -> list[dict[str, Any]]:
    """Every version of one agent with its latest scorecard: the data behind the agent page."""
    async with db.tx(claims.org_id) as conn:
        rows = await conn.fetch(
            "SELECT v.version_id, v.semver, v.stage, v.canary_percent, v.live_at, v.created_at, i.status AS identity,"
            " v.definition->'instructions'->'prompts' AS prompts, s.decision, s.report, s.created_at AS scored_at"
            " FROM agents a JOIN agent_versions v USING (org_id, agent_id) JOIN agent_identities i USING (org_id, version_id)"
            " LEFT JOIN LATERAL (SELECT * FROM scorecards c WHERE c.org_id=v.org_id AND c.version_id=v.version_id"
            "   ORDER BY c.created_at DESC LIMIT 1) s ON true"
            " WHERE a.name=$1 ORDER BY v.created_at DESC LIMIT 50",
            name,
        )
    if not rows:
        raise PlatformError("NOT_FOUND", "no such agent")
    return [
        dict(x) | {"prompts": json.loads(x["prompts"] or "{}"), "report": json.loads(x["report"] or "null")}
        for x in rows
    ]


class Switch(BaseModel):
    level: Literal["tool", "version", "agent", "model", "tenant"]
    target: str = Field(min_length=1, max_length=200)
    active: bool = True
    reason: str = Field(min_length=3, max_length=500)


@app.post("/v1/kill-switch")
async def kill_switch(body: Switch, claims: Admin) -> dict[str, Any]:
    """Turns something off, or back on, from the next call (TRUST-F31). Both directions are recorded."""
    async with db.tx(claims.org_id) as conn:
        if not body.active:
            row = await conn.fetchrow(
                "UPDATE kill_switches SET reversed_by=$3, reversed_at=now(), updated_at=now()"
                " WHERE level=$1 AND target=$2 AND reversed_at IS NULL RETURNING switch_id",
                body.level,
                body.target,
                claims.sub,
            )
            if row is None:
                raise PlatformError("NOT_FOUND", "nothing is switched off there")
            switch_id = row["switch_id"]
        else:
            known = {
                "tool": "SELECT 1 FROM tools WHERE name=$1",
                "version": "SELECT 1 FROM agent_versions WHERE version_id=$1",
                "agent": "SELECT 1 FROM agents WHERE name=$1",
                "model": "SELECT 1 FROM model_catalog WHERE model_id=$1",
                "tenant": "SELECT 1 FROM organizations WHERE org_id=$1",
            }
            # A typo in an emergency must not look like success.
            if not await conn.fetchval(known[body.level], body.target):
                raise PlatformError("NOT_FOUND", f"no such {body.level}")
            switch_id = new_id("ksw")
            try:
                await conn.execute(
                    "INSERT INTO kill_switches (org_id, switch_id, level, target, reason, created_by) VALUES ($1,$2,$3,$4,$5,$6)",
                    claims.org_id,
                    switch_id,
                    body.level,
                    body.target,
                    body.reason,
                    claims.sub,
                )
            except UniqueViolation as exc:
                raise PlatformError("IDEMPOTENCY_CONFLICT", "already switched off") from exc
    await announce(claims, f"kill_switch.{'on' if body.active else 'off'}.{body.level}", body.target)
    return {"switch_id": switch_id, "level": body.level, "target": body.target, "active": body.active}


@app.get("/v1/kill-switch")
async def switches(claims: Admin) -> list[dict[str, Any]]:
    async with db.tx(claims.org_id) as conn:
        rows = await conn.fetch("SELECT * FROM kill_switches ORDER BY created_at DESC LIMIT 200")
    return [dict(r) | {"active": r["reversed_at"] is None} for r in rows]


@app.get("/v1/kill-switch/targets")
async def switch_targets(claims: Admin) -> dict[str, list[dict[str, str]]]:
    """Everything that can be switched off, so nobody has to type an ID in an emergency."""
    find = {
        "tool": "SELECT name AS target, name AS label FROM tools ORDER BY name",
        "version": "SELECT v.version_id AS target, a.name || ' ' || v.semver AS label FROM agent_versions v JOIN agents a USING (org_id, agent_id)"
        " WHERE v.stage='live' OR v.canary_percent>0 ORDER BY a.name, v.live_at DESC NULLS LAST",
        "agent": "SELECT name AS target, name AS label FROM agents ORDER BY name",
        "model": "SELECT model_id AS target, model_id AS label FROM model_catalog WHERE status='active' ORDER BY model_id",
        "tenant": "SELECT org_id AS target, name AS label FROM organizations",
    }
    async with db.tx(claims.org_id) as conn:
        return {level: [dict(r) for r in await conn.fetch(query)] for level, query in find.items()}


# Usable versions only. When the newest is switched off, the one before it takes over.
USABLE = """v.status='active' AND i.status='active' AND NOT EXISTS (
  SELECT 1 FROM kill_switches k WHERE k.reversed_at IS NULL AND (k.level, k.target) IN
    (('version', v.version_id), ('agent', a.name), ('tenant', v.org_id)))"""


@app.get("/v1/agents")
async def agents(claims: Caller) -> list[dict[str, Any]]:
    async with db.tx(claims.org_id) as conn:
        rows = await conn.fetch(
            "SELECT a.agent_id, a.name, a.owner_team, a.cost_center, a.risk_tier, a.status,"  # noqa: S608
            " v.version_id, v.semver, v.stage, v.canary_percent FROM agents a JOIN agent_versions v USING (org_id, agent_id)"
            f" JOIN agent_identities i USING (org_id, version_id) WHERE {USABLE} AND (v.stage='live' OR v.canary_percent>0)"
            " ORDER BY a.name, v.live_at DESC NULLS LAST"
        )
    canaries = {r["name"]: r for r in rows if r["canary_percent"]}
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        if r["stage"] == "live" and r["name"] not in out:
            c = canaries.get(r["name"])
            canary = {"version_id": c["version_id"], "percent": c["canary_percent"]} if c else None
            out[r["name"]] = {k: v for k, v in dict(r).items() if k not in ("stage", "canary_percent")} | {
                "canary": canary
            }
    return list(out.values())


@app.get("/v1/versions/{version_id}")
async def version(
    version_id: str, claims: Annotated[Claims, Depends(claims_for("knowledge.search_knowledge", agents=True))]
) -> dict[str, Any]:
    """Every gateway asks this on every call, so a revoked or switched-off agent stops at once."""
    async with db.tx(claims.org_id) as conn:
        v = await conn.fetchrow(
            "SELECT v.version_id, v.semver, v.definition, a.agent_id, a.name, v.definition->'risk'->>'tier' AS risk_tier FROM agent_versions v"  # noqa: S608
            " JOIN agents a USING (org_id, agent_id) JOIN agent_identities i USING (org_id, version_id)"
            f" WHERE v.version_id=$1 AND {USABLE}",
            version_id,
        )
        grants = await conn.fetch(
            "SELECT t.name, t.server_url, t.description, t.input_schema, t.output_fields, t.field_classes, t.risk_tier, g.constraints"
            " FROM tool_grants g JOIN tools t ON (t.org_id, t.name) = (g.org_id, g.tool_name)"
            " WHERE g.version_id=$1 ORDER BY t.name",
            version_id,
        )
        off = await conn.fetch("SELECT level, target FROM kill_switches WHERE reversed_at IS NULL")
    if v is None:
        raise PlatformError("NOT_FOUND", "no such active agent version")
    return dict(v) | {
        "definition": json.loads(v["definition"]),
        "disabled_tools": [k["target"] for k in off if k["level"] == "tool"],
        "disabled_models": [k["target"] for k in off if k["level"] == "model"],
        "grants": [
            dict(g) | {k: json.loads(g[k]) for k in ("input_schema", "constraints", "field_classes")}
            for g in grants
        ],
    }
