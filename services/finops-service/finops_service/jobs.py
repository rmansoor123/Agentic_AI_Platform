"""Nightly work: Parquet files for analysts (OBS-F08) and deleting what is past its date (TRUST-F24)."""

import asyncio
import io
import json
import logging
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pyarrow as pa
import pyarrow.fs as pafs
import pyarrow.parquet as pq
import yaml
from common.config import env
from common.ids import new_id
from common.tenancy import TenantDB

log = logging.getLogger("finops-service")
BUCKET = "exports"
OUTSIDE = ("traces", "exports")  # not in our database
KEEP: dict[str, int] = yaml.safe_load(Path("deploy/retention.yaml").read_text())
# No message text and no user: only what is needed to count, time and price.
EXPORTS = {
    "traces": "SELECT r.trace_id, r.run_id, a.name AS agent, v.semver AS version, r.status, r.outcome, r.error, r.dry_run, r.recoveries,"
    " r.created_at, r.answered_at, (SELECT count(*) FROM tool_call_records t WHERE t.trace_id=r.trace_id) AS tool_calls,"
    " (SELECT count(*) FROM guardrail_events g WHERE g.trace_id=r.trace_id AND g.action <> 'allow') AS guardrail_actions"
    " FROM runs r JOIN agent_versions v USING (org_id, version_id) JOIN agents a ON (a.org_id, a.agent_id) = (v.org_id, v.agent_id)"
    " WHERE r.created_at >= $1 AND r.created_at < $2 ORDER BY r.created_at",
    "costs": "SELECT record_id, agent_id, version_id, team, run_id, trace_id, model, tokens_in, tokens_out, cached_tokens,"
    " cost_usd::float AS cost_usd, latency_ms, dry_run, created_at FROM cost_records WHERE created_at >= $1 AND created_at < $2 ORDER BY created_at",
    "evals": "SELECT e.run_id, r.agent_name, r.version_id, r.dataset, e.case_id, e.passed, e.outcome, e.latency_s::float AS latency_s,"
    " e.cost_usd::float AS cost_usd, e.scores::text AS scores, e.created_at FROM eval_results e JOIN eval_runs r USING (org_id, run_id)"
    " WHERE e.created_at >= $1 AND e.created_at < $2 ORDER BY e.created_at",
}


def storage() -> pafs.S3FileSystem:
    return pafs.S3FileSystem(
        access_key=env("S3_ACCESS_KEY"), secret_key=env("S3_SECRET_KEY"), endpoint_override=env("S3_ENDPOINT"),
        scheme="http", region="us-east-1", allow_bucket_creation=True, connect_timeout=5, request_timeout=30,
    )  # fmt: skip


def parquet(rows: list[dict[str, Any]]) -> bytes:
    out = io.BytesIO()
    pq.write_table(pa.Table.from_pylist(rows), out, compression="zstd")
    return out.getvalue()


def put(path: str, data: bytes) -> None:
    s3 = storage()
    s3.create_dir(BUCKET, recursive=True)
    with s3.open_output_stream(f"{BUCKET}/{path}") as f:
        f.write(data)


async def export(db: TenantDB, day: date) -> dict[str, int]:
    """One file per organization, table and day. Running it again replaces the same files."""
    start = datetime(day.year, day.month, day.day, tzinfo=UTC)
    count = dict.fromkeys(EXPORTS, 0)
    for org in await db.all_orgs():
        for name, query in EXPORTS.items():
            async with db.tx(org) as conn:
                rows = [dict(r) for r in await conn.fetch(query, start, start + timedelta(days=1))]
            if rows:
                data = await asyncio.to_thread(parquet, rows)
                await asyncio.to_thread(put, f"{org}/{name}/date={day}/part-0.parquet", data)
                count[name] += len(rows)
    return count


def old_files(before: datetime) -> int:
    s3 = storage()
    found = s3.get_file_info(pafs.FileSelector(BUCKET, recursive=True, allow_not_found=True))
    old = [f.path for f in found if f.type == pafs.FileType.File and f.mtime < before]
    for path in old:
        s3.delete_file(path)
    return len(old)


async def old_traces(before: datetime) -> int:
    """Langfuse deletes in the background, a page at a time."""
    gone = 0
    auth = (env("LANGFUSE_PUBLIC_KEY"), env("LANGFUSE_SECRET_KEY"))
    async with httpx.AsyncClient(base_url=env("LANGFUSE_URL") + "/api/public", auth=auth, timeout=60) as http:
        for page in range(1, 101):
            wanted: dict[str, Any] = {
                "toTimestamp": before.isoformat(),
                "limit": 100,
                "page": page,
                "fields": "core",
            }
            r = (await http.get("/traces", params=wanted)).raise_for_status()
            ids = [t["id"] for t in r.json()["data"]]
            if ids:
                (await http.request("DELETE", "/traces", json={"traceIds": ids})).raise_for_status()
            gone += len(ids)
            if len(ids) < 100:
                break
    return gone


async def retention(db: TenantDB) -> dict[str, int]:
    """One kind failing does not keep the others. The failure is raised at the end, so the scheduler tries again."""
    now, count, failed = datetime.now(UTC), dict.fromkeys(KEEP, 0), []
    for kind, days in KEEP.items():
        try:
            if kind == "traces":
                count[kind] = await old_traces(now - timedelta(days=days))
            elif kind == "exports":
                count[kind] = await asyncio.to_thread(old_files, now - timedelta(days=days))
            else:
                for org in await db.all_orgs():
                    async with db.tx(org) as conn:
                        n = int(await conn.fetchval("SELECT purge_kind($1, $2, $3)", org, kind, days))
                        if n:
                            await conn.execute(
                                "INSERT INTO audit_events (org_id, event_id, kind, actor, detail) VALUES ($1,$2,'retention.purged','system',$3)",
                                org,
                                new_id("aud"),
                                json.dumps({"kind": kind, "older_than_days": days, "rows": n}),
                            )
                    count[kind] += n
        except Exception:
            log.exception("could not delete old %s", kind)
            failed.append(kind)
    if failed:
        raise RuntimeError(f"retention failed for {', '.join(failed)}")
    return count
