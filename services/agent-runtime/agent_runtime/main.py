"""Runs agent graphs. State is checkpointed (encrypted) in Postgres; progress goes out on a Redis stream."""

import asyncio
import hmac
import importlib
import json
import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal

from common.auth import Claims, require_claims, verify
from common.clients import Services
from common.config import env
from common.errors import PlatformError
from common.events import Publisher
from common.ids import new_id
from common.service import create_app
from common.tenancy import TenantDB, owned_session
from common.vault import seal, seal_json, unseal_json, unseal_rows
from common.waits import Wait, start_wait
from fastapi import Depends, FastAPI, Header
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.encrypted import EncryptedSerializer
from langgraph.types import Command
from platform_sdk import steps
from platform_sdk.agent import AgentContext, AgentGraph, StopRun, needs_person
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel
from redis.asyncio import Redis
from schemas.envelope import Envelope
from telemetry.setup import request_trace, span
from temporalio.client import Client

log = logging.getLogger("agent-runtime")
db: TenantDB
services: Services
redis: Redis
saver: AsyncPostgresSaver
events: Publisher
temporal: Client
tasks: set[asyncio.Task[None]] = set()
LEASE_S, MAX_RECOVERIES, HISTORY_MESSAGES = 15, 3, 60
RECOVER = object()  # start value meaning: continue from the last checkpoint


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    global db, services, redis, saver, events, temporal
    db, services = await TenantDB.connect(env("DATABASE_URL")), Services(timeout_s=100)
    redis = Redis.from_url(env("REDIS_URL"), decode_responses=True)
    pool = AsyncConnectionPool(
        env("DATABASE_URL"),
        open=False,
        max_size=5,
        kwargs={
            "autocommit": True,
            "prepare_threshold": 0,
            "row_factory": dict_row,
            "options": "-c search_path=checkpoints",
        },
    )
    await pool.open()
    serde = EncryptedSerializer.from_pycryptodome_aes(key=bytes.fromhex(env("CHECKPOINT_KEY")))
    saver = AsyncPostgresSaver(pool, serde=serde)  # type: ignore[arg-type]
    temporal = await Client.connect(env("TEMPORAL_ADDRESS"))
    events = Publisher()
    await events.start()
    sweeper = asyncio.create_task(sweep())
    yield
    sweeper.cancel()
    # Runs cut off here stay "running"; the next runtime picks them up when their lease ends.
    for task in list(tasks):
        task.cancel()
    await asyncio.gather(sweeper, *tasks, return_exceptions=True)
    await events.stop()
    await pool.close()
    await redis.aclose()
    await services.close()
    await db.close()


async def ready() -> None:
    await db.ping()
    await redis.ping()


app = create_app("agent-runtime", ready=ready, lifespan=lifespan)


def load_graph(definition: dict[str, Any]) -> Any:
    """Import the pack's graph. Only allow-listed packages load, and only SDK-built graphs run (ORCH-F01)."""
    if "module" not in (definition["pattern"].get("graph") or {}):
        return steps.build(definition).graph.compile(checkpointer=saver)
    module = definition["pattern"]["graph"]["module"]
    if not re.fullmatch(r"[a-z_]+\.[a-z_]+", module) or module.split(".")[0] not in env(
        "AGENT_PACKAGES"
    ).split(","):
        raise PlatformError("INVALID_REQUEST", "graph module is not from an installed pack")
    graph = importlib.import_module(module).build()
    if not isinstance(graph, AgentGraph):
        raise PlatformError("INVALID_REQUEST", "agent graphs must be built with the platform SDK")
    return graph.graph.compile(checkpointer=saver)


async def load_history(run: dict[str, Any]) -> list[dict[str, Any]]:
    async with db.tx(run["org_id"]) as conn:
        rows = await conn.fetch(
            "SELECT role, content FROM messages WHERE session_id=$1 AND trace_id<>$2 AND created_at < $3"
            " ORDER BY created_at DESC, message_id DESC LIMIT $4",
            run["session_id"],
            run["trace_id"],
            run["created_at"],
            HISTORY_MESSAGES,
        )
        return await unseal_rows(conn, reversed(rows), "content")


async def keep_lease(org_id: str, run_id: str) -> None:
    while True:
        await asyncio.sleep(LEASE_S / 3)
        try:
            async with db.tx(org_id) as conn:
                await conn.execute(
                    "UPDATE runs SET lease_until=now() + make_interval(secs => $2) WHERE run_id=$1",
                    run_id,
                    LEASE_S,
                )
        except Exception:
            log.exception("could not extend the lease of %s", run_id)


async def advance(graph: Any, config: Any, start: Any, token: str, wake: str | None) -> dict[str, Any]:
    """Run the graph from the beginning, from an answer, or from wherever a crash left it."""
    if start is not RECOVER:
        return dict(await graph.ainvoke(start, config))
    saved = await graph.aget_state(config)
    if not saved.values and not saved.next:  # crashed before the first checkpoint
        return dict(await graph.ainvoke({}, config))
    if not saved.next:  # the graph had finished; only the answer was not delivered
        return dict(saved.values)
    state = dict(await graph.ainvoke(None, config))
    if waiting := state.get("__interrupt__"):
        if waiting[0].value.get("kind") == "event":
            woken = json.loads(wake) if wake else {}
            here = f"event:{waiting[0].value['event']}:{waiting[0].value['key']}"
            # A run can wait more than once. Only the event of this wait may end it.
            return (
                dict(await graph.ainvoke(Command(resume=woken), config))
                if woken.get("for") == here
                else state
            )
        # The user may have answered just before the crash. They must not be asked twice.
        request_id = waiting[0].value["request_id"]
        approval = await services.call("GET", "APPROVAL", f"/v1/requests/{request_id}", token)
        if approval["status"] != "pending":
            state = dict(await graph.ainvoke(Command(resume=approval["status"]), config))
    return state


async def execute(
    claims: Claims,
    token: str,
    run: dict[str, Any],
    definition: dict[str, Any],
    start: Any,
) -> None:
    history = await load_history(run)
    async with db.tx(claims.org_id) as conn:
        envelope = Envelope.model_validate(await unseal_json(conn, run["envelope"]))
    attempts: list[dict[str, Any]] = json.loads(run["attempts"])
    stream = f"stream:{envelope.org_id}:{envelope.session_id}"

    async def emit(event: str, data: dict[str, Any]) -> None:
        await redis.xadd(stream, {"event": event, "data": json.dumps(data)}, maxlen=1000)
        await redis.expire(stream, 3 * 86400)  # as long as a confirmation may stay open

    async def wait_for(request_id: str) -> None:
        async with db.tx(claims.org_id) as conn:
            await conn.execute(
                "UPDATE runs SET status='waiting', waiting_for=$2, attempts=$3, lease_until=NULL, updated_at=now()"
                " WHERE run_id=$1 AND status='running'",
                run["run_id"],
                request_id,
                json.dumps(attempts),
            )

    async def stream_answer(outcome: str, answer: str, error: str | None) -> None:
        if outcome != "resolved":
            tried = ", ".join(f"{a['tool']} ({a['outcome']})" for a in attempts) or "nothing yet"
            await emit(
                "handoff",
                {"queue": "support", "summary": f"Reason: {error or 'needs a person'}. Tried: {tried}."},
            )
        for word in re.findall(
            r"\S+\s*", answer
        ):  # already screened, so streaming cannot leak unscreened text
            await emit("token", {"text": word})
        await emit("done", {"run_id": run["run_id"], "outcome": outcome, "trace_id": envelope.trace_id})

    async def finish(
        outcome: str, answer: str, error: str | None = None, waiting_for: str | None = None
    ) -> None:
        """Deliver the answer. With waiting_for the run stays open and may deliver one more, later."""
        async with db.tx(claims.org_id) as conn:
            # One transaction, and only from "running": a run is answered exactly once.
            sealed = await seal(conn, claims.org_id, run["subtenant_id"], answer)
            mine = await conn.fetchval(
                "UPDATE runs SET status=$2, outcome=$3, answer=$4, error=$5, attempts=$6, waiting_for=$7,"
                " lease_until=NULL, updated_at=now(), answered_at=coalesce(answered_at, now())"
                " WHERE run_id=$1 AND status='running' RETURNING run_id",
                run["run_id"],
                "waiting" if waiting_for else "failed" if outcome == "failed" else "done",
                outcome,
                sealed,
                error,
                json.dumps(attempts),
                waiting_for,
            )
            if mine is None:
                return
            await conn.execute(
                "INSERT INTO messages (org_id, message_id, session_id, trace_id, role, content) VALUES ($1,$2,$3,$4,'assistant',$5)",
                claims.org_id,
                new_id("msg"),
                envelope.session_id,
                envelope.trace_id,
                sealed,
            )
        later = run["outcome"] is not None  # the user already got an answer to this run
        if later:
            await emit(
                "card", {"card_type": "info", "title": "Text message sent", "body": answer, "citations": []}
            )
        else:
            await stream_answer(outcome, answer, error)
        event = {
            "org_id": claims.org_id,
            "run_id": run["run_id"],
            "trace_id": envelope.trace_id,
            "outcome": outcome,
            "phase": "later" if later else "answer",
            "dry_run": claims.dry_run,
        }
        try:
            await events.publish("interactions.completed", event)
        except Exception:  # the user has their answer; only learning from this run is lost
            log.exception("could not publish the end of %s", run["run_id"])

    ctx = AgentContext(
        claims=claims,
        token=token,
        envelope=envelope,
        run_id=run["run_id"],
        definition=definition,
        history=history,
        attempts=attempts,
        services=services,
        emit=emit,
    )
    config: Any = {"configurable": {"thread_id": f"{claims.org_id}:{run['run_id']}", "ctx": ctx}}
    with (
        request_trace(envelope.trace_id),
        span(
            "invoke_agent",
            definition["metadata"]["name"],
            **{
                "gen_ai.agent.name": definition["metadata"]["name"],
                "agent.version_id": claims.actor,
                "org_id": claims.org_id,
                "run_id": run["run_id"],
                "langfuse.session.id": envelope.session_id,
                "langfuse.trace.name": definition["metadata"]["name"],
                "langfuse.trace.input": envelope.content.text,
            },
        ) as s,
    ):
        lease = asyncio.create_task(keep_lease(claims.org_id, run["run_id"]))
        try:
            if run["recoveries"] > MAX_RECOVERIES:
                raise StopRun("too_many_restarts")
            state = await advance(load_graph(definition), config, start, token, run["wake"])
            if waiting := state.get("__interrupt__"):
                request = waiting[0].value
                if (
                    request.get("kind") == "event" and claims.dry_run
                ):  # nothing will ever happen in the sandbox
                    await finish("escalated" if state.get("escalated") else "resolved", state["answer"])
                    return
                if request.get("kind") == "event":
                    # The wait exists before the run says it is waiting, so a crash in between cannot lose it.
                    hours = float(request["deadline_hours"])
                    await start_wait(
                        temporal,
                        Wait(
                            claims.org_id, run["run_id"], request["event"], request["key"], int(hours * 3600)
                        ),
                    )
                    s.set_attribute("langfuse.trace.output", state["answer"])
                    await finish(
                        "escalated" if state.get("escalated") else "resolved",
                        state["answer"],
                        waiting_for=f"event:{request['event']}:{request['key']}",
                    )
                    return
                await wait_for(request["request_id"])
                await emit(
                    "confirmation_request",
                    request
                    | {
                        "options": [
                            {"id": "approved", "label": "Yes, go ahead"},
                            {"id": "rejected", "label": "Not now"},
                        ]
                    },
                )
                return
            s.set_attribute("langfuse.trace.output", state["answer"])
            if not state["answer"].strip():
                raise StopRun("empty_answer")
            outcome = state.get("outcome") or ("escalated" if state.get("escalated") else "resolved")
            if outcome == "resolved" and needs_person(attempts):
                handed = (
                    "Part of our service is switched off right now, so I've passed this to our support team."
                )
                await finish("escalated", f"{state['answer'].rstrip()}\n\n{handed}", "tool_switched_off")
                return
            await finish(outcome, state["answer"])
        except StopRun as stop:
            s.set_attribute("run.stopped", stop.reason)
            await finish("escalated", stop.user_message, stop.reason)
        except Exception as exc:
            log.exception("run %s failed", run["run_id"])
            s.record_exception(exc)
            await finish(
                "failed",
                "Something went wrong on our side. I'm passing this to our support team.",
                type(exc).__name__,
            )
        finally:
            lease.cancel()


def launch(*args: Any) -> None:
    task = asyncio.create_task(execute(*args))
    tasks.add(task)
    task.add_done_callback(tasks.discard)


async def recover(org_id: str, run_id: str) -> None:
    async with db.tx(org_id) as conn:
        # Taking the lease in the same statement means only one runtime continues the run.
        row = await conn.fetchrow(
            "UPDATE runs SET lease_until=now() + make_interval(secs => $2), recoveries=recoveries+1, updated_at=now()"
            " WHERE run_id=$1 AND status='running' AND lease_until < now() RETURNING *",
            run_id,
            LEASE_S,
        )
    if row is None:
        return
    log.warning("continuing run %s after its runtime stopped", run_id)
    try:
        token = await services.renew_run_token(org_id, run_id)
    except PlatformError as exc:
        if exc.code != "FORBIDDEN":
            raise  # identity is down: the lease ends and the next sweep tries again
        async with db.tx(org_id) as conn:
            await conn.execute(
                "UPDATE runs SET status='failed', outcome='failed', error='access_ended', updated_at=now() WHERE run_id=$1",
                run_id,
            )
        return
    claims = verify(token, env("JWT_PUBLIC_KEY"))
    version = await services.call("GET", "REGISTRY", f"/v1/versions/{claims.actor}", token)
    launch(claims, token, dict(row), version["definition"], RECOVER)


async def sweep() -> None:
    while True:
        try:
            for org_id, run_id in await db.stale_runs():
                await recover(org_id, run_id)
        except Exception:
            log.exception("recovery sweep failed")
        await asyncio.sleep(LEASE_S / 3)


def agent(claims: Annotated[Claims, Depends(require_claims)]) -> Claims:
    if not claims.actor:
        raise PlatformError("FORBIDDEN", "a delegated agent token is required")
    return claims


Agent = Annotated[Claims, Depends(agent)]
Auth = Annotated[str, Header()]


class StartRun(BaseModel):
    envelope: Envelope


@app.post("/v1/runs", status_code=202)
async def start_run(body: StartRun, claims: Agent, authorization: Auth) -> dict[str, str]:
    e, token = body.envelope, authorization.split(" ", 1)[1]
    if (e.org_id, e.subtenant_id, e.actor.user_id) != (claims.org_id, claims.subtenant_id, claims.sub):
        raise PlatformError("FORBIDDEN", "the envelope does not match the token")
    version = await services.call("GET", "REGISTRY", f"/v1/versions/{claims.actor}", token)
    if version["name"] != e.target_agent:
        raise PlatformError("FORBIDDEN", "the token is for a different agent")
    async with db.tx(claims.org_id) as conn:
        await owned_session(
            conn, e.session_id, claims.sub, claims.subtenant_id
        )  # its history is about to be read
        run = dict(
            await conn.fetchrow(
                "INSERT INTO runs (org_id, run_id, session_id, subtenant_id, user_id, version_id, trace_id, envelope, lease_until, dry_run, tool_limits)"
                " VALUES ($1,$2,$3,$4,$5,$6,$7,$8, now() + make_interval(secs => $9), $10, $11) RETURNING *",
                claims.org_id,
                new_id("run"),
                e.session_id,
                e.subtenant_id,
                claims.sub,
                claims.actor,
                e.trace_id,
                await seal_json(conn, claims.org_id, e.subtenant_id, e.model_dump(mode="json")),
                LEASE_S,
                claims.dry_run,
                claims.limits,
            )
        )
    launch(claims, token, run, version["definition"], {})
    return {"run_id": run["run_id"]}


class ResumeRun(BaseModel):
    request_id: str


@app.post("/v1/runs:resume", status_code=202)
async def resume_run(body: ResumeRun, claims: Agent, authorization: Auth) -> dict[str, str]:
    token = authorization.split(" ", 1)[1]
    approval = await services.call("GET", "APPROVAL", f"/v1/requests/{body.request_id}", token)
    if approval["status"] == "pending":
        raise PlatformError("FORBIDDEN", "this confirmation has not been answered")
    async with db.tx(claims.org_id) as conn:
        # Claiming the run here means two resume calls cannot both continue it.
        run = await conn.fetchrow(
            "UPDATE runs SET status='running', waiting_for=NULL, lease_until=now() + make_interval(secs => $5), updated_at=now() WHERE waiting_for=$1 AND status='waiting'"
            " AND user_id=$2 AND version_id=$3 AND subtenant_id IS NOT DISTINCT FROM $4 RETURNING *",
            body.request_id,
            claims.sub,
            claims.actor,
            claims.subtenant_id,
            LEASE_S,
        )
    if run is None:
        raise PlatformError("NOT_FOUND", "no run is waiting for this confirmation")
    version = await services.call("GET", "REGISTRY", f"/v1/versions/{claims.actor}", token)
    launch(claims, token, dict(run), version["definition"], Command(resume=approval["status"]))
    return {"run_id": run["run_id"]}


class Wake(BaseModel):
    org_id: str
    run_id: str
    outcome: Literal["arrived", "timed_out"]
    data: dict[str, Any] = {}


@app.post("/v1/runs:wake", status_code=202)
async def wake_run(body: Wake, x_service_key: Annotated[str, Header()]) -> dict[str, str]:
    """A long wait ended. Only workflow-worker calls this. Repeating it is harmless."""
    if not hmac.compare_digest(x_service_key.encode(), env("WORKER_KEY").encode()):
        raise PlatformError("UNAUTHENTICATED", "invalid service key")
    async with db.tx(body.org_id) as conn:
        row = await conn.fetchrow(
            "UPDATE runs SET status='running', waiting_for=NULL, wake=$2::jsonb || jsonb_build_object('for', waiting_for), lease_until=now() + make_interval(secs => $3), updated_at=now()"
            " WHERE run_id=$1 AND status='waiting' AND waiting_for LIKE 'event:%' RETURNING *",
            body.run_id,
            json.dumps({"outcome": body.outcome, "data": body.data}),
            LEASE_S,
        )
        if row is None:
            woken = await conn.fetchval("SELECT wake IS NOT NULL FROM runs WHERE run_id=$1", body.run_id)
            if woken:
                return {"run_id": body.run_id}
            raise PlatformError("NOT_FOUND", "this run is not waiting for an event yet")
    try:
        token = await services.renew_run_token(body.org_id, body.run_id)
        claims = verify(token, env("JWT_PUBLIC_KEY"))
        version = await services.call("GET", "REGISTRY", f"/v1/versions/{claims.actor}", token)
    except PlatformError:
        log.exception("woke %s but could not start it; the recovery sweep will", body.run_id)
        return {"run_id": body.run_id}
    launch(claims, token, dict(row), version["definition"], Command(resume=json.loads(row["wake"])))
    return {"run_id": body.run_id}


@app.get("/v1/runs/{run_id}")
async def get_run(run_id: str, claims: Annotated[Claims, Depends(require_claims)]) -> dict[str, Any]:
    async with db.tx(claims.org_id) as conn:
        row = await conn.fetchrow(
            "SELECT run_id, session_id, version_id, trace_id, status, waiting_for, outcome, answer, error, attempts FROM runs"
            " WHERE run_id=$1 AND user_id=$2 AND subtenant_id IS NOT DISTINCT FROM $3",
            run_id,
            claims.sub,
            claims.subtenant_id,
        )
        if row is None:
            raise PlatformError("NOT_FOUND", "no such run")
        [out] = await unseal_rows(conn, [row], "answer")
    return out | {"attempts": json.loads(row["attempts"])}
