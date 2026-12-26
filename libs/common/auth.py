"""Signed JWTs. Only identity-service holds the private key; everyone else verifies."""

import base64
import time
from collections.abc import Awaitable, Callable
from typing import Annotated

import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from fastapi import Header
from pydantic import BaseModel, ValidationError

from common.config import env
from common.errors import PlatformError
from common.ids import new_id

ISSUER, AUDIENCE, ALGORITHM = "agent-platform", "agent-platform", "EdDSA"
DEFAULT_TTL_S = 900
TOOL_TTL_S = 60


class Claims(BaseModel):
    """Caller, agent (if any), on-behalf-of subject, tenant and scopes."""

    sub: str
    org_id: str
    subtenant_id: str | None = None
    roles: list[str] = []
    scopes: list[str] = []
    actor: str | None = None  # agent identity acting for sub
    step_up_at: int = 0  # when the person last proved again who they are
    dry_run: bool = False  # an eval: tools act on the sandbox, never on live systems (TOOL-F11)
    limits: list[str] | None = None  # tools left after one agent handed a task to another (ORCH-F10)
    jti: str = ""
    exp: int = 0

    def recently_verified(self) -> bool:
        """The person proved again who they are in the last five minutes (TRUST-F13)."""
        return time.time() - self.step_up_at <= 300


def sign(claims: Claims, private_key_b64: str, ttl_s: int = DEFAULT_TTL_S) -> str:
    now = int(time.time())
    body = claims.model_dump(exclude_none=True) | {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "iat": now,
        "exp": now + ttl_s,
        "jti": new_id("req"),
    }
    key = Ed25519PrivateKey.from_private_bytes(base64.b64decode(private_key_b64))
    return jwt.encode(body, key, algorithm=ALGORITHM)


def verify(token: str, public_key_b64: str) -> Claims:
    key = Ed25519PublicKey.from_public_bytes(base64.b64decode(public_key_b64))
    try:
        body = jwt.decode(
            token,
            key,
            algorithms=[ALGORITHM],
            audience=AUDIENCE,
            issuer=ISSUER,
            options={"require": ["exp", "sub", "org_id", "jti"]},
        )
        claims = Claims.model_validate(body)
    except (jwt.PyJWTError, ValidationError) as exc:
        raise PlatformError("UNAUTHENTICATED", "invalid or expired token") from exc
    if not claims.org_id:
        raise PlatformError("TENANT_REQUIRED", "token carries no org_id")
    return claims


def tool_scope(tool: str) -> str:
    return f"tool:{tool}"


def bearer(authorization: str | None) -> Claims:
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise PlatformError("UNAUTHENTICATED", "bearer token required")
    return verify(token, env("JWT_PUBLIC_KEY"))


async def require_claims(authorization: Annotated[str | None, Header()] = None) -> Claims:
    """FastAPI dependency: every endpoint except health checks uses it, or claims_for below."""
    claims = bearer(authorization)
    if claims.scopes:
        raise PlatformError("FORBIDDEN", "this token is for one tool only")
    return claims


def claims_for(*tools: str, agents: bool = False) -> Callable[..., Awaitable[Claims]]:
    """Accepts a token issued for one of these tools. agents=True also accepts ordinary tokens (TOOL-F03)."""

    async def check(authorization: Annotated[str | None, Header()] = None) -> Claims:
        claims = bearer(authorization)
        if claims.scopes:
            allowed = set(claims.scopes) <= {tool_scope(t) for t in tools}
        else:
            allowed = agents
        if not allowed:
            raise PlatformError("FORBIDDEN", "this token does not cover this tool")
        return claims

    return check
