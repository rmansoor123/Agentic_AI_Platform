"""Service-to-service calls: forward the caller's token, turn failures into platform errors."""

from typing import Any

import httpx

from common.config import env
from common.errors import STATUS, PlatformError


class Services:
    def __init__(self, timeout_s: float = 10) -> None:
        self._http = httpx.AsyncClient(timeout=timeout_s)

    async def close(self) -> None:
        await self._http.aclose()

    async def call(
        self, method: str, service: str, path: str, token: str, body: Any = None, **params: str
    ) -> Any:
        """service is the env prefix, e.g. REGISTRY for REGISTRY_URL."""
        try:
            r = await self._http.request(
                method,
                env(f"{service}_URL") + path,
                json=body,
                params=params or None,
                headers={"Authorization": f"Bearer {token}"},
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
        return r.json()

    async def exchange(self, token: str, **body: str) -> str:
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
