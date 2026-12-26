"""Metrics, spending by team, and incidents (OBS-F04, F05, F06; OPS-F04). Reads what other services recorded."""

import csv
import hmac
import io
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any, Literal

from common.audit import note
from common.auth import Claims, require_claims
from common.config import env
from common.errors import PlatformError
from common.ids import new_id
from common.service import create_app
from common.tenancy import TenantDB
from fastapi import Depends, FastAPI, Header, Query, Response
from pydantic import BaseModel

from finops_service import jobs
from finops_service.metrics import collect, render
from finops_service.portfolio import portfolio

db: TenantDB


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    global db
    db = await TenantDB.connect(env("DATABASE_URL"))
    yield
    await db.close()


async def ready() -> None:
    await db.ping()


app = create_app("finops-service", ready=ready, lifespan=lifespan)


def admin(claims: Annotated[Claims, Depends(require_claims)]) -> Claims:
    if claims.actor or "platform_admin" not in claims.roles:
        raise PlatformError("FORBIDDEN", "platform_admin is required")
    return claims


Admin = Annotated[Claims, Depends(admin)]
Month = Annotated[str | None, Query(pattern=r"^20\d\d-(0[1-9]|1[0-2])$")]


@app.get("/metrics", include_in_schema=False)
async def metrics() -> Response:
    """For Prometheus. Totals only: no customer, no message, no trace."""
    samples: list[tuple[str, dict[str, Any], float]] = []
    for org in await db.all_orgs():
        async with db.tx(org) as conn:
            samples += await collect(conn, org)
    return Response(render(samples), media_type="text/plain; version=0.0.4")


def scheduler(x_service_key: Annotated[str, Header()]) -> None:
    if not hmac.compare_digest(x_service_key.encode(), env("WORKER_KEY").encode()):
        raise PlatformError("FORBIDDEN", "only the scheduler starts this job")


@app.post("/v1/jobs/export", dependencies=[Depends(scheduler)])
async def export(day: date | None = None) -> dict[str, int]:
    """Yesterday, unless a day is named."""
    return await jobs.export(db, day or (datetime.now(UTC) - timedelta(days=1)).date())


@app.post("/v1/jobs/retention", dependencies=[Depends(scheduler)])
async def retention() -> dict[str, int]:
    return await jobs.retention(db)


class Alert(BaseModel):
    status: Literal["firing", "resolved"]
    labels: dict[str, str]
    annotations: dict[str, str] = {}
    startsAt: datetime  # noqa: N815 - Alertmanager's names
    endsAt: datetime  # noqa: N815
    fingerprint: str


class AlertBatch(BaseModel):
    alerts: list[Alert]


@app.post("/v1/alerts", status_code=202)
async def alerts(body: AlertBatch, authorization: Annotated[str, Header()]) -> dict[str, int]:
    """Alertmanager reports here. It repeats itself, so the same alert updates the same incident."""
    if not hmac.compare_digest(authorization.encode(), f"Bearer {env('ALERT_KEY')}".encode()):
        raise PlatformError("UNAUTHENTICATED", "invalid key")
    orgs, kept = set(await db.all_orgs()), 0
    for a in body.alerts:
        org = a.labels.get("org")
        if org not in orgs:
            continue
        async with db.tx(org) as conn:
            await conn.execute(
                "INSERT INTO incidents (org_id, incident_id, fingerprint, alert, severity, agent, summary, started_at, ended_at)"
                " VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9) ON CONFLICT (org_id, fingerprint, started_at)"
                " DO UPDATE SET ended_at=$9, summary=$7, updated_at=now()",
                org,
                new_id("inc"),
                a.fingerprint,
                a.labels["alertname"],
                a.labels.get("severity", "warning"),
                a.labels.get("agent"),
                a.annotations.get("summary", a.labels["alertname"]),
                a.startsAt,
                a.endsAt if a.status == "resolved" else None,
            )
        kept += 1
    return {"recorded": kept}


@app.get("/v1/incidents")
async def incidents(claims: Admin) -> list[dict[str, Any]]:
    async with db.tx(claims.org_id) as conn:
        rows = await conn.fetch(
            "SELECT incident_id, alert, severity, agent, summary, started_at, ended_at, action_taken FROM incidents"
            " ORDER BY ended_at IS NOT NULL, started_at DESC LIMIT 200"
        )
    return [dict(r) for r in rows]


def table(rows: list[dict[str, Any]], form: str, name: str) -> Response:
    """The same rows as a spreadsheet or a Markdown table."""
    columns = list(rows[0]) if rows else []
    if form == "csv":
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(columns)
        # A name that starts like a formula must stay text when a spreadsheet opens the file.
        writer.writerows(
            [f"'{v}" if isinstance(v, str) and v[:1] in "=+-@" else v for v in r.values()] for r in rows
        )
        kind, text = "text/csv", out.getvalue()
    else:
        cells = [columns, ["---"] * len(columns), *([str(v) for v in r.values()] for r in rows)]
        text = "\n".join("| " + " | ".join(c.replace("|", r"\|") for c in line) + " |" for line in cells)
        kind = "text/markdown"
    ending = {"csv": "csv", "md": "md"}[form]
    return Response(
        text, media_type=kind, headers={"Content-Disposition": f"attachment; filename={name}.{ending}"}
    )


@app.get("/v1/showback", response_model=None)
async def showback(
    claims: Admin,
    month: Month = None,
    form: Annotated[Literal["json", "csv", "md"], Query(alias="format")] = "json",
) -> Response | list[dict[str, Any]]:
    """What each team's agents cost in a month, live conversations and evals apart (OPS-F04)."""
    chosen = month or f"{datetime.now(UTC):%Y-%m}"
    async with db.tx(claims.org_id) as conn:
        rows = await conn.fetch(
            "SELECT c.team, coalesce(a.cost_center, 'platform') AS cost_center, coalesce(a.name, 'platform') AS agent,"
            " count(*) AS model_calls, sum(c.tokens_in + c.tokens_out) AS tokens,"
            " round(coalesce(sum(c.cost_usd) FILTER (WHERE NOT c.dry_run), 0), 4)::float AS live_usd,"
            " round(coalesce(sum(c.cost_usd) FILTER (WHERE c.dry_run), 0), 4)::float AS evals_usd,"
            " round(sum(c.cost_usd), 4)::float AS total_usd"
            " FROM cost_records c LEFT JOIN agents a USING (org_id, agent_id)"
            " WHERE c.created_at >= to_date($1, 'YYYY-MM') AND c.created_at < to_date($1, 'YYYY-MM') + interval '1 month'"
            " GROUP BY 1,2,3 ORDER BY total_usd DESC, 1, 3",
            chosen,
        )
        if form != "json":
            await note(conn, claims, "report.exported", {"report": "showback", "month": chosen})
    found = [{"month": chosen} | dict(r) for r in rows]
    return found if form == "json" else table(found, form, f"showback-{chosen}")


@app.get("/v1/portfolio", response_model=None)
async def the_portfolio(
    claims: Admin,
    month: Month = None,
    form: Annotated[Literal["json", "csv", "md"], Query(alias="format")] = "json",
) -> Response | list[dict[str, Any]]:
    """Every agent in service: what it returns, what it costs, and what to do about it (REG-F04, OPS-F03)."""
    chosen = month or f"{datetime.now(UTC):%Y-%m}"
    async with db.tx(claims.org_id) as conn:
        rows = await portfolio(conn, date.fromisoformat(f"{chosen}-01"))
        if form != "json":
            await note(conn, claims, "report.exported", {"report": "portfolio", "month": chosen})
    if form == "json":
        return rows
    flat = [
        {"month": chosen} | {k: v for k, v in r.items() if k not in ("slos", "kpis", "budgets")} for r in rows
    ]
    return table(flat, form, f"portfolio-{chosen}")
