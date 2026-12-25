"""Apply migrations/*.sql in order, once each, as the owner role."""

import asyncio
import os
from pathlib import Path

import asyncpg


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
    await conn.close()


asyncio.run(main())
