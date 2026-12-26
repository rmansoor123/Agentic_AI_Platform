"""Service-to-service calls: forward the caller's token, turn failures into platform errors."""

import asyncio
from typing import Any

import httpx

from common.auth import Claims
from common.config import env
from common.errors import STATUS, PlatformError

# uvicorn closes a connection after 5 idle seconds. Ours must give up earlier, or a request now and then goes out on a
# connection that is just being closed and fails.
KEEPALIVE = httpx.Limits(keepalive_expiry=3)


class Services:
    def __init__(self, timeout_s: float = 10) -> None:
        self._http = httpx.AsyncClient(timeout=timeout_s, limits=KEEPALIVE)

    async def close(self) -> None:
        await self._http.aclose()

    async def call(
        self,
        method: str,
        service: str,
        path: str,
        token: str,
        body: Any = None,
        headers: dict[str, str] | None = None,
        **params: str,
    ) -> Any:
        """service is the env prefix, e.g. REGISTRY for REGISTRY_URL."""
        return (await self.fetch(method, service, path, token, body, headers, params)).json()

    async def fetch(
        self,
        method: str,
        service: str,
        path: str,
        token: str,
        body: Any = None,
        headers: dict[str, str] | None = None,
        params: dict[str, str] | None = None,
        timeout_s: float | None = None,
    ) -> httpx.Response:
        """The whole answer, for files. Everything else uses call."""
        try:
            r = await self._http.request(
                method,
                env(f"{service}_URL") + path,
                json=body,
                params=params or None,
                headers={"Authorization": f"Bearer {token}"} | (headers or {}),
                timeout=timeout_s or self._http.timeout,
            )
        except httpx.HTTPError as exc:
            raise PlatformError("UNAVAILABLE", f"{service.lower()} unavailable") from exc
        if r.status_code >= 400:
            try:
                problem = r.json()
                code, detail = problem["code"], problem["detail"]
            except (ValueError, KeyError, TypeError):
                code, detail = "UPSTREAM_ERROR", f"{service.lower()} returned {r.status_code}"
            raise PlatformError(code if code in STATUS else "UPSTREAM_ERROR", detail)
        return r

    async def permitted(
        self, token: str, claims: Claims, kind: str, items: list[str], allowed: list[str]
    ) -> list[str]:
        """The items policy-service lets this agent read or use (TRUST-F08). No answer is an error."""
        subject = {
            "org_id": claims.org_id, "subtenant_id": claims.subtenant_id, "agent_version_id": claims.actor,
            "on_behalf_of": {"user_id": claims.sub, "roles": claims.roles},
        }  # fmt: skip

        async def ok(some: list[str]) -> bool:
            body = {
                "subject": subject,
                "action": {"type": kind, "items": some},
                "context": {"permitted": allowed},
            }
            return bool((await self.call("POST", "POLICY", "/v1/decide", token, body))["outcome"] == "allow")

        if not items or await ok(items):
            return items
        # Something in the list is refused. Decide one by one, so the rest is still answered.
        each = await asyncio.gather(*(ok([i]) for i in items)) if len(items) > 1 else [False]
        return [i for i, good in zip(items, each, strict=True) if good]

    async def exchange(self, token: str, **body: Any) -> str:
        """Trade a token for a narrower one: agent_version_id=... or tool=... (TOOL-F03)."""
        try:
            r = await self._http.post(
                env("IDENTITY_URL") + "/v1/token:exchange",
                json=body,
                headers={"Authorization": f"Bearer {token}", "X-Service-Key": env("SERVICE_KEY")},
            )
        except httpx.HTTPError as exc:
            raise PlatformError("UNAVAILABLE", "identity unavailable") from exc
        if r.status_code != 200:
            raise PlatformError(
                "UNAVAILABLE" if r.status_code >= 500 else "FORBIDDEN", "token exchange refused"
            )
        return str(r.json()["access_token"])

    async def trigger_token(self, **body: Any) -> dict[str, str]:
        """For a run that an event or a schedule starts, when nobody is signed in."""
        out: dict[str, str] = await self.call(
            "POST", "IDENTITY", "/v1/trigger-token", "none", body, {"X-Service-Key": env("SERVICE_KEY")}
        )
        return out

    async def renew_run_token(self, org_id: str, run_id: str, purpose: str = "continue") -> str:
        """For runs that outlive their token: crash recovery and long waits (ADR-0014)."""
        try:
            r = await self._http.post(
                env("IDENTITY_URL") + "/v1/token:renew",
                json={"org_id": org_id, "run_id": run_id, "purpose": purpose},
                headers={"X-Service-Key": env("SERVICE_KEY")},
            )
        except httpx.HTTPError as exc:
            raise PlatformError("UNAVAILABLE", "identity unavailable") from exc
        if r.status_code != 200:
            raise PlatformError("FORBIDDEN", "this run cannot be continued")
        return str(r.json()["access_token"])
