"""System of record for agents, versions, tools and grants."""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any

from common.auth import Claims, require_claims
from common.config import env
from common.errors import PlatformError
from common.ids import new_id
from common.service import create_app
from common.tenancy import ForeignKeyViolation, TenantDB
from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field

db: TenantDB


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    global db
    db = await TenantDB.connect(env("DATABASE_URL"))
    yield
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
    risk_tier: str = Field(pattern=r"^T[0-4]$")
    owner_team: str = Field(min_length=1)
    cost_center: str = Field(min_length=1)


class VersionIn(BaseModel):
    semver: str
    definition: dict[str, Any]


@app.put("/v1/tools")
async def put_tool(t: ToolIn, claims: Admin) -> dict[str, str]:
    async with db.tx(claims.org_id) as conn:
        await conn.execute(
            "INSERT INTO tools (org_id, name, server_url, description, input_schema, output_fields, risk_tier,"
            " owner_team, cost_center) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9) ON CONFLICT (org_id, name) DO UPDATE"
            " SET server_url=$3, description=$4, input_schema=$5, output_fields=$6, risk_tier=$7, owner_team=$8,"
            " cost_center=$9, updated_at=now()",
            claims.org_id,
            t.name,
            t.server_url,
            t.description,
            json.dumps(t.input_schema),
            t.output_fields,
            t.risk_tier,
            t.owner_team,
            t.cost_center,
        )
    return {"name": t.name}


@app.post("/v1/agents/versions", status_code=201)
async def register(body: VersionIn, claims: Admin) -> dict[str, Any]:
    """Register an agent version. Versions are immutable; repeating an identical one is a no-op."""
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
            " VALUES ($1,$2,$3,$4,$5,$6,$7) ON CONFLICT (org_id, name) DO UPDATE SET owner_team=$4,"
            " accountable_user=$5, cost_center=$6, risk_tier=$7, updated_at=now() RETURNING agent_id",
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
            "INSERT INTO agent_versions (org_id, version_id, agent_id, semver, definition, status)"
            " VALUES ($1,$2,$3,$4,$5,'active')",
            claims.org_id,
            version_id,
            agent_id,
            body.semver,
            json.dumps(body.definition),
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


@app.get("/v1/agents")
async def agents(claims: Caller) -> list[dict[str, Any]]:
    async with db.tx(claims.org_id) as conn:
        rows = await conn.fetch(
            "SELECT DISTINCT ON (a.name) a.agent_id, a.name, a.owner_team, a.cost_center, a.risk_tier, a.status,"
            " v.version_id, v.semver FROM agents a JOIN agent_versions v USING (org_id, agent_id)"
            " ORDER BY a.name, v.created_at DESC"
        )
    return [dict(r) for r in rows]


@app.get("/v1/versions/{version_id}")
async def version(version_id: str, claims: Caller) -> dict[str, Any]:
    async with db.tx(claims.org_id) as conn:
        v = await conn.fetchrow(
            "SELECT v.version_id, v.semver, v.definition, a.agent_id, a.name, a.risk_tier FROM agent_versions v"
            " JOIN agents a USING (org_id, agent_id) WHERE v.version_id=$1 AND v.status='active'",
            version_id,
        )
        grants = await conn.fetch(
            "SELECT t.name, t.server_url, t.description, t.input_schema, t.output_fields, t.risk_tier, g.constraints"
            " FROM tool_grants g JOIN tools t ON (t.org_id, t.name) = (g.org_id, g.tool_name)"
            " WHERE g.version_id=$1 ORDER BY t.name",
            version_id,
        )
    if v is None:
        raise PlatformError("NOT_FOUND", "no such active agent version")
    return dict(v) | {
        "definition": json.loads(v["definition"]),
        "grants": [dict(g) | {k: json.loads(g[k]) for k in ("input_schema", "constraints")} for g in grants],
    }
