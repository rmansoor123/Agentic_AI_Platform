"""Idempotency for T2-T4 calls (TOOL-F07). If Redis is down the call is refused, never run twice."""

import json
from dataclasses import dataclass
from typing import Any

from common.errors import PlatformError
from redis.asyncio import Redis
from redis.exceptions import RedisError

TTL_S = 24 * 3600


@dataclass
class Prior:
    status: str  # new, in_progress, conflict, done
    result: dict[str, Any] | None = None


class Idempotency:
    def __init__(self, redis: "Redis") -> None:
        self._r = redis

    async def begin(self, key: str, request_hash: str) -> Prior:
        record = json.dumps({"hash": request_hash, "status": "in_progress"})
        try:
            if await self._r.set(key, record, nx=True, ex=TTL_S):
                return Prior("new")
            raw = await self._r.get(key)
        except RedisError as exc:
            raise PlatformError("UNAVAILABLE", "idempotency store unavailable; call refused") from exc
        old: dict[str, Any] = json.loads(raw) if raw else {"hash": request_hash, "status": "in_progress"}
        if old["hash"] != request_hash:
            return Prior("conflict")
        return Prior(old["status"], old.get("result"))

    async def finish(self, key: str, request_hash: str, result: dict[str, Any]) -> None:
        # If this write fails the key stays in_progress: a retry is refused rather than repeated.
        await self._r.set(
            key, json.dumps({"hash": request_hash, "status": "done", "result": result}), ex=TTL_S
        )
