"""One incident per problem, whatever restarts in between (OBS-F06)."""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from common.config import env
from common.ids import new_id
from common.tenancy import TenantDB

log = logging.getLogger(__name__)
SETTLE = timedelta(
    minutes=5
)  # after a restart, how long until every alert that is still true has been reported again


async def record(conn: Any, org: str, alert: Any) -> None:
    """A restart gives an alert that is still true a new start time, so the open incident is found by fingerprint."""
    ended = alert.endsAt if alert.status == "resolved" else None
    summary = alert.annotations.get("summary", alert.labels["alertname"])
    known = await conn.fetchval(
        "UPDATE incidents SET ended_at=$2, summary=$3, updated_at=now() WHERE fingerprint=$1 AND ended_at IS NULL RETURNING 1",
        alert.fingerprint, ended, summary,
    )  # fmt: skip
    if known:
        return
    await conn.execute(
        "INSERT INTO incidents (org_id, incident_id, fingerprint, alert, severity, agent, summary, started_at, ended_at)"
        " VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9) ON CONFLICT (org_id, fingerprint, started_at)"
        " DO UPDATE SET ended_at=$9, summary=$7, updated_at=now()",
        org, new_id("inc"), alert.fingerprint, alert.labels["alertname"], alert.labels.get("severity", "warning"),
        alert.labels.get("agent"), summary, alert.startsAt, ended,
    )  # fmt: skip


async def close_forgotten(conn: Any, active: list[str]) -> int:
    """Ends incidents whose alert cleared while nobody could report it, and older copies of one that is still open."""
    done = await conn.execute(
        "UPDATE incidents i SET ended_at=i.updated_at, updated_at=now() WHERE i.ended_at IS NULL AND i.updated_at < now() - $2::interval"
        " AND (NOT i.fingerprint = ANY($1::text[]) OR EXISTS (SELECT 1 FROM incidents n WHERE n.org_id=i.org_id"
        "   AND n.fingerprint=i.fingerprint AND n.ended_at IS NULL AND n.started_at > i.started_at))",
        active,
        SETTLE,
    )
    return int(done.split()[-1])


def settled(started: str, now: datetime) -> bool:
    """Right after its own start Alertmanager knows no alerts, which does not mean that there are none."""
    return now - datetime.fromisoformat(started) > SETTLE


async def tidy(db: TenantDB) -> None:
    async with httpx.AsyncClient(base_url=env("ALERTMANAGER_URL"), timeout=5) as c:
        while True:
            try:
                status = (await c.get("/api/v2/status")).raise_for_status().json()
                if settled(status["uptime"], datetime.now(UTC)):
                    alerts = (await c.get("/api/v2/alerts")).raise_for_status().json()
                    for org in await db.all_orgs():
                        async with db.tx(org) as conn:
                            await close_forgotten(conn, [a["fingerprint"] for a in alerts])
            except Exception as exc:  # without an answer nothing is closed; the next round tries again
                log.warning("incidents not checked: %s", type(exc).__name__)
            await asyncio.sleep(60)
