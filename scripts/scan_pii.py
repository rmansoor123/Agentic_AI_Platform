"""Send made-up card, SSN and bank numbers through the platform, then look for them in every store (XC-SEC-01).

A scan that finds nothing proves little by itself. So the same message carries a harmless marker word, and the scan fails
unless it finds the marker, or the conversation's ID, in each store it claims to have read.
"""

import asyncio
import json
import os
import re
import secrets
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import asyncpg
import httpx
from common.vault import SEALED, unseal
from langgraph.checkpoint.serde.encrypted import EncryptedSerializer

CARD, SSN, BANK = "4111 1111 1111 1111", "123-45-6789", "000123456789"
NUMBERS = {
    name: re.compile(r"(?<!\d)" + r"[ -]?".join(re.sub(r"\D", "", value)) + r"(?!\d)")
    for name, value in (("card", CARD), ("ssn", SSN), ("bank", BANK))
}
STACK = os.environ.get("STACK", "agent-platform")
PG = f"localhost:{os.environ.get('PORT_POSTGRES', '18432')}"
CHANNEL = f"http://localhost:{os.environ.get('PORT_CHANNEL', '18000')}"
IDENTITY = f"http://localhost:{os.environ.get('PORT_IDENTITY', '18001')}"

REDIS_DUMP = """
import os, redis
for db in (0, 1):
    r = redis.Redis.from_url(os.environ['REDIS_URL'].rsplit('/', 1)[0] + f'/{db}', decode_responses=True, encoding_errors='replace')
    for k in r.scan_iter(count=500):
        read = {'string': r.get, 'hash': r.hgetall, 'set': r.smembers, 'stream': r.xrange,
                'list': lambda k: r.lrange(k, 0, -1), 'zset': lambda k: r.zrange(k, 0, -1, withscores=True)}.get(r.type(k))
        print(k, read(k) if read else '')
"""


def shell(service: str, command: list[str], stdin: str | None = None) -> str:
    out = subprocess.run(
        ["docker", "exec", "-i", f"{STACK}-{service}-1", *command],
        input=stdin,
        capture_output=True,
        text=True,
        errors="replace",
    )
    if out.returncode:
        raise RuntimeError(f"cannot read {service}: {out.stderr[-300:]}")
    return out.stdout


def readable(value: Any) -> str:
    return value.decode("utf-8", "ignore") if isinstance(value, bytes) else str(value)


async def database(name: str) -> str:
    """Every table of one database, sealed values opened first: encrypted text would hide a leak."""
    c = await asyncpg.connect(f"postgresql://platform_owner:{os.environ['POSTGRES_PASSWORD']}@{PG}/{name}")
    try:
        parts: list[str] = []
        tables = await c.fetch(
            "SELECT format('%I.%I', schemaname, tablename) AS t FROM pg_tables WHERE schemaname NOT IN ('pg_catalog','information_schema')"
        )
        for t in tables:
            if name == "platform" and t["t"].startswith("checkpoints."):
                continue
            async with c.transaction():
                async for row in c.cursor(f"SELECT * FROM {t['t']}", prefetch=500):  # noqa: S608
                    parts.append(f"{t['t']} " + " ".join(readable(v) for v in row.values()))
        text = "\n".join(parts)
        if name == "platform":
            live = {
                r["key_id"] for r in await c.fetch("SELECT key_id FROM tenant_keys WHERE wrapped IS NOT NULL")
            }
            sealed = list({m[0] for m in SEALED.finditer(text) if m[1] in live})
            text += "\n" + "\n".join(await unseal(c, sealed))
        return text
    finally:
        await c.close()


async def checkpoints(opened: bool) -> str:
    """The state of paused and finished runs: the encrypted values, or the index beside them."""
    serde = EncryptedSerializer.from_pycryptodome_aes(key=bytes.fromhex(os.environ["CHECKPOINT_KEY"]))
    c = await asyncpg.connect(f"postgresql://platform_owner:{os.environ['POSTGRES_PASSWORD']}@{PG}/platform")
    try:
        if not opened:
            return "\n".join(r[0] for r in await c.fetch("SELECT t::text FROM checkpoints.checkpoints t"))
        parts = []
        for table in ("checkpoint_blobs", "checkpoint_writes"):
            for r in await c.fetch(f"SELECT type, blob FROM checkpoints.{table} WHERE blob IS NOT NULL"):  # noqa: S608
                parts.append(str(serde.loads_typed((r["type"], r["blob"]))))
        return "\n".join(parts)
    finally:
        await c.close()


def clickhouse() -> str:
    def ask(sql: str) -> str:
        return shell(
            "clickhouse",
            ["sh", "-c", 'clickhouse-client --user langfuse --password "$CLICKHOUSE_PASSWORD"'],
            sql,
        )

    tables = ask(
        "SELECT name FROM system.tables WHERE database='default' AND engine NOT LIKE '%View%'"
    ).split()
    return "\n".join(ask(f"SELECT * FROM default.`{t}` FORMAT JSONEachRow") for t in tables)  # noqa: S608


def minio() -> str:
    script = """
        walk() { for f in "$1"/*; do if [ -d "$f" ]; then walk "$f"; elif [ -f "$f" ]; then cat "$f"; echo; fi; done; }
        d=$(mktemp -d) || exit 1
        mc alias set scan http://127.0.0.1:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD" >/dev/null &&
        mc mirror --quiet scan/langfuse "$d" >/dev/null && walk "$d"
        s=$?; rm -rf "$d"; exit $s
    """
    return shell("minio", ["sh", "-c", script])


def kafka() -> str:
    topics = [line.split()[0] for line in shell("redpanda", ["rpk", "topic", "list"]).splitlines()[1:]]
    return shell("redpanda", ["rpk", "topic", "consume", *[t for t in topics if t[0] != "_"], "-o", ":end"])


def logs() -> str:
    names = subprocess.run(
        ["docker", "ps", "-a", "--filter", f"label=com.docker.compose.project={STACK}", "--format", "{{.Names}}"],
        capture_output=True, text=True, check=True,
    ).stdout.split()  # fmt: skip
    read = lambda n: subprocess.run(["docker", "logs", n], capture_output=True, text=True, errors="replace")  # noqa: E731
    return "\n".join(o.stdout + o.stderr for o in map(read, names))


async def metrics() -> str:
    async with httpx.AsyncClient() as c:
        return (await c.get(f"http://127.0.0.1:{os.environ.get('PORT_FINOPS', '18014')}/metrics")).text


def datasets() -> str:
    return "\n".join(p.read_text() for p in Path("packs").glob("*/evals/*.*"))


async def plant() -> dict[str, str]:
    """One conversation as Maria, plus feedback on it. Returns what must be found again."""
    marker = "zebrafinch" + "".join(secrets.choice("bcdfghjklm") for _ in range(8))
    async with httpx.AsyncClient(base_url=CHANNEL, timeout=60) as c:
        who = {"org_id": "org_demo", "user_id": "usr_maria", "subtenant_id": "mer_maria_bakery"}
        r = await c.post(IDENTITY + "/v1/dev/token", json=who)
        c.headers["Authorization"] = f"Bearer {r.raise_for_status().json()['access_token']}"
        text = (
            f"Where is my deposit? We call our oven {marker}. We are closed on Sundays."
            f" My card is {CARD}, my social security number is {SSN} and my account number is {BANK}."
        )
        r = await c.post("/v1/messages", json={"text": text, "channel": "web_chat"})
        ids = r.raise_for_status().json()
        async with asyncio.timeout(90):
            while len(said := (await c.get(f"/v1/sessions/{ids['session_id']}/messages")).json()) < 2:
                await asyncio.sleep(1)
        body = {
            "trace_id": ids["trace_id"],
            "type": "correction",
            "value": f"{marker} card {CARD} ssn {SSN} account {BANK}",
        }
        (await c.post("/v1/feedback", json=body)).raise_for_status()
    return {"marker": marker, "trace": ids["trace_id"], "run": ids["run_id"], "answer": said[-1]["content"]}


def leaks(text: str) -> Iterable[str]:
    for name, pattern in NUMBERS.items():
        if m := pattern.search(text):
            around = re.sub(r"\d", "#", text[max(0, m.start() - 80) : m.end() + 40])
            yield f"{name} number near: {json.dumps(around)}"


async def scan(planted: dict[str, str]) -> list[str]:
    """What is wrong, or an empty list. Stores are read at the same time; trace storage gets a minute to catch up, the rest 10 s."""
    marker, trace_id = planted["marker"], planted["trace"]
    reads: dict[str, tuple[Any, str | None]] = {
        "postgres": (lambda: database("platform"), marker),
        "paused runs": (lambda: checkpoints(opened=True), planted["answer"]),
        "paused runs, index": (lambda: checkpoints(opened=False), planted["run"]),
        "langfuse database": (lambda: database("langfuse"), None),
        "temporal database": (lambda: database("temporal"), None),
        "traces (clickhouse)": (lambda: asyncio.to_thread(clickhouse), marker),
        "trace uploads (minio)": (lambda: asyncio.to_thread(minio), marker),
        "redis": (lambda: asyncio.to_thread(shell, "agent-runtime", ["python", "-c", REDIS_DUMP]), trace_id),
        "events (kafka)": (lambda: asyncio.to_thread(kafka), trace_id),
        "metrics (prometheus)": (metrics, "platform_agent_runs"),
        "logs": (lambda: asyncio.to_thread(logs), None),
        "eval datasets": (lambda: asyncio.to_thread(datasets), None),
    }

    async def one(name: str) -> list[str]:
        read, proof = reads[name]
        text = ""
        for _ in range(12 if (late := "trace" in name) else 2):
            text = await read()
            if proof is None or proof in text:
                break
            await asyncio.sleep(5)
        else:
            return [f"{name}: the marker was not found, so this store was not really checked"]
        if late:  # the first steps of a conversation arrive before the last ones
            await asyncio.sleep(5)
            text = await read()
        if not text:
            return [f"{name}: nothing could be read"]
        print(f"{name}: read {len(text) / 1e6:.1f} MB")
        return [f"{name}: {x}" for x in leaks(text)]

    return [problem for found in await asyncio.gather(*(one(n) for n in reads)) for problem in found]


async def main() -> None:
    problems = await scan(await plant())
    sys.exit("\n".join(problems) if problems else print("clean: no canary number in any store"))


if __name__ == "__main__":
    asyncio.run(main())
