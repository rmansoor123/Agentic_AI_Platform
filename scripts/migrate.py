"""Apply migrations/*.sql in order, once each, as the owner role."""

import asyncio
import os
from pathlib import Path

import asyncpg
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver


async def main() -> None:
    conn = await asyncpg.connect(os.environ["OWNER_DATABASE_URL"])
    await conn.execute("SELECT pg_advisory_lock(42)")
    # Bookkeeping lives outside public: it is not tenant data and the app role cannot see it.
    await conn.execute("CREATE SCHEMA IF NOT EXISTS ops")
    await conn.execute("CREATE TABLE IF NOT EXISTS ops.migrations (name text PRIMARY KEY)")
    done = {r["name"] for r in await conn.fetch("SELECT name FROM ops.migrations")}
    files = sorted(Path("migrations").glob("*.sql")) + sorted(Path("packs").glob("*/migrations/*.sql"))
    for path in files:
        if str(path) not in done:
            async with conn.transaction():
                await conn.execute(path.read_text())
                await conn.execute("INSERT INTO ops.migrations VALUES ($1)", str(path))
            print("applied", str(path))
    # Temporal creates its own two databases, but only if the role is not also called temporal. A role cannot be created with a bound parameter, so quote it in SQL.
    if not await conn.fetchval("SELECT 1 FROM pg_roles WHERE rolname='temporal_svc'"):
        password = os.environ["TEMPORAL_DB_PASSWORD"]
        await conn.execute(
            await conn.fetchval(
                "SELECT format('CREATE ROLE temporal_svc LOGIN CREATEDB PASSWORD %L', $1::text)", password
            )
        )
    await conn.execute("CREATE SCHEMA IF NOT EXISTS checkpoints")
    # LangGraph owns these tables. They hold encrypted blobs keyed by "org:run"; only agent-runtime has the key.
    async with AsyncPostgresSaver.from_conn_string(
        os.environ["OWNER_DATABASE_URL"] + "?options=-csearch_path%3Dcheckpoints"
    ) as saver:
        await saver.setup()
    await conn.execute(
        "GRANT USAGE ON SCHEMA checkpoints TO platform_app;"
        "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA checkpoints TO platform_app"
    )
    await conn.close()


asyncio.run(main())
