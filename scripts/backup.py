"""Backups of Postgres and MinIO, and the way back (INFRA-F09).

    make backup                        # into backups/<time>/, encrypted with BACKUP_KEY from .env
    make restore-drill                 # a fresh backup, restored into throwaway containers and compared; the stack is not touched
    make restore FROM=backups/<time>   # replaces the data of the running stack

A backup needs the .env of its stack to be of any use: BACKUP_KEY opens the files, TENANT_KEK and MINIO_KMS_KEY the data inside.
Keep a copy of .env somewhere else. Not in a backup: ClickHouse (traces), Redis (short-lived locks) and Redpanda (events in flight)."""

import argparse
import asyncio
import hashlib
import io
import json
import os
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import IO, Any

import asyncpg
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

PROJECT = os.environ.get("STACK", "agent-platform")
IMAGE = "agent-platform:dev"
OWNER = "platform_owner"
CHUNK = 1 << 20
PLATFORM_SERVICES = ("postgres", "minio")
# The whole audit chain, recomputed by the database itself.
CHAIN = """WITH c AS (SELECT org_id, seq, hash, prev_hash, lag(hash, 1, 'start') OVER w AS before, row_number() OVER w AS n,
  concat_ws('|', prev_hash, seq, kind, record_id, payload::text) AS body FROM audit_log WINDOW w AS (PARTITION BY org_id ORDER BY seq))
SELECT count(*) AS records, count(*) FILTER (WHERE seq <> n OR prev_hash <> before
  OR hash <> encode(sha256(convert_to(body, 'UTF8')), 'hex')) AS broken FROM c"""


def docker(*args: str, **kw: Any) -> subprocess.CompletedProcess[bytes]:
    done = subprocess.run(["docker", *args], capture_output=True, **kw)
    if done.returncode:
        raise SystemExit(f"docker {' '.join(args[:3])}: {done.stderr.decode()[-1500:]}")
    return done


def key() -> AESGCM:
    return AESGCM(bytes.fromhex(os.environ["BACKUP_KEY"]))


def seal(source: IO[bytes], path: Path) -> None:
    """Encrypted in pieces. Each piece knows its number and whether it is the last, so none can be moved, dropped or cut off."""
    with path.open("wb") as out:
        part, n = source.read(CHUNK), 0
        while True:
            following = source.read(CHUNK)
            nonce, last = os.urandom(12), not following
            sealed = key().encrypt(nonce, part, f"{path.name}|{n}|{last}".encode())
            out.write(struct.pack(">I", len(sealed)) + nonce + sealed)
            if last:
                return
            part, n = following, n + 1


def unseal(path: Path) -> Iterator[bytes]:
    left, n = path.stat().st_size, 0
    with path.open("rb") as f:
        while left:
            size = struct.unpack(">I", f.read(4))[0]
            nonce, left = f.read(12), left - 16 - size
            yield key().decrypt(nonce, f.read(size), f"{path.name}|{n}|{left == 0}".encode())
            n += 1


def out_of(command: list[str], path: Path) -> None:
    with tempfile.TemporaryFile() as err, subprocess.Popen(command, stdout=subprocess.PIPE, stderr=err) as p:
        assert p.stdout
        seal(p.stdout, path)
        if p.wait():
            err.seek(0)
            raise SystemExit(f"{path.name}: {err.read().decode()[-1500:]}")


def into(path: Path, command: list[str], tolerate: str = "") -> None:
    with (
        tempfile.TemporaryFile() as err,
        subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=err) as p,
    ):
        assert p.stdin
        for part in unseal(path):
            p.stdin.write(part)
        p.stdin.close()
        code = p.wait()
        err.seek(0)
        said = [
            x for x in err.read().decode().splitlines() if "ERROR" in x and not (tolerate and tolerate in x)
        ]
        if said or (code and not tolerate):
            raise SystemExit(f"{path.name}: exit {code} {said[:5]}")


async def contents(conn: Any) -> dict[str, Any]:
    """What must be the same after a restore."""
    tables = await conn.fetch(
        "SELECT format('%I.%I', schemaname, tablename) AS t FROM pg_tables WHERE schemaname NOT IN ('pg_catalog','information_schema') ORDER BY 1"
    )
    rows = {t["t"]: await conn.fetchval(f"SELECT count(*) FROM {t['t']}") for t in tables}  # noqa: S608
    chain = dict(await conn.fetchrow(CHAIN))
    rules = await conn.fetchval("SELECT count(*) FROM pg_policies")
    rights = await conn.fetchval(
        "SELECT count(*) FROM information_schema.role_table_grants WHERE grantee LIKE 'svc_%'"
    )
    return {"rows": rows, "audit_chain": chain, "row_security_rules": rules, "rights": rights}


class Reader(io.RawIOBase):
    """An encrypted file as a readable stream."""

    def __init__(self, path: Path) -> None:
        self.parts, self.rest = unseal(path), b""

    def readable(self) -> bool:
        return True

    def readinto(self, into: Any) -> int:
        while not self.rest:
            try:
                self.rest = next(self.parts)
            except StopIteration:
                return 0
        n = min(len(into), len(self.rest))
        into[:n], self.rest = self.rest[:n], self.rest[n:]
        return n


def in_tar(path: Path) -> dict[str, str]:
    with tarfile.open(fileobj=io.BufferedReader(Reader(path)), mode="r|") as tar:
        return {e.name: hashlib.sha256(f.read()).hexdigest() for e in tar if (f := tar.extractfile(e))}


def container(service: str) -> str:
    return f"{PROJECT}-{service}-1"


async def backup() -> Path:
    folder = Path("backups") / f"{datetime.now(UTC):%Y%m%d-%H%M%S}-{PROJECT}"
    folder.mkdir(parents=True, mode=0o700)
    pg, started = ["docker", "exec", container("postgres")], time.monotonic()
    port = os.environ.get("PORT_POSTGRES", "18432")
    conn = await asyncpg.connect(
        f"postgresql://{OWNER}:{os.environ['POSTGRES_PASSWORD']}@127.0.0.1:{port}/platform",
        command_timeout=120,
    )
    names = [
        r[0]
        for r in await conn.fetch(
            "SELECT datname FROM pg_database WHERE NOT datistemplate AND datname <> 'postgres'"
        )
    ]
    async with conn.transaction(isolation="repeatable_read", readonly=True):
        snapshot = await conn.fetchval("SELECT pg_export_snapshot()")
        await conn.execute("SET LOCAL timezone = 'UTC'")
        jobs = [
            (
                ["pg_dump", "-U", OWNER, "-Fc", "-d", n]
                + ([f"--snapshot={snapshot}"] if n == "platform" else []),
                f"{n}.dump",
            )
            for n in names
        ] + [(["pg_dumpall", "-U", OWNER, "--globals-only"], "globals.sql")]
        objects = ["docker", "exec", container("finops-service"), "python", "scripts/objects.py", "dump"]
        inside, *_ = await asyncio.gather(
            contents(conn),
            *(asyncio.to_thread(out_of, [*pg, *c], folder / f) for c, f in jobs),
            asyncio.to_thread(out_of, objects, folder / "objects.tar"),
        )
    await conn.close()
    files = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.iterdir())}
    about = {
        "taken_at": datetime.now(UTC).isoformat(),
        "stack": PROJECT,
        "databases": names,
        "files": files,
        "contents": inside,
    }
    (folder / "about.json").write_text(json.dumps(about, indent=1))
    size = sum(p.stat().st_size for p in folder.iterdir()) / 1e6
    print(
        f"backup in {folder}: {len(names)} databases and all objects, {size:.0f} MB, {time.monotonic() - started:.0f} s"
    )
    return folder


def about(folder: Path) -> dict[str, Any]:
    told: dict[str, Any] = json.loads((folder / "about.json").read_text())
    for name, digest in told["files"].items():
        if hashlib.sha256((folder / name).read_bytes()).hexdigest() != digest:
            raise SystemExit(f"{name} is damaged; nothing was restored")
    return told


def fill(folder: Path, databases: list[str], postgres: str, objects: list[str]) -> None:
    psql = ["docker", "exec", "-i", postgres, "psql", "-U", OWNER, "-d", "postgres"]
    into(folder / "globals.sql", psql, tolerate="already exists")
    for name in databases:
        there = docker(
            "exec",
            postgres,
            "psql",
            "-U",
            OWNER,
            "-d",
            "postgres",
            "-Atc",
            f"SELECT 1 FROM pg_database WHERE datname='{name}'",
        )
        if there.stdout.strip():
            docker("exec", postgres, "dropdb", "-U", OWNER, "--force", name)
        docker("exec", postgres, "createdb", "-U", OWNER, name)
        restore = ["docker", "exec", "-i", postgres, "pg_restore", "-U", OWNER, "-d", name, "--exit-on-error"]
        into(folder / f"{name}.dump", restore)
    into(folder / "objects.tar", objects)


@contextmanager
def throwaway() -> Iterator[tuple[str, str, str]]:
    """An empty Postgres and MinIO on a network of their own, without ports. Both disappear afterwards."""
    name = f"{PROJECT}-drill-{os.getpid()}"
    pg, s3 = f"{name}-postgres", f"{name}-minio"
    image = {
        s: docker("inspect", "-f", "{{.Config.Image}}", container(s)).stdout.decode().strip()
        for s in PLATFORM_SERVICES
    }
    docker("network", "create", "--internal", name)
    try:
        docker("run", "-d", "--rm", "--name", pg, "--network", name, "-m", "1g", "-e", f"POSTGRES_USER={OWNER}", "-e", "POSTGRES_PASSWORD",
               image["postgres"], env=os.environ)  # fmt: skip
        docker("run", "-d", "--rm", "--name", s3, "--network", name, "-m", "512m", "-e", "MINIO_ROOT_USER=platform",
               "-e", "MINIO_ROOT_PASSWORD", "-e", "MINIO_KMS_SECRET_KEY", "-e", "MINIO_KMS_AUTO_ENCRYPTION=on",
               "--entrypoint", "sh", image["minio"], "-c", "mkdir -p /tmp/data && exec minio server /tmp/data",
               env=os.environ | {"MINIO_ROOT_PASSWORD": os.environ["MINIO_PASSWORD"], "MINIO_KMS_SECRET_KEY": f"platform:{os.environ['MINIO_KMS_KEY']}"})  # fmt: skip
        for _ in range(60):
            ready = subprocess.run(
                ["docker", "exec", pg, "pg_isready", "-h", "127.0.0.1", "-U", OWNER], capture_output=True
            )
            alive = subprocess.run(["docker", "exec", s3, "mc", "ready", "local"], capture_output=True)
            if ready.returncode == 0 and alive.returncode == 0:
                break
            time.sleep(1)
        else:
            raise SystemExit("the throwaway containers did not start")
        yield name, pg, s3
    finally:
        subprocess.run(["docker", "rm", "-f", pg, s3], capture_output=True)
        subprocess.run(["docker", "network", "rm", name], capture_output=True)


# Runs in the platform's image next to the restored copy: reads it the way the services do.
INSPECT = """
import asyncio, asyncpg, json, os, sys
sys.path.insert(0, "scripts")
from backup import contents
from common.vault import PREFIX, unseal
async def main():
    c = await asyncpg.connect(os.environ["COPY"])
    await c.execute("SET timezone = 'UTC'")
    out = await contents(c)
    sealed = [r[0] for r in await c.fetch("SELECT content FROM messages WHERE content LIKE $1 LIMIT 50", PREFIX + "%")]
    out["readable"] = [len(sealed), sum(not t.startswith(PREFIX) for t in await unseal(c, sealed))]
    print(json.dumps(out))
asyncio.run(main())
"""


def drill(folder: Path) -> None:
    told, started = about(folder), time.monotonic()
    with throwaway() as (network, pg, s3):
        s3_env = ["-e", "S3_ACCESS_KEY=platform", "-e", "S3_SECRET_KEY", "-e", f"S3_ENDPOINT={s3}:9000"]
        env = os.environ | {
            "S3_SECRET_KEY": os.environ["MINIO_PASSWORD"],
            "COPY": f"postgresql://{OWNER}:{os.environ['POSTGRES_PASSWORD']}@{pg}/platform",
        }
        run = ["run", "--rm", "-i", "--network", network, "-m", "512m"]
        os.environ["S3_SECRET_KEY"] = env["S3_SECRET_KEY"]
        fill(
            folder,
            told["databases"],
            pg,
            ["docker", *run, *s3_env, IMAGE, "python", "scripts/objects.py", "load"],
        )
        took = time.monotonic() - started
        out = docker(*run, "-e", "COPY", "-e", "TENANT_KEK", IMAGE, "python", "-c", INSPECT, env=env).stdout
        copy = json.loads(out)
        listed = docker(*run, *s3_env, IMAGE, "python", "scripts/objects.py", "digests", env=env).stdout
    objects, saved = json.loads(listed), in_tar(folder / "objects.tar")
    want, (found, opened) = told["contents"], copy.pop("readable")
    wrong = [
        f"{t}: {n} rows, restored {copy['rows'].get(t)}"
        for t, n in want["rows"].items()
        if copy["rows"].get(t) != n
    ]
    checks = [
        ("every table has the same number of rows", not wrong, "; ".join(wrong[:3]) or f"{len(want['rows'])} tables, {sum(want['rows'].values())} rows"),
        ("the audit chain is unbroken", copy["audit_chain"] == want["audit_chain"] and not copy["audit_chain"]["broken"], copy["audit_chain"]),
        ("rules between customers and rights are back", all(copy[k] == want[k] for k in ("row_security_rules", "rights")), f"{copy['row_security_rules']} rules, {copy['rights']} rights"),
        ("sealed messages can be read with the keys in .env", found > 0 and found == opened, f"{opened} of {found}"),
        ("every object is back, byte for byte", objects == saved, f"{len(objects)} of {len(saved)} objects"),
    ]  # fmt: skip
    text = [
        f"# Restore drill\n\n{datetime.now(UTC):%Y-%m-%d %H:%M} UTC, from `{folder}`. Restored in {took:.0f} s.\n",
        "| Check | Result | Seen |",
        "|---|---|---|",
    ]
    text += [f"| {what} | {'passed' if good else 'FAILED'} | {seen} |" for what, good, seen in checks]
    Path("reports").mkdir(exist_ok=True)
    Path("reports/restore-drill.md").write_text("\n".join(text) + "\n")
    print("\n".join(text))
    sys.exit(not all(good for _, good, _ in checks))


def restore(folder: Path, sure: bool) -> None:
    told = about(folder)
    if not sure:
        raise SystemExit(
            f"this replaces all data of the stack {PROJECT} with the backup of {told['taken_at']}; add SURE=yes to do it"
        )
    if told["stack"] != PROJECT:
        raise SystemExit(f"this backup is from the stack {told['stack']}, not {PROJECT}")
    compose = ["compose", "-p", PROJECT]
    running = docker(*compose, "ps", "--services", "--status", "running").stdout.decode().split()
    others = [s for s in running if s not in (*PLATFORM_SERVICES, "finops-service")]
    docker(*compose, "stop", "-t", "15", *others)
    objects = ["docker", "exec", "-i", container("finops-service"), "python", "scripts/objects.py", "load"]
    try:
        fill(folder, told["databases"], container("postgres"), objects)
    finally:
        docker(*compose, "start", *others)
    docker(*compose, "restart", "finops-service")
    print(f"restored {folder}; objects that are newer than the backup were left in place")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("what", choices=["backup", "drill", "restore"])
    p.add_argument("--from", dest="folder", type=Path)
    p.add_argument("--sure", action="store_true")
    a = p.parse_args()
    if a.what == "restore":
        if not a.folder:
            raise SystemExit("name the backup: --from backups/<time>")
        restore(a.folder, a.sure)
    else:
        made = a.folder or asyncio.run(backup())
        if a.what == "drill":
            drill(made)
