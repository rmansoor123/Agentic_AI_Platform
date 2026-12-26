"""Apply migrations/*.sql in order, once each, as the owner role. Then set each service's login and rights."""

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import asyncpg
import yaml
from common.embedding import MODEL, as_vector, embedder
from common.errors import PlatformError
from common.vault import PREFIX, seal, unseal
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from telemetry.redaction import redact

RIGHTS = {"S": "SELECT", "I": "INSERT", "U": "UPDATE", "D": "DELETE"}
MERCHANT = {  # sealed columns, and how to find whose key applies (TRUST-F23)
    "messages.content": "(SELECT subtenant_id FROM sessions s WHERE (s.org_id, s.session_id) = (t.org_id, t.session_id))",
    "session_summaries.summary": "(SELECT subtenant_id FROM sessions s WHERE (s.org_id, s.session_id) = (t.org_id, t.session_id))",
    "memory_history.old_content": "(SELECT subtenant_id FROM memories m WHERE (m.org_id, m.memory_id) = (t.org_id, t.memory_id))",
    "feedback_events.value": "(SELECT subtenant_id FROM runs r WHERE (r.org_id, r.trace_id) = (t.org_id, t.trace_id) LIMIT 1)",
    "memories.content": "subtenant_id",
    "notifications.body": "subtenant_id",
    "runs.answer": "subtenant_id",
    "runs.envelope": "subtenant_id",
    "context_snapshots.messages": "subtenant_id",
}
JSON = {"runs.envelope", "context_snapshots.messages"}


def matrix() -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for path in [Path("deploy/db-access.yaml"), *sorted(Path("packs").glob("*/db-access.yaml"))]:
        for service, rights in yaml.safe_load(path.read_text()).items():
            if service in out:
                raise SystemExit(f"{path}: {service} is already defined")
            out[service] = rights
    return out


async def login(conn: Any, role: str, password: str, extra: str = "") -> None:
    """A role cannot be created with bound parameters, so Postgres quotes the password itself."""
    verb = "ALTER" if await conn.fetchval("SELECT 1 FROM pg_roles WHERE rolname=$1", role) else "CREATE"
    sql = f"SELECT format('{verb} ROLE %I LOGIN {extra} PASSWORD %L', $1::text, $2::text)"  # noqa: S608
    await conn.execute(await conn.fetchval(sql, role, password))


async def access(conn: Any) -> None:
    """One transaction, so running services never see a moment without their rights."""
    async with conn.transaction():
        targets = [target for rights in matrix().values() for target in rights]
        extra = sorted({t.removesuffix(".*") for t in targets if t.endswith(".*")})
        schemas = ", ".join(["public", *extra])
        await conn.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA {schemas} FROM platform_app")
        await conn.execute(f"REVOKE ALL ON SCHEMA {', '.join(extra)} FROM platform_app")
        for service, rights in matrix().items():
            role = f"svc_{service}"
            await login(conn, role, os.environ[f"DB_PW_{service.upper()}"], "NOSUPERUSER NOBYPASSRLS")
            await conn.execute(f"GRANT platform_app TO {role}")
            await conn.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA {schemas} FROM {role}")
            for target, letters in rights.items():
                if letters == "X":
                    await conn.execute(f"GRANT EXECUTE ON FUNCTION {target} TO {role}")
                    continue
                verbs = ", ".join(RIGHTS[x] for x in letters)
                if target.endswith(".*"):
                    schema = target.removesuffix(".*")
                    await conn.execute(f"GRANT USAGE ON SCHEMA {schema} TO {role}")
                    await conn.execute(f"GRANT {verbs} ON ALL TABLES IN SCHEMA {schema} TO {role}")
                else:
                    await conn.execute(f"GRANT {verbs} ON {target} TO {role}")


async def seal_old_rows(conn: Any) -> None:
    for column, merchant in MERCHANT.items():
        table, name = column.split(".")
        like = f'"{PREFIX}%' if column in JSON else f"{PREFIX}%"
        rows = await conn.fetch(
            f"SELECT ctid::text AS at, org_id, {merchant} AS merchant, {name}::text AS value FROM {table} t"  # noqa: S608
            f" WHERE {name} IS NOT NULL AND {name}::text NOT LIKE $1",
            like,
        )
        async with conn.transaction():
            for r in rows:
                try:
                    sealed = await seal(conn, r["org_id"], r["merchant"], r["value"])
                except PlatformError:  # the key was destroyed, so the text must go too
                    sealed = ""
                kind = "jsonb" if column in JSON else "text"
                await conn.execute(
                    f"UPDATE {table} SET {name}=$2::text::{kind} WHERE ctid=$1::text::tid AND {name}::text=$3",  # noqa: S608
                    r["at"],
                    json.dumps(sealed) if column in JSON else sealed,
                    r["value"],
                )
        if rows:
            print("sealed", len(rows), column)


async def renew_vectors(conn: Any) -> None:
    """New vectors for stored text that has none, after a change of embedding model. Text is masked as in model-gateway."""
    chunks = await conn.fetch(
        "SELECT ctid::text AS at, context_header || E'\\n' || text AS text FROM chunks WHERE embedding IS NULL"
    )
    memories = await conn.fetch(
        "SELECT ctid::text AS at, content AS text FROM memories WHERE embedding IS NULL"
    )
    async with conn.transaction():
        for table, rows in (("chunks", chunks), ("memories", memories)):
            at, texts = [], []
            for r in rows:
                try:
                    [text] = await unseal(conn, [r["text"]])
                except PlatformError:  # the merchant's key was destroyed; the retention job deletes the row
                    text = "deleted"
                at.append(r["at"])
                texts.append(redact(text))
            vectors, _ = embedder().vectors(texts) if texts else ([], 0)
            named = ", embedding_model=$3" if table == "chunks" else ""
            extra = (MODEL,) if table == "chunks" else ()
            await conn.executemany(
                f"UPDATE {table} SET embedding=$2::text::vector{named} WHERE ctid=$1::text::tid",  # noqa: S608
                [(a, as_vector(v), *extra) for a, v in zip(at, vectors, strict=True)],
            )
            if texts:
                print("new vectors for", len(texts), table)
    for table in ("chunks", "memories"):
        await conn.execute(f"ALTER TABLE {table} VALIDATE CONSTRAINT has_vector")


async def main() -> None:
    conn = await asyncpg.connect(os.environ["OWNER_DATABASE_URL"])
    await conn.execute("SELECT pg_advisory_lock(42)")
    # Bookkeeping lives outside public: it is not tenant data and no service can see it.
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
    # Temporal creates its own two databases, but only if the role is not also called temporal.
    await login(conn, "temporal_svc", os.environ["TEMPORAL_DB_PASSWORD"], "CREATEDB")
    await conn.execute("CREATE SCHEMA IF NOT EXISTS checkpoints")
    # LangGraph owns these tables. They hold encrypted blobs keyed by "org:run"; only agent-runtime has the key.
    async with AsyncPostgresSaver.from_conn_string(
        os.environ["OWNER_DATABASE_URL"] + "?options=-csearch_path%3Dcheckpoints"
    ) as saver:
        await saver.setup()
    await access(conn)
    await seal_old_rows(conn)
    await renew_vectors(conn)
    await conn.close()


if __name__ == "__main__":
    asyncio.run(main())
