"""Chaos test (INFRA-F10): takes parts of the running stack away and checks the behavior that section 13.1 of the spec demands.

    make chaos                     # every failure once, about five minutes
    make chaos ONLY="redis loop"   # some of them
    make chaos-restarts N=100      # ORCH-N02: kills the runtime again and again under load; no run may get lost

It stops containers of this project only, and starts them again whatever happens."""

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import asyncpg

from tests.integration.test_bakery import CHANNEL, said, talk
from tests.integration.test_live_quality import EVAL
from tests.integration.test_tools import PG, agent_token, call, post, user_token

STACK = os.environ.get("STACK", "agent-platform")
READ, WRITE = "merchant-devices.get_device_health", "merchant-cases.create_support_case"
QUESTION = "My reader shows error E-204, what do I do?"
HELD = "Where is my deposit from yesterday?"
NO_HEALTH_CHECK = ("otel-collector", "opa")
Check = Callable[[asyncpg.Pool], Awaitable[str]]


async def docker(*args: str) -> str:
    done = await asyncio.to_thread(subprocess.run, ["docker", *args], capture_output=True, text=True)
    if done.returncode:
        raise RuntimeError(done.stderr[-300:])
    return done.stdout.strip()


def names(*services: str) -> list[str]:
    return [f"{STACK}-{s}-1" for s in services]


async def healthy(*services: str) -> None:
    async with asyncio.timeout(120):
        for s in services:
            if s in NO_HEALTH_CHECK:
                continue
            while await docker("inspect", "-f", "{{.State.Health.Status}}", *names(s)) != "healthy":  # noqa: ASYNC110
                await asyncio.sleep(0.5)


@asynccontextmanager
async def without(*services: str, how: str = "kill", back: str = "start") -> AsyncIterator[None]:
    await docker(how, *names(*services))
    try:
        yield
    finally:
        await docker(back, *names(*services))
        await healthy(*services)


def outcome(events: list[tuple[str, dict[str, str]]]) -> str:
    return next(d["outcome"] for e, d in events if e == "done")


def need(good: bool, seen: object) -> None:
    if not good:
        raise AssertionError(str(seen))


async def to_a_person(*services: str, text: str = QUESTION, how: str = "kill", back: str = "start") -> str:
    """The customer always gets an answer: with the assistant half broken, a person takes over."""
    async with without(*services, how=how, back=back):
        started = time.monotonic()
        events, _ = await talk(text)
    need(outcome(events) == "escalated" and len(said(events)) > 20, (outcome(events), said(events)))
    return f"escalated after {time.monotonic() - started:.0f} s: {said(events)[:110]}"


async def provider(db: asyncpg.Pool) -> str:
    return await to_a_person("litellm")


async def model_gateway(db: asyncpg.Pool) -> str:
    return await to_a_person("model-gateway")


async def mcp_gateway(db: asyncpg.Pool) -> str:
    return await to_a_person("mcp-gateway", text="My card reader keeps disconnecting, what is wrong with it?")


async def slow_tool(db: asyncpg.Pool) -> str:
    """A frozen server answers nothing at all, which is worse than one that is gone."""
    token = await agent_token()
    async with without("merchant-devices", how="pause", back="unpause"):
        seen = []
        for _ in range(6):
            started = time.monotonic()
            out = await call(token, READ)
            seen.append((out["outcome"], time.monotonic() - started))
    need(seen[0][0] == "upstream_error" and seen[-1][0] == "circuit_open" and seen[-1][1] < 2, seen)
    async with asyncio.timeout(90):
        while (await call(token, READ))["outcome"] != "success":  # noqa: ASYNC110
            await asyncio.sleep(2)
    return f"gave up after {seen[0][1]:.0f} s, then the circuit opened ({seen[-1][1]:.1f} s); it closed again afterwards"


async def guardrail(db: asyncpg.Pool) -> str:
    token, before = await user_token(), await db.fetchval("SELECT count(*) FROM tool_call_records")
    async with without("guardrail-service"):
        r = await post(CHANNEL, "/v1/messages", token, text=QUESTION, channel="clover_device")
        code, text = r.status_code, r.text
        if code == 202:
            events, _ = await talk(QUESTION)
            text = f"{outcome(events)}: {said(events)}"
            need(outcome(events) in ("escalated", "blocked"), text)
    need(await db.fetchval("SELECT count(*) FROM tool_call_records") == before, "a tool was called unchecked")
    return f"nothing passes unchecked: {code}, {text[:110]}"


async def policy(db: asyncpg.Pool) -> str:
    token = await agent_token()
    async with without("policy-service"):
        out = await call(token, WRITE, {"summary": "chaos"}, idempotency_key=uuid4().hex)
    need(out["outcome"] in ("denied", "unavailable"), out)
    return f"a write is not carried out: {out['outcome']}"


async def redis(db: asyncpg.Pool) -> str:
    token = await agent_token()
    async with without("redis"):
        write = await call(token, WRITE, {"summary": "chaos"}, idempotency_key=uuid4().hex)
        read = await call(token, READ)
    need(write["outcome"] == "unavailable" and read["outcome"] == "success", (write, read))
    return "writes are refused, reads go on"


async def postgres(db: asyncpg.Pool) -> str:
    """Killed in the middle of a conversation, not stopped politely."""
    token, sql = await user_token(), "SELECT status, outcome, recoveries FROM runs WHERE run_id=$1"
    r = await post(CHANNEL, "/v1/messages", token, text=QUESTION, channel="clover_device")
    ids = r.json()
    async with without("postgres"):
        code = (
            await post(CHANNEL, "/v1/messages", token, text=QUESTION, channel="clover_device")
        ).status_code
    need(code >= 500, code)
    async with asyncio.timeout(150):
        while True:
            try:
                run = await db.fetchrow(sql, ids["run_id"])
                need(run is not None, "the run is gone")
                if run["status"] == "done":
                    break
            except (OSError, asyncpg.PostgresError, asyncpg.InterfaceError):
                pass
            await asyncio.sleep(1)
    events, _ = await talk(QUESTION)
    need(outcome(events) == "resolved", said(events))
    return f"new messages got {code}; the interrupted run ended as {run['outcome']}, and the next one works"


async def runtime(db: asyncpg.Pool) -> str:
    return await restarts(db, 3)


async def temporal(db: asyncpg.Pool) -> str:
    """A customer waits for a decision while the clockwork behind the waiting is killed."""
    await db.execute(
        "UPDATE mock_deposits SET status='HELD', hold_reason='RISK_REVIEW' WHERE subtenant_id='mer_maria_bakery'"
    )
    await db.execute(
        "UPDATE mock_cases SET status='resolved' WHERE status='open' AND subtenant_id='mer_maria_bakery'"
    )
    try:
        _, ids = await talk(HELD)
        waiting = await db.fetchval("SELECT waiting_for FROM runs WHERE run_id=$1", ids["run_id"])
        need(bool(waiting), "the run does not wait")
        async with without("temporal", "workflow-worker"):
            await asyncio.sleep(2)
        r = await post(
            EVAL, f"/v1/simulate/cases/{waiting.split(':')[-1]}/resolve", await user_token("usr_admin", None)
        )
        need(r.status_code == 200, r.text)
        async with asyncio.timeout(90):
            while await db.fetchval("SELECT status FROM runs WHERE run_id=$1", ids["run_id"]) != "done":  # noqa: ASYNC110
                await asyncio.sleep(0.5)
        result = await db.fetchval("SELECT outcome FROM runs WHERE run_id=$1", ids["run_id"])
        need(result == "resolved", result)
        return "the waiting run survived and ended when the decision came"
    finally:
        await db.execute(
            "UPDATE mock_deposits SET status='HELD', hold_reason='RISK_REVIEW' WHERE subtenant_id='mer_maria_bakery'"
        )


async def redpanda(db: asyncpg.Pool) -> str:
    async with without("redpanda"):
        events, ids = await talk(QUESTION)
        kept = await db.fetchval(
            "SELECT count(*) FROM unsent_events WHERE event->>'run_id'=$1", ids["run_id"]
        )
    need(outcome(events) == "resolved" and kept == 1, (outcome(events), kept))
    async with asyncio.timeout(120):
        while await db.fetchval(
            "SELECT count(*) FROM unsent_events WHERE event->>'run_id'=$1", ids["run_id"]
        ):  # noqa: ASYNC110
            await asyncio.sleep(1)
    return "conversations go on; the event arrived once the bus was back"


async def telemetry(db: asyncpg.Pool) -> str:
    async with without("langfuse-web", "langfuse-worker", "otel-collector"):
        events, _ = await talk(QUESTION)
    need(outcome(events) == "resolved", said(events))
    return "agents notice nothing"


async def restarts(db: asyncpg.Pool, times: int) -> str:
    """Four customers talk all the time. After each kill the runtime comes back while they wait."""
    stop, runs, broken = asyncio.Event(), [], []

    async def customer() -> None:
        while not stop.is_set():
            token = await user_token()
            r = await post(CHANNEL, "/v1/messages", token, text=QUESTION, channel="clover_device")
            if r.status_code == 202:
                runs.append(r.json()["run_id"])
            elif (
                r.status_code != 503
            ):  # 503 is the honest answer while the runtime is away: the message was not accepted
                broken.append(f"{r.status_code} {r.text[:80]}")
            await asyncio.sleep(1)

    customers = [asyncio.create_task(customer()) for _ in range(4)]
    for i in range(times):
        await asyncio.sleep(0.2 + (i * 7 % 20) / 10)  # another moment of a run each time
        await docker("kill", *names("agent-runtime"))
        await docker("start", *names("agent-runtime"))
        await healthy("agent-runtime")
        if i % 20 == 19:
            print(f"     {i + 1} restarts, {len(runs)} runs", flush=True)
    stop.set()
    await asyncio.gather(*customers)
    left: list[str] = runs
    async with asyncio.timeout(600):
        while left := [
            r[0]
            for r in await db.fetch(
                "SELECT run_id FROM runs WHERE run_id = ANY($1) AND status NOT IN ('done','waiting')", runs
            )
        ]:
            await asyncio.sleep(2)
    known = await db.fetchval("SELECT count(*) FROM runs WHERE run_id = ANY($1)", runs)
    recovered = await db.fetchval("SELECT count(*) FROM runs WHERE run_id = ANY($1) AND recoveries > 0", runs)
    twice = await db.fetchval(
        "SELECT count(*) FROM (SELECT 1 FROM messages m JOIN runs r USING (org_id, trace_id) WHERE r.run_id = ANY($1) AND m.role='assistant'"
        " GROUP BY m.trace_id HAVING count(*) > 1) x", runs)  # fmt: skip
    need(
        bool(runs) and known == len(runs) and not left and not twice and not broken,
        (known, len(runs), left[:3], twice, broken[:3]),
    )
    return f"{times} kills, {len(runs)} runs, {recovered} of them interrupted; none lost, none answered twice"


CHECKS: dict[str, tuple[str, Check]] = {
    "provider": ("Model provider gone", provider),
    "model-gateway": ("model-gateway killed", model_gateway),
    "mcp-gateway": ("mcp-gateway killed", mcp_gateway),
    "slow-tool": ("A tool server freezes", slow_tool),
    "guardrail": ("guardrail-service killed", guardrail),
    "policy": ("policy-service killed", policy),
    "redis": ("Redis killed", redis),
    "postgres": ("Postgres killed during a run", postgres),
    "runtime": ("agent-runtime killed during runs", runtime),
    "temporal": ("Temporal killed while a run waits", temporal),
    "redpanda": ("Event bus killed", redpanda),
    "telemetry": ("Langfuse and the collector killed", telemetry),
}
ELSEWHERE = "Budget exhausted, a bad release and a switched-off tool: `make operate-demo`. A runaway loop: tests/unit."


async def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("only", nargs="*", choices=[*CHECKS, []])
    p.add_argument("--restarts", type=int, default=0)
    a = p.parse_args()
    db = await asyncpg.create_pool(
        f"postgresql://platform_owner:{os.environ['POSTGRES_PASSWORD']}@{PG}", min_size=0, max_size=2
    )
    todo = {k: CHECKS[k] for k in a.only or CHECKS}
    if a.restarts:
        todo = {
            "restarts": (
                f"agent-runtime killed {a.restarts} times (ORCH-N02)",
                lambda db: restarts(db, a.restarts),
            )
        }
    rows, bad = [], False
    for what, check in todo.values():
        started = time.monotonic()
        try:
            good, seen = True, await check(db)
        except Exception as exc:
            good, seen = False, f"{type(exc).__name__}: {str(exc)[:300]}"
        bad |= not good
        rows.append(
            f"| {what} | {'as required' if good else 'WRONG'} | {json.dumps(seen)[1:-1].replace('|', '/')} |"
        )
        print(
            f"{'ok  ' if good else 'FAIL'} {what} ({time.monotonic() - started:.0f} s)\n       {seen}",
            flush=True,
        )
    out = Path("reports") / ("restarts.md" if a.restarts else "chaos.md")
    out.parent.mkdir(exist_ok=True)
    head = f"# {'Restarts' if a.restarts else 'Chaos test'}\n\n{datetime.now(UTC):%Y-%m-%d %H:%M} UTC. {ELSEWHERE}\n\n| Failure | Behavior | Seen |\n|---|---|---|\n"
    if not a.only:
        out.write_text(head + "\n".join(rows) + "\n")
    sys.exit(bad)


if __name__ == "__main__":
    asyncio.run(main())
