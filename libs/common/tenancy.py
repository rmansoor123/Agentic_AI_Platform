"""Tenant-scoped data access (XC-TEN-01).

Services never get a raw pool. A connection is only available for a named org, and Postgres
row-level security enforces it again: with no org set, the policy itself errors.
"""

import json
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import asyncpg

from common.errors import PlatformError

ForeignKeyViolation = asyncpg.ForeignKeyViolationError
UniqueViolation = asyncpg.UniqueViolationError
_ORG = re.compile(r"^org_[A-Za-z0-9_]+$")


def check_org(org_id: str | None) -> str:
    if not org_id or not _ORG.match(org_id):
        raise PlatformError("TENANT_REQUIRED", "a valid org_id is required")
    return org_id


class TenantDB:
    def __init__(self, pool: "asyncpg.Pool[Any]") -> None:
        self._pool = pool

    @classmethod
    async def connect(cls, dsn: str) -> "TenantDB":
        return cls(await asyncpg.create_pool(dsn, min_size=1, max_size=5))

    async def close(self) -> None:
        await self._pool.close()

    async def ping(self) -> None:
        await self._pool.fetchval("SELECT 1")

    @asynccontextmanager
    async def tx(self, org_id: str | None) -> AsyncIterator[Any]:
        org = check_org(org_id)
        async with self._pool.acquire() as conn, conn.transaction():
            await conn.execute("SELECT set_config('app.org_id', $1, true)", org)
            yield conn

    async def stale_runs(self) -> list[tuple[str, str]]:
        """(org_id, run_id) of runs whose worker stopped reporting. Spans tenants."""
        return [(r["org_id"], r["run_id"]) for r in await self._pool.fetch("SELECT * FROM stale_runs()")]

    async def all_orgs(self) -> list[str]:
        """Every organization's ID, for jobs that then work inside one at a time."""
        return [r["org_id"] for r in await self._pool.fetch("SELECT org_id FROM all_orgs()")]

    async def unsent_orgs(self) -> list[str]:
        """Organizations with events that the bus does not have yet."""
        return [r["org_id"] for r in await self._pool.fetch("SELECT org_id FROM public.unsent_orgs()")]

    async def scheduled_agents(self) -> list[dict[str, str]]:
        """Agents that start on a schedule: organization, name and cron line. Spans tenants."""
        return [dict(r) for r in await self._pool.fetch("SELECT * FROM scheduled_agents()")]

    async def purge_expired(self) -> int:
        """Deletes memories past their date or whose customer's key is gone. Spans tenants; returns only a count."""
        return int(await self._pool.fetchval("SELECT purge_expired()"))


async def settings_of(conn: Any, org_id: str) -> dict[str, Any]:
    """What an organization chose for itself: default_agent, monthly_budget_usd, denied_tools, confirm_tools."""
    out: dict[str, Any] = json.loads(
        await conn.fetchval("SELECT settings FROM organizations WHERE org_id=$1", org_id) or "{}"
    )
    return out


async def default_agent(db: TenantDB, org_id: str) -> str:
    async with db.tx(org_id) as conn:
        name = (await settings_of(conn, org_id)).get("default_agent")
    if not name:
        raise PlatformError("INVALID_REQUEST", "name an agent: this organization has no default agent")
    return str(name)


async def owned_session(conn: Any, session_id: str, user_id: str, subtenant_id: str | None) -> dict[str, Any]:
    """A session belongs to one person at one customer. Row-level security separates organizations, not customers."""
    row = await conn.fetchrow(
        "SELECT * FROM sessions WHERE session_id=$1 AND user_id=$2 AND subtenant_id IS NOT DISTINCT FROM $3",
        session_id,
        user_id,
        subtenant_id,
    )
    if row is None:
        raise PlatformError("NOT_FOUND", "no such session")
    return dict(row)
