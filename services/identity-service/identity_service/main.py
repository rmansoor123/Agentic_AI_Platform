"""Identity service. M0 is an auth stub: seeded users, real signed tokens. OIDC arrives in M3."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from common.auth import DEFAULT_TTL_S, Claims, require_claims, sign
from common.config import env
from common.errors import PlatformError
from common.service import create_app
from common.tenancy import TenantDB
from fastapi import Depends, FastAPI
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
