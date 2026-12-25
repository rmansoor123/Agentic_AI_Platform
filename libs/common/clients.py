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
