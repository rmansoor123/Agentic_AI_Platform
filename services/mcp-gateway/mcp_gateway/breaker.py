"""Circuit breaker per org and tool (TOOL-F08), shared by every gateway replica through Redis."""

from redis.asyncio import Redis
from redis.exceptions import RedisError

FAILURES, WINDOW_S, OPEN_S = 5, 60, 30


class Breaker:
    def __init__(self, redis: "Redis") -> None:
        self._r = redis

    async def is_open(self, tool: str) -> bool:
        try:
            return bool(await self._r.exists(f"breaker:open:{tool}"))
        except RedisError:
            return False  # reads still work without Redis; writes are refused by idempotency

    async def record(self, tool: str, ok: bool) -> None:
        key = f"breaker:fails:{tool}"
        try:
            if ok:
                await self._r.delete(key)
                return
            if await self._r.incr(key) >= FAILURES:
                await self._r.set(f"breaker:open:{tool}", 1, ex=OPEN_S)
                await self._r.delete(key)
            else:
                await self._r.expire(key, WINDOW_S)
        except RedisError:
            return
