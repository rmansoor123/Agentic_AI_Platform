"""Identity service. M0 is an auth stub: seeded users, real signed tokens. OIDC arrives in M3."""

import hmac
import json
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal

from common.audit import note
from common.auth import DEFAULT_TTL_S, TOOL_TTL_S, Claims, require_claims, sign, tool_scope
from common.config import env
from common.errors import PlatformError
from common.ids import new_id
from common.service import create_app
from common.tenancy import TenantDB
from fastapi import Depends, FastAPI, Header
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


app = create_app("identity-service", ready=ready, lifespan=lifespan)


class DevTokenRequest(BaseModel):
    org_id: str
    user_id: str
    subtenant_id: str | None = None


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "Bearer"  # noqa: S105
    expires_in: int = DEFAULT_TTL_S


@app.post("/v1/dev/token")
async def dev_token(body: DevTokenRequest) -> TokenResponse:
    """Local sign-in without a password. Off unless AUTH_DEV_MODE=true."""
    if env("AUTH_DEV_MODE", "false") != "true":
        raise PlatformError("NOT_FOUND", "not found")
    async with db.tx(body.org_id) as conn:
        user = await conn.fetchrow("SELECT roles, subtenant_ids FROM users WHERE user_id = $1", body.user_id)
    if user is None or (body.subtenant_id and body.subtenant_id not in user["subtenant_ids"]):
        raise PlatformError("UNAUTHENTICATED", "unknown user or subtenant")
    claims = Claims(sub=body.user_id, org_id=body.org_id, subtenant_id=body.subtenant_id, roles=user["roles"])
    return TokenResponse(access_token=sign(claims, env("JWT_PRIVATE_KEY")))


class StepUp(BaseModel):
    code: str


@app.post("/v1/dev/step-up")
async def step_up(body: StepUp, claims: Annotated[Claims, Depends(require_claims)]) -> TokenResponse:
    """Stand-in for a second factor (TRUST-F13): the demo code is 000000. Off unless AUTH_DEV_MODE=true."""
    if env("AUTH_DEV_MODE", "false") != "true":
        raise PlatformError("NOT_FOUND", "not found")
    if claims.actor or body.code != "000000":
        raise PlatformError("UNAUTHENTICATED", "that code is not right")
    stronger = claims.model_copy(update={"step_up_at": int(time.time())})
    return TokenResponse(access_token=sign(stronger, env("JWT_PRIVATE_KEY")))


@app.get("/v1/me")
async def me(claims: Annotated[Claims, Depends(require_claims)]) -> Claims:
    return claims


# Each service has its own key, and each key opens only what that service needs (XC-SEC-03).
SERVICES = {
    "CHANNEL": {"exchange:agent", "exchange:task", "trigger"},
    "MEMORY": {"exchange:agent", "renew:remember"},
    "MCP": {"exchange:tool"},
    "RUNTIME": {"renew:continue"},
    "EVAL": {"exchange:agent", "sandbox"},
    "PROVISIONING": {"administer"},
    "OPERATOR": {"administer"},
}


def allow_service(key: str, permission: str) -> None:
    name = next(
        (n for n in SERVICES if hmac.compare_digest(key.encode(), env(f"SVC_KEY_{n}").encode())), None
    )
    if name is None:
        raise PlatformError("UNAUTHENTICATED", "invalid service key")
    if permission not in SERVICES[name]:
        raise PlatformError("FORBIDDEN", "this service may not do that")


Caller = Annotated[Claims, Depends(require_claims)]


class ServiceTokenRequest(BaseModel):
    org_id: str


@app.post("/v1/service-token")
async def service_token(body: ServiceTokenRequest, x_service_key: Annotated[str, Header()]) -> TokenResponse:
    """For the two services that keep agents as their definitions say while nobody is signed in. The token works for five
    minutes in one organization. It never counts as a person who confirmed who they are, so it cannot skip evals, and it
    has no reviewer role, so it cannot approve anything."""
    allow_service(x_service_key, "administer")
    async with db.tx(body.org_id) as conn:
        if not await conn.fetchval("SELECT 1 FROM organizations WHERE org_id=$1", body.org_id):
            raise PlatformError("FORBIDDEN", "no such organization")
    name = next(
        n for n in SERVICES if hmac.compare_digest(x_service_key.encode(), env(f"SVC_KEY_{n}").encode())
    )
    claims = Claims(
        sub=f"svc_{name.lower()}", org_id=body.org_id, subtenant_id=None, roles=["platform_admin"]
    )
    return TokenResponse(access_token=sign(claims, env("JWT_PRIVATE_KEY"), 300), expires_in=300)


class SandboxUser(BaseModel):
    user_id: str = Field(pattern=r"^usr_ev_[a-z0-9_]+$")
    subtenant_id: str = Field(pattern=r"^mer_ev_[a-z0-9_]+$")
    role: str = Field(pattern=r"^[a-z_]+$")


@app.post("/v1/sandbox-token")
async def sandbox_token(
    body: SandboxUser, claims: Caller, x_service_key: Annotated[str, Header()]
) -> TokenResponse:
    """A made-up person for one eval case. Everything done with this token is a dry run (TOOL-F11)."""
    allow_service(x_service_key, "sandbox")
    if "platform_admin" not in claims.roles or claims.actor or body.role in ("platform_admin", "auditor"):
        raise PlatformError(
            "FORBIDDEN", "only an administrator can start evals, and never as staff of the platform"
        )
    person = Claims(
        sub=body.user_id,
        org_id=claims.org_id,
        subtenant_id=body.subtenant_id,
        roles=[body.role],
        dry_run=True,
    )
    return TokenResponse(access_token=sign(person, env("JWT_PRIVATE_KEY")))


class NewIdentity(BaseModel):
    version_id: str


@app.post("/v1/agent-identities", status_code=201)
async def create_identity(body: NewIdentity, claims: Caller) -> dict[str, str]:
    """Registry-service calls this for each new version. Repeating it never restores a revoked identity."""
    if "platform_admin" not in claims.roles or claims.actor:
        raise PlatformError("FORBIDDEN", "platform_admin role required")
    async with db.tx(claims.org_id) as conn:
        status = await conn.fetchval(
            "INSERT INTO agent_identities (org_id, version_id) VALUES ($1,$2) ON CONFLICT (org_id, version_id)"
            " DO UPDATE SET updated_at=agent_identities.updated_at RETURNING status",
            claims.org_id,
            body.version_id,
        )
    return {"version_id": body.version_id, "status": status}


@app.post("/v1/agent-identities/{version_id}:revoke")
async def revoke_identity(version_id: str, claims: Caller) -> dict[str, str]:
    """Permanent. For a pause that can be undone, use the kill switch."""
    if "platform_admin" not in claims.roles or claims.actor:
        raise PlatformError("FORBIDDEN", "platform_admin role required")
    async with db.tx(claims.org_id) as conn:
        done = await conn.fetchval(
            "UPDATE agent_identities SET status='revoked', revoked_by=$2, updated_at=now() WHERE version_id=$1 RETURNING 1",
            version_id,
            claims.sub,
        )
    if not done:
        raise PlatformError("NOT_FOUND", "no such identity")
    return {"version_id": version_id, "status": "revoked"}


class DestroyKey(BaseModel):
    subtenant_id: str = Field(min_length=1)
    reason: str = Field(min_length=3, max_length=500)


@app.post("/v1/tenant-keys:destroy")
async def destroy_key(body: DestroyKey, claims: Caller) -> dict[str, str]:
    """For a customer who leaves. Their stored text becomes unreadable at once, and nothing can undo it (MEM-F09)."""
    if "platform_admin" not in claims.roles or claims.actor:
        raise PlatformError("FORBIDDEN", "platform_admin role required")
    if not claims.recently_verified():
        raise PlatformError("STEP_UP_REQUIRED", "confirm your identity again to delete a customer's data")
    async with db.tx(claims.org_id) as conn:
        key_id = await conn.fetchval(
            "UPDATE tenant_keys SET wrapped=NULL, destroyed_at=now(), destroyed_by=$2, updated_at=now()"
            " WHERE subtenant_id=$1 AND destroyed_at IS NULL RETURNING key_id",
            body.subtenant_id,
            claims.sub,
        )
        if key_id is None:
            raise PlatformError("NOT_FOUND", "this customer has no key to destroy")
        await note(conn, claims, "tenant_key.destroyed", body.model_dump() | {"key_id": key_id})
    return {"key_id": key_id, "status": "destroyed"}


class CloseOrganization(BaseModel):
    org_id: str  # typed again by the person, so that nobody closes the wrong one
    reason: str = Field(min_length=3, max_length=500)


@app.post("/v1/organization-keys:destroy")
async def destroy_all_keys(body: CloseOrganization, claims: Caller) -> dict[str, Any]:
    """For an organization that leaves: every key it has, at once, and it can never get a new one (XC-TEN-04)."""
    if "platform_admin" not in claims.roles or claims.actor or body.org_id != claims.org_id:
        raise PlatformError("FORBIDDEN", "only an administrator of this organization can do that")
    if not claims.recently_verified():
        raise PlatformError("STEP_UP_REQUIRED", "confirm your identity again to delete all data")
    async with db.tx(claims.org_id) as conn:
        done = await conn.fetch(
            "INSERT INTO tenant_keys (org_id, key_id, subtenant_id, wrapped, destroyed_at, destroyed_by) VALUES ($1,$2,'',NULL,now(),$3)"
            " ON CONFLICT (org_id, subtenant_id) DO UPDATE SET wrapped=NULL, destroyed_at=now(), destroyed_by=$3, updated_at=now()"
            " RETURNING key_id",
            claims.org_id,
            new_id("key"),
            claims.sub,
        )
        done += await conn.fetch(
            "UPDATE tenant_keys SET wrapped=NULL, destroyed_at=now(), destroyed_by=$1, updated_at=now()"
            " WHERE destroyed_at IS NULL RETURNING key_id",
            claims.sub,
        )
        await note(conn, claims, "organization_keys.destroyed", {"reason": body.reason, "keys": len(done)})
    return {"org_id": claims.org_id, "keys": len(done), "status": "destroyed"}


class ExchangeRequest(BaseModel):
    agent_version_id: str | None = None
    tool: str | None = None
    task_for: str | None = None  # the agent version that gets a task from the calling agent


@app.post("/v1/token:exchange")
async def exchange(
    body: ExchangeRequest, claims: Caller, x_service_key: Annotated[str, Header()]
) -> TokenResponse:
    """Narrow a token, never widen it: a person's token to an agent acting for them, or an agent's to one tool.

    The person, organization and customer are always copied from the incoming token (TRUST-F02).
    """
    if body.task_for is not None:
        return await hand_over(body.task_for, claims, x_service_key)
    if (body.agent_version_id is None) == (body.tool is None):
        raise PlatformError("INVALID_REQUEST", "name either an agent version or a tool")
    if body.tool is not None:
        allow_service(x_service_key, "exchange:tool")
        async with db.tx(claims.org_id) as conn:
            granted = await conn.fetchval(
                "SELECT 1 FROM tool_grants g JOIN agent_identities i USING (org_id, version_id)"
                " WHERE g.version_id=$1 AND g.tool_name=$2 AND g.revoked_at IS NULL AND i.status='active'",
                claims.actor,
                body.tool,
            )
        if not granted or (claims.limits is not None and body.tool not in claims.limits):
            raise PlatformError("FORBIDDEN", "this agent has no such tool")
        narrowed = claims.model_copy(update={"scopes": [tool_scope(body.tool)]})
        return TokenResponse(
            access_token=sign(narrowed, env("JWT_PRIVATE_KEY"), ttl_s=TOOL_TTL_S), expires_in=TOOL_TTL_S
        )
    allow_service(x_service_key, "exchange:agent")
    if claims.actor:
        raise PlatformError("FORBIDDEN", "an agent's token cannot be turned into another agent's")
    async with db.tx(claims.org_id) as conn:
        known = await conn.fetchval(
            "SELECT 1 FROM agent_versions v JOIN agent_identities i USING (org_id, version_id)"
            " WHERE v.version_id = $1 AND v.status = 'active' AND i.status = 'active'"
            " AND ($2 OR v.stage = 'live' OR v.canary_percent > 0)",  # a candidate only ever runs in the sandbox
            body.agent_version_id,
            claims.dry_run,
        )
    if not known:
        raise PlatformError("FORBIDDEN", "unregistered agent version")
    delegated = claims.model_copy(update={"actor": body.agent_version_id})
    return TokenResponse(access_token=sign(delegated, env("JWT_PRIVATE_KEY")))


async def hand_over(version_id: str, claims: Claims, key: str) -> TokenResponse:
    """One agent gives another a task. The second may use only tools that both have, so handing over never adds rights,
    and a task cannot be handed on again (ORCH-F10)."""
    allow_service(key, "exchange:task")
    if not claims.actor or claims.scopes or claims.limits is not None or claims.actor == version_id:
        raise PlatformError("FORBIDDEN", "only an agent that works for a person can hand over a task")
    async with db.tx(claims.org_id) as conn:
        usable = await conn.fetchval(
            "SELECT 1 FROM agent_versions v JOIN agent_identities i USING (org_id, version_id) WHERE v.version_id=$1"
            " AND v.status='active' AND i.status='active' AND ($2 OR v.stage='live' OR v.canary_percent > 0)",
            version_id,
            claims.dry_run,
        )
        shared = await conn.fetch(
            "SELECT tool_name FROM tool_grants WHERE version_id=ANY($1) AND revoked_at IS NULL"
            " GROUP BY tool_name HAVING count(*)=2 ORDER BY tool_name",
            [claims.actor, version_id],
        )
    if not usable:
        raise PlatformError("FORBIDDEN", "unregistered agent version")
    narrowed = claims.model_copy(update={"actor": version_id, "limits": [r["tool_name"] for r in shared]})
    return TokenResponse(access_token=sign(narrowed, env("JWT_PRIVATE_KEY")))


class TriggerRequest(BaseModel):
    org_id: str
    agent: str
    event: str | None = None  # empty for a schedule
    user_id: str | None = None  # empty: the person who is accountable for the agent
    subtenant_id: str | None = None


class TriggerToken(TokenResponse):
    version_id: str
    user_id: str


@app.post("/v1/trigger-token")
async def trigger_token(body: TriggerRequest, x_service_key: Annotated[str, Header()]) -> TriggerToken:
    """Nobody is signed in when an event starts an agent. The agent in service gets a token only if its own reviewed
    definition names this event or a schedule, and only for a person and customer that belong together."""
    allow_service(x_service_key, "trigger")
    async with db.tx(body.org_id) as conn:
        v = await conn.fetchrow(
            "SELECT v.version_id, v.definition FROM agents a JOIN agent_versions v USING (org_id, agent_id)"
            " JOIN agent_identities i USING (org_id, version_id) WHERE a.name=$1 AND a.status<>'retired'"
            " AND v.stage='live' AND v.status='active' AND i.status='active'",
            body.agent,
        )
        definition = json.loads(v["definition"]) if v else {}
        triggers = definition.get("triggers") or {}
        asked = (
            any(e["name"] == body.event for e in triggers.get("events", []))
            if body.event
            else bool(triggers.get("schedules"))
        )
        if v is None or not asked:
            raise PlatformError("FORBIDDEN", "no agent in service starts on this")
        u = await conn.fetchrow(
            "SELECT user_id, roles, subtenant_ids FROM users WHERE CASE WHEN $1::text IS NULL THEN email=$2 ELSE user_id=$1 END",
            body.user_id,
            definition["metadata"]["accountable_user"],
        )
    if u is None or (body.subtenant_id and body.subtenant_id not in u["subtenant_ids"]):
        raise PlatformError("FORBIDDEN", "this event names nobody the agent can act for")
    claims = Claims(
        sub=u["user_id"],
        org_id=body.org_id,
        subtenant_id=body.subtenant_id,
        roles=u["roles"],
        actor=v["version_id"],
    )
    return TriggerToken(
        access_token=sign(claims, env("JWT_PRIVATE_KEY")), version_id=v["version_id"], user_id=u["user_id"]
    )


class RenewRequest(BaseModel):
    org_id: str
    run_id: str
    purpose: Literal["continue", "remember"] = "continue"


@app.post("/v1/token:renew")
async def renew(body: RenewRequest, x_service_key: Annotated[str, Header()]) -> TokenResponse:
    """A fresh token for an unfinished run, or one finished within a day (to learn from it), for the same user, customer and agent only (ADR-0014)."""
    allow_service(x_service_key, f"renew:{body.purpose}")
    async with db.tx(body.org_id) as conn:
        row = await conn.fetchrow(
            "SELECT r.user_id, r.subtenant_id, r.version_id, r.tool_limits, u.roles, u.subtenant_ids FROM runs r"
            " JOIN users u USING (org_id, user_id) JOIN agent_versions v USING (org_id, version_id)"
            " JOIN agent_identities i USING (org_id, version_id)"
            " WHERE i.status='active' AND r.run_id = $1 AND CASE $2 WHEN 'continue' THEN r.status IN ('running','waiting')"
            " ELSE r.status IN ('done','failed','waiting') AND r.updated_at > now() - interval '1 day' END AND v.status = 'active'",
            body.run_id,
            body.purpose,
        )
    if row is None or (row["subtenant_id"] and row["subtenant_id"] not in row["subtenant_ids"]):
        raise PlatformError("FORBIDDEN", "this run cannot be continued")
    claims = Claims(
        sub=row["user_id"],
        org_id=body.org_id,
        subtenant_id=row["subtenant_id"],
        roles=row["roles"],
        actor=row["version_id"],
        limits=row["tool_limits"],
    )
    return TokenResponse(access_token=sign(claims, env("JWT_PRIVATE_KEY")))
