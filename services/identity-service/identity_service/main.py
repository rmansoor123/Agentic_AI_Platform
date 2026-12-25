"""Identity service. M0 is an auth stub: seeded users, real signed tokens. OIDC arrives in M3."""

import hmac
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Literal

from common.auth import DEFAULT_TTL_S, Claims, require_claims, sign
from common.config import env
from common.errors import PlatformError
from common.service import create_app
from common.tenancy import TenantDB
from fastapi import Depends, FastAPI, Header
from pydantic import BaseModel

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


@app.get("/v1/me")
async def me(claims: Annotated[Claims, Depends(require_claims)]) -> Claims:
    return claims


class ExchangeRequest(BaseModel):
    agent_version_id: str


@app.post("/v1/token:exchange")
async def exchange(
    body: ExchangeRequest, claims: Annotated[Claims, Depends(require_claims)]
) -> TokenResponse:
    """Trade a user token for one that names the agent acting for that user, same tenant and subtenant.

    M3 adds the agent's own credential to this exchange (TRUST-F01, TOOL-F03).
    """
    if claims.actor:
        raise PlatformError("FORBIDDEN", "a delegated token cannot be exchanged again")
    async with db.tx(claims.org_id) as conn:
        known = await conn.fetchval(
            "SELECT 1 FROM agent_versions WHERE version_id = $1 AND status = 'active'", body.agent_version_id
        )
    if not known:
        raise PlatformError("FORBIDDEN", "unregistered agent version")
    delegated = claims.model_copy(update={"actor": body.agent_version_id})
    return TokenResponse(access_token=sign(delegated, env("JWT_PRIVATE_KEY")))


class RenewRequest(BaseModel):
    org_id: str
    run_id: str
    purpose: Literal["continue", "remember"] = "continue"


@app.post("/v1/token:renew")
async def renew(body: RenewRequest, x_service_key: Annotated[str, Header()]) -> TokenResponse:
    """A fresh token for an unfinished run, or one finished within a day (to learn from it), for the same user, merchant and agent only (ADR-0014)."""
    if not hmac.compare_digest(x_service_key.encode(), env("SERVICE_KEY").encode()):
        raise PlatformError("UNAUTHENTICATED", "invalid service key")
    async with db.tx(body.org_id) as conn:
        row = await conn.fetchrow(
            "SELECT r.user_id, r.subtenant_id, r.version_id, u.roles, u.subtenant_ids FROM runs r"
            " JOIN users u USING (org_id, user_id) JOIN agent_versions v USING (org_id, version_id)"
            " WHERE r.run_id = $1 AND CASE $2 WHEN 'continue' THEN r.status IN ('running','waiting')"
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
    )
    return TokenResponse(access_token=sign(claims, env("JWT_PRIVATE_KEY")))
