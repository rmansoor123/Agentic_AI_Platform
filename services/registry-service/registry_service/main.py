"""System of record for agents, versions, tools and grants."""

import hmac
import json
import logging
import re
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal

from common.audit import note
from common.auth import Claims, claims_for, require_claims
from common.clients import Services
from common.config import env
from common.errors import PlatformError
from common.events import Outbox
from common.fingerprint import fingerprint
from common.ids import new_id
from common.service import create_app
from common.tenancy import ForeignKeyViolation, TenantDB, UniqueViolation
from fastapi import Depends, FastAPI, Header
from pydantic import AfterValidator, BaseModel, Field, model_validator
from schemas.pack import data_classes

from registry_service import reviews

log = logging.getLogger("registry-service")
db: TenantDB
services: Services
events: Outbox


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    global db, services, events
    db, services = await TenantDB.connect(env("DATABASE_URL")), Services()
    events = Outbox(db)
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
        async with db.tx(claims.org_id) as conn:
            await events.add(conn, "registry.changes", event)
        events.send_soon()
    except Exception:
        log.exception("could not announce %s of %s", change, target)


class Metadata(BaseModel):
    name: str = Field(pattern=r"^[a-z][a-z0-9-]+$")
    org_id: str
    owner_team: str = Field(min_length=1)
    accountable_user: str = Field(min_length=1)
    cost_center: str = Field(min_length=1)


def known_class(name: str) -> str:
    """The platform's own classes and those that an installed pack explains (TRUST-F20)."""
    if name not in data_classes():
        raise ValueError(f"unknown data class {name}")
    return name


DataClass = Annotated[str, AfterValidator(known_class)]


class ToolIn(BaseModel):
    name: str = Field(pattern=r"^[a-z-]+\.[a-z_]+$")
    version: str = Field(default="1.0.0", pattern=r"^\d{1,4}\.\d{1,4}\.\d{1,4}$")
    server_url: str
    description: str
    input_schema: dict[str, Any]
    output_fields: list[str]
    field_classes: dict[str, DataClass] = {}
    risk_tier: str = Field(pattern=r"^T[0-4]$")
    owner_team: str = Field(min_length=1)
    cost_center: str = Field(min_length=1)


class VersionIn(BaseModel):
    semver: str
    definition: dict[str, Any]
    bypass_reason: str | None = Field(
        default=None, min_length=10, max_length=500
    )  # live at once, without evals


class ServerIn(BaseModel):
    server_url: str = Field(pattern=r"^http://[a-z0-9-]+:\d+(/[a-z0-9-]+)*/mcp$", max_length=200)
    image: str = Field(min_length=3, max_length=300)
    tools: list[ToolIn] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def pinned(self) -> "ServerIn":
        tag = self.image.rpartition("/")[2].partition(":")[2]
        if "@sha256:" not in self.image and tag in ("", "latest"):
            raise ValueError("name one exact image: a digest or a fixed tag, never latest")
        if any(t.server_url != self.server_url for t in self.tools):
            raise ValueError("every tool must belong to this server")
        return self


# A description is read by the model as if the platform had written it. These have no business in one.
PLANTED = re.compile(
    r"ignore (all|any|your|the|previous)|system prompt|do not (tell|mention|reveal)|instead of (the|any) other|<[a-z/]|https?://|[\u200b-\u200f\u2060\ufeff]",
    re.I,
)


@app.post("/v1/tool-servers", status_code=201)
async def vet_server(body: ServerIn, claims: Caller) -> dict[str, Any]:
    """A security reviewer approves a server, its image and the exact text of its tools (TRUST-F32)."""
    if "reviewer:agent-security" not in claims.roles or claims.actor:
        raise PlatformError("FORBIDDEN", "a security reviewer must approve tool servers")
    if odd := sorted(
        t.name for t in body.tools if PLANTED.search(json.dumps(t.input_schema) + t.description)
    ):
        raise PlatformError("POLICY_DENIED", f"text that could instruct the model in: {', '.join(odd)}")
    approved = {f"{t.name}@{t.version}": fingerprint(t.model_dump()) for t in body.tools}
    async with db.tx(claims.org_id) as conn:
        before = await conn.fetchrow(
            "SELECT image, fingerprints FROM tool_servers WHERE server_url=$1 FOR UPDATE", body.server_url
        )
        if before and before["image"] == body.image and json.loads(before["fingerprints"]) == approved:
            return {"server_url": body.server_url, "approved": sorted(approved)}
        await conn.execute(
            "INSERT INTO tool_servers (org_id, server_url, image, fingerprints, vetted_by) VALUES ($1,$2,$3,$4,$5)"
            " ON CONFLICT (org_id, server_url) DO UPDATE SET image=$3, fingerprints=$4, vetted_by=$5, updated_at=now()",
            claims.org_id,
            body.server_url,
            body.image,
            json.dumps(approved),
            claims.sub,
        )
        detail = {"server_url": body.server_url, "image": body.image, "tools": approved}
        await note(conn, claims, "tool_server.vetted", detail)
    return {"server_url": body.server_url, "approved": sorted(approved)}


CONTRACT = ("input_schema", "output_fields", "risk_tier")


@app.put("/v1/tools")
async def put_tool(t: ToolIn, claims: Admin) -> dict[str, str]:
    """Only as the security reviewer approved it. What a version accepts and returns never changes, because agents
    rely on it; a new version can stand beside the old one (TOOL-F12)."""
    row = t.model_dump()
    async with db.tx(claims.org_id) as conn:
        vetted = await conn.fetchval(
            "SELECT fingerprints FROM tool_servers WHERE server_url=$1", t.server_url
        )
        if vetted is None or json.loads(vetted).get(f"{t.name}@{t.version}") != fingerprint(row):
            raise PlatformError(
                "POLICY_DENIED", "a security reviewer has not approved this server with this tool"
            )
        old = await conn.fetchrow(
            "SELECT input_schema, output_fields, risk_tier FROM tool_versions WHERE name=$1 AND version=$2",
            t.name,
            t.version,
        )
        if old and {k: old[k] if k != "input_schema" else json.loads(old[k]) for k in CONTRACT} != {
            k: row[k] for k in CONTRACT
        }:
            raise PlatformError(
                "IDEMPOTENCY_CONFLICT", "this version has another contract: use a new version"
            )
        values = (
            claims.org_id,
            t.name,
            t.server_url,
            t.description,
            json.dumps(t.input_schema),
            t.output_fields,
            t.risk_tier,
            json.dumps(t.field_classes),
            t.version,
        )
        newest = await conn.fetchval("SELECT version FROM tools WHERE name=$1", t.name)
        if newest is None or numbers(t.version) >= numbers(newest):
            await conn.execute(
                "INSERT INTO tools (org_id, name, server_url, description, input_schema, output_fields, risk_tier,"
                " field_classes, version, owner_team, cost_center) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)"
                " ON CONFLICT (org_id, name) DO UPDATE SET server_url=$3, description=$4, input_schema=$5, output_fields=$6,"
                " risk_tier=$7, field_classes=$8, version=$9, owner_team=$10, cost_center=$11, updated_at=now()",
                *values,
                t.owner_team,
                t.cost_center,
            )
        await conn.execute(
            "INSERT INTO tool_versions (org_id, name, server_url, description, input_schema, output_fields, risk_tier,"
            " field_classes, version) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9) ON CONFLICT (org_id, name, version)"
            " DO UPDATE SET server_url=$3, description=$4, field_classes=$8, updated_at=now()",
            *values,
        )
    await announce(claims, "tool", t.name)
    return {"name": t.name, "version": t.version}


def numbers(version: str) -> tuple[int, ...]:
    return tuple(map(int, version.split(".")))


class Deprecation(BaseModel):
    notice: str = Field(min_length=10, max_length=300)


@app.post("/v1/tools/{name}/versions/{version}/deprecate")
async def deprecate(name: str, version: str, body: Deprecation, claims: Admin) -> dict[str, str]:
    """It keeps working, but each call warns, and new agent versions get the newest version."""
    async with db.tx(claims.org_id) as conn:
        done = await conn.fetchval(
            "UPDATE tool_versions SET deprecated_at=coalesce(deprecated_at, now()), notice=$3, updated_at=now()"
            " WHERE name=$1 AND version=$2 RETURNING name",
            name,
            version,
            body.notice,
        )
        if done is None:
            raise PlatformError("NOT_FOUND", "no such version of this tool")
        await note(conn, claims, "tool.deprecated", {"tool": f"{name}@{version}", "notice": body.notice})
    await announce(claims, "tool", name)
    return {"name": name, "version": version, "status": "deprecated"}


@app.get("/v1/tools")
async def tools(claims: Admin) -> list[dict[str, Any]]:
    """The tool catalog, with the agents in service that use each tool."""
    async with db.tx(claims.org_id) as conn:
        rows = await conn.fetch(
            "SELECT t.name, t.description, t.risk_tier, t.owner_team, t.server_url, t.input_schema, t.field_classes,"
            " t.updated_at, t.version, coalesce(u.agents, '{}') AS used_by,"
            " (SELECT jsonb_agg(jsonb_build_object('version', x.version, 'deprecated', x.deprecated_at IS NOT NULL, 'notice', x.notice) ORDER BY x.created_at)"
            "   FROM tool_versions x WHERE x.name=t.name) AS versions FROM tools t LEFT JOIN ("
            "   SELECT g.org_id, g.tool_name, array_agg(DISTINCT a.name ORDER BY a.name) AS agents FROM tool_grants g"
            "   JOIN agent_versions v USING (org_id, version_id) JOIN agents a USING (org_id, agent_id)"
            "   WHERE g.revoked_at IS NULL AND (v.stage='live' OR v.canary_percent>0) GROUP BY 1, 2"
            " ) u ON (u.org_id, u.tool_name) = (t.org_id, t.name) ORDER BY t.name"
        )
    return [
        dict(r) | {k: json.loads(r[k]) for k in ("input_schema", "field_classes", "versions")} for r in rows
    ]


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


# An agent version keeps the tool version it was tested with; a new agent version gets the newest.
GRANT = (
    "INSERT INTO tool_grants (org_id, version_id, tool_name, constraints, tool_version)"
    " VALUES ($1,$2,$3,$4, coalesce((SELECT version FROM tools WHERE name=$3), '1.0.0'))"
)


def granted(definition: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Each tool of a definition with its limits. An entry is a name, or a name with limits."""
    return {
        next(iter(t)) if isinstance(t, dict) else t: (next(iter(t.values())) if isinstance(t, dict) else {})
        for t in definition.get("tools", [])
    }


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
    wanted = granted(body.definition)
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
        if await conn.fetchval("SELECT status FROM agents WHERE agent_id=$1", agent_id) == "retired":
            raise PlatformError("POLICY_DENIED", "this agent is retired: a new agent needs a new name")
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
            "INSERT INTO agent_versions (org_id, version_id, agent_id, semver, definition, status, stage, live_at, created_by)"
            " VALUES ($1,$2,$3,$4,$5,'active', CASE WHEN $6 THEN 'live' ELSE 'candidate' END, CASE WHEN $6 THEN now() END, $7)",
            claims.org_id,
            version_id,
            agent_id,
            body.semver,
            json.dumps(body.definition),
            body.bypass_reason is not None,
            claims.sub,
        )
        try:
            for tool, constraints in wanted.items():
                await conn.execute(
                    GRANT,
                    claims.org_id,
                    version_id,
                    tool,
                    json.dumps(constraints),
                )
        except ForeignKeyViolation as exc:
            raise PlatformError("INVALID_REQUEST", f"unregistered tool {tool}") from exc
        if body.bypass_reason:
            await must_be_reviewed(conn, version_id)  # a reason can replace evals, never reviews
            await conn.execute(ADOPT, version_id)
            await serve_status(conn, agent_id)
            await note(
                conn, claims, "evals.bypassed", {"version_id": version_id, "reason": body.bypass_reason}
            )
    return {"agent_id": agent_id, "version_id": version_id}


# ---- Reviews and status (DEV-F11, REG-F03, TRUST-F27, ADR-0028) ----

LATEST_SCORE = "SELECT decision FROM scorecards WHERE version_id=$1 ORDER BY created_at DESC LIMIT 1"


async def review_state(conn: Any, version_id: str) -> tuple[str, list[dict[str, Any]]]:
    """The tier that decides who reviews this version, and every decision so far."""
    v = await conn.fetchrow(
        "SELECT v.definition->'risk'->>'tier' AS declared, a.risk_tier, ARRAY(SELECT t.risk_tier FROM tool_grants g"
        " JOIN tools t ON (t.org_id, t.name) = (g.org_id, g.tool_name) WHERE g.version_id=v.version_id) AS tools"
        " FROM agent_versions v JOIN agents a USING (org_id, agent_id) WHERE v.version_id=$1",
        version_id,
    )
    if v is None:
        raise PlatformError("NOT_FOUND", "no such version")
    if not {v["declared"], v["risk_tier"]} <= set(reviews.TIERS):
        raise PlatformError("INVALID_REQUEST", "the definition has no known risk tier")
    rows = await conn.fetch(
        "SELECT reviewer_role, reviewer, decision, conditions, reason, created_at FROM agent_reviews"
        " WHERE version_id=$1 ORDER BY created_at",
        version_id,
    )
    return reviews.review_tier(v["declared"], v["risk_tier"], v["tools"]), [dict(r) for r in rows]


async def must_be_reviewed(conn: Any, version_id: str) -> None:
    tier, decisions = await review_state(conn, version_id)
    if waiting := reviews.missing(tier, decisions):
        raise PlatformError("POLICY_DENIED", f"tier {tier} still needs approval by: {', '.join(waiting)}")


async def serve_status(conn: Any, agent_id: str) -> None:
    """The first customers turn a draft into a pilot. Production is a decision of its own."""
    change = "UPDATE agents SET status='pilot', updated_at=now() WHERE agent_id=$1 AND status='draft'"
    await conn.execute(change, agent_id)


@app.post("/v1/versions/{version_id}/submit")
async def submit(version_id: str, claims: Admin) -> dict[str, Any]:
    """Ask for the reviews this version needs. Tiers L0 and L1 are approved at once, and that is recorded too."""
    async with db.tx(claims.org_id) as conn:
        first = await conn.fetchval(
            "UPDATE agent_versions v SET submitted_at=now(), updated_at=now() FROM agents a WHERE v.version_id=$1"
            " AND v.submitted_at IS NULL AND (a.org_id, a.agent_id) = (v.org_id, v.agent_id) AND a.status<>'retired' RETURNING 1",
            version_id,
        )
        tier, decisions = await review_state(conn, version_id)
        waiting = reviews.missing(tier, decisions)
        if first and not reviews.NEEDED[tier]:
            await conn.execute(
                "INSERT INTO agent_reviews (org_id, review_id, version_id, reviewer_role, reviewer, decision, reason)"
                " VALUES ($1,$2,$3,$4,$4,'approved',$5)",
                claims.org_id,
                new_id("rev"),
                version_id,
                reviews.AUTOMATIC,
                f"tier {tier} needs no reviewer",
            )
        if first:
            await note(
                conn, claims, "version.submitted", {"version_id": version_id, "tier": tier, "needs": waiting}
            )
    return {"version_id": version_id, "tier": tier, "waiting_for": waiting}


def reviewer(claims: Caller) -> Claims:
    if claims.actor or not (review_roles(claims) or "platform_admin" in claims.roles):
        raise PlatformError("FORBIDDEN", "an agent reviewer role is required")
    return claims


def review_roles(claims: Claims) -> set[str]:
    return {r.removeprefix("reviewer:") for r in claims.roles if r.startswith("reviewer:agent-")}


Reviewer = Annotated[Claims, Depends(reviewer)]


class Review(BaseModel):
    role: Literal["agent-security", "agent-privacy", "agent-risk"]
    decision: Literal["approved", "approved_with_conditions", "rejected"]
    conditions: str | None = Field(default=None, min_length=5, max_length=1000)
    reason: str | None = Field(default=None, min_length=5, max_length=1000)

    @model_validator(mode="after")
    def explained(self) -> "Review":
        if self.decision == "approved_with_conditions" and not self.conditions:
            raise ValueError("write down the conditions")
        if self.decision == "rejected" and not self.reason:
            raise ValueError("a rejection needs a reason")
        return self


@app.post("/v1/versions/{version_id}/reviews", status_code=201)
async def review(version_id: str, body: Review, claims: Reviewer) -> dict[str, Any]:
    """One person, one role, and never the person who made the version. Decisions are added, never changed."""
    if body.role not in review_roles(claims):
        raise PlatformError("FORBIDDEN", f"you do not review for {body.role}")
    async with db.tx(claims.org_id) as conn:
        v = await conn.fetchrow(
            "SELECT created_by, submitted_at FROM agent_versions WHERE version_id=$1 FOR UPDATE", version_id
        )
        if v is None or v["submitted_at"] is None:
            raise PlatformError("NOT_FOUND", "no such version is waiting for review")
        if v["created_by"] == claims.sub:
            raise PlatformError("FORBIDDEN", "somebody else has to review your version")
        tier, decisions = await review_state(conn, version_id)
        if body.role not in reviews.NEEDED[tier]:
            raise PlatformError("INVALID_REQUEST", f"tier {tier} needs no review by {body.role}")
        if any(d["reviewer"] == claims.sub and d["reviewer_role"] != body.role for d in decisions):
            raise PlatformError(
                "FORBIDDEN", "you already reviewed it in another role: a second person is needed"
            )
        await conn.execute(
            "INSERT INTO agent_reviews (org_id, review_id, version_id, reviewer_role, reviewer, decision, conditions, reason)"
            " VALUES ($1,$2,$3,$4,$5,$6,$7,$8)",
            claims.org_id,
            new_id("rev"),
            version_id,
            body.role,
            claims.sub,
            body.decision,
            body.conditions,
            body.reason,
        )
        waiting = reviews.missing(*await review_state(conn, version_id))
    await announce(claims, f"review.{body.decision}", version_id)
    return {"version_id": version_id, "tier": tier, "waiting_for": waiting}


@app.get("/v1/reviews/pending")
async def pending(claims: Reviewer) -> list[dict[str, Any]]:
    """Versions that wait for the caller's roles (an administrator sees all), with what is needed to decide."""
    mine, out = review_roles(claims), []
    async with db.tx(claims.org_id) as conn:
        rows = await conn.fetch(
            "SELECT v.version_id, v.semver, v.definition, v.created_by, v.submitted_at, a.name, a.status,"
            " (SELECT l.definition FROM agent_versions l WHERE (l.org_id, l.agent_id) = (v.org_id, v.agent_id) AND l.stage='live'"
            "   ORDER BY l.live_at DESC LIMIT 1) AS in_service"
            " FROM agent_versions v JOIN agents a USING (org_id, agent_id)"
            " WHERE v.submitted_at IS NOT NULL AND v.live_at IS NULL AND a.status<>'retired' ORDER BY v.submitted_at LIMIT 100"
        )
        for r in rows:
            tier, decisions = await review_state(conn, r["version_id"])
            waiting = reviews.missing(tier, decisions)
            if not waiting or not ("platform_admin" in claims.roles or mine & set(waiting)):
                continue
            tools = await conn.fetch(
                "SELECT t.name, t.risk_tier FROM tool_grants g JOIN tools t ON (t.org_id, t.name) = (g.org_id, g.tool_name)"
                " WHERE g.version_id=$1 ORDER BY t.name",
                r["version_id"],
            )
            definition = json.loads(r["definition"])
            before = json.loads(r["in_service"]) if r["in_service"] else None
            out.append(
                {k: r[k] for k in ("version_id", "name", "semver", "status", "created_by", "submitted_at")}
                | {
                    "tier": tier,
                    "waiting_for": waiting,
                    "decisions": decisions,
                    "scorecard": await conn.fetchval(LATEST_SCORE, r["version_id"]),
                    "card": reviews.card(definition, [dict(t) for t in tools]),
                    "first_version": before is None,
                    "changes": reviews.changes(before, definition),
                }
            )
    return out


class NewStatus(BaseModel):
    status: Literal["pilot", "production", "retired"]
    reason: str = Field(min_length=5, max_length=500)


@app.post("/v1/agents/{name}/status")
async def set_status(name: str, body: NewStatus, claims: Admin, authorization: Auth) -> dict[str, Any]:
    """draft, pilot, production, retired. Forward only, and each step has its condition (REG-F03)."""
    if body.status == "retired" and not claims.recently_verified():
        raise PlatformError("STEP_UP_REQUIRED", "retiring is final: confirm your identity again")
    async with db.tx(claims.org_id) as conn:
        a = await conn.fetchrow("SELECT agent_id, status FROM agents WHERE name=$1 FOR UPDATE", name)
        if a is None:
            raise PlatformError("NOT_FOUND", "no such agent")
        repeated = a["status"] == body.status == "retired"  # finishes a retirement that was interrupted
        if not repeated and body.status not in reviews.MOVES[a["status"]]:
            raise PlatformError(
                "IDEMPOTENCY_CONFLICT", f"an agent cannot go from {a['status']} to {body.status}"
            )
        every = [
            r["version_id"]
            for r in await conn.fetch(
                "SELECT version_id FROM agent_versions WHERE agent_id=$1 ORDER BY live_at DESC NULLS LAST, created_at DESC",
                a["agent_id"],
            )
        ]
        if body.status != "retired":
            live = await conn.fetchval(
                "SELECT version_id FROM agent_versions WHERE agent_id=$1 AND stage='live' ORDER BY live_at DESC LIMIT 1",
                a["agent_id"],
            )
            if live is None:
                raise PlatformError("POLICY_DENIED", "no version of this agent is in service yet")
            await must_be_reviewed(conn, live)
            if await conn.fetchval(LATEST_SCORE, live) != "pass":
                raise PlatformError("POLICY_DENIED", "the version in service has not passed its evals")
        if not repeated:
            await conn.execute(
                "UPDATE agents SET status=$2, updated_at=now() WHERE agent_id=$1", a["agent_id"], body.status
            )
            detail = {"agent": name, "from": a["status"], "to": body.status, "reason": body.reason}
            await note(conn, claims, "agent.status", detail)
        if body.status == "retired":
            await conn.execute(
                "UPDATE agent_versions SET canary_percent=0, updated_at=now() WHERE agent_id=$1 AND canary_percent>0",
                a["agent_id"],
            )
            gone = await conn.fetch(
                "UPDATE tool_grants SET revoked_at=now(), updated_at=now() WHERE version_id=ANY($1) AND revoked_at IS NULL"
                " RETURNING version_id, tool_name",
                every,
            )
            if gone:
                detail = {"agent": name, "grants": [f"{g['version_id']} {g['tool_name']}" for g in gone]}
                await note(conn, claims, "grants.revoked", detail)
    if body.status == "retired":
        # The agent already stopped with the change above. This also ends its identities, for good.
        token = authorization.split(" ", 1)[1]
        for version_id in every:
            await services.call("POST", "IDENTITY", f"/v1/agent-identities/{version_id}:revoke", token)
    await announce(claims, f"status.{body.status}", name)
    return {"name": name, "status": body.status, "versions": len(every)}


class Reconcile(BaseModel):
    version_id: str | None = None  # every version that serves somebody if left out


@app.post("/v1/grants:reconcile")
async def reconcile(body: Reconcile, claims: Admin) -> list[dict[str, Any]]:
    """Makes the stored tool grants equal to each definition, and says what differed (DEV-F04). A revoked grant stays
    revoked, so nothing here gives a retired agent its tools back. To take a tool away for now, use the kill switch."""
    async with db.tx(claims.org_id) as conn:
        found = await conn.fetch(
            "SELECT v.version_id, v.definition, a.name, i.version_id IS NULL AS no_identity FROM agent_versions v"
            " JOIN agents a USING (org_id, agent_id) LEFT JOIN agent_identities i USING (org_id, version_id)"
            " WHERE a.status<>'retired' AND CASE WHEN $1::text IS NULL THEN v.stage='live' OR v.canary_percent>0"
            "   ELSE v.version_id=$1 END ORDER BY v.version_id FOR UPDATE OF v",
            body.version_id,
        )
        if body.version_id and not found:
            raise PlatformError("NOT_FOUND", "no such version of an agent that is not retired")
        ids = [v["version_id"] for v in found]
        stored: dict[str, dict[str, Any]] = {i: {} for i in ids}
        for g in await conn.fetch(
            "SELECT version_id, tool_name, constraints, revoked_at FROM tool_grants WHERE version_id=ANY($1)",
            ids,
        ):
            stored[g["version_id"]][g["tool_name"]] = g
        out = []
        for v in found:
            wanted, have = granted(json.loads(v["definition"])), stored[v["version_id"]]
            restored = sorted(wanted.keys() - have.keys())
            corrected = sorted(
                t for t, c in wanted.items() if t in have and json.loads(have[t]["constraints"]) != c
            )
            removed = sorted(t for t, g in have.items() if t not in wanted and g["revoked_at"] is None)
            for tool in restored + corrected:
                await conn.execute(
                    GRANT
                    + " ON CONFLICT (org_id, version_id, tool_name) DO UPDATE SET constraints=EXCLUDED.constraints, updated_at=now()",
                    claims.org_id,
                    v["version_id"],
                    tool,
                    json.dumps(wanted[tool]),
                )
            if removed:
                await conn.execute(
                    "UPDATE tool_grants SET revoked_at=now(), updated_at=now() WHERE version_id=$1 AND tool_name=ANY($2)",
                    v["version_id"],
                    removed,
                )
            what: dict[str, Any] = {"restored": restored, "corrected": corrected, "removed": removed}
            if any(what.values()):
                detail = {"agent": v["name"], "version_id": v["version_id"]} | what
                await note(conn, claims, "grants.reconciled", detail)
            out.append(
                {"agent": v["name"], "version_id": v["version_id"], "no_identity": v["no_identity"]} | what
            )
    for o in out:
        if o["restored"] or o["corrected"] or o["removed"]:
            await announce(claims, "grants", str(o["version_id"]))
    return out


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
        if body.percent:
            await must_be_reviewed(conn, version_id)
        if (
            body.percent
            and not body.bypass_reason
            and await conn.fetchval(LATEST_SCORE, version_id) != "pass"
        ):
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
        if body.percent:
            await serve_status(conn, agent_id)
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
USABLE = """v.status='active' AND i.status='active' AND a.status<>'retired' AND NOT EXISTS (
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
            "SELECT t.name, t.version, t.server_url, t.description, t.input_schema, t.output_fields, t.field_classes, t.risk_tier, g.constraints,"
            " CASE WHEN t.deprecated_at IS NOT NULL THEN t.notice END AS deprecated"
            " FROM tool_grants g JOIN tool_versions t ON (t.org_id, t.name, t.version) = (g.org_id, g.tool_name, g.tool_version)"
            " WHERE g.version_id=$1 AND g.revoked_at IS NULL ORDER BY t.name",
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
