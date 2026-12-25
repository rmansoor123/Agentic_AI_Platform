"""Runs agent graphs. State is checkpointed (encrypted) in Postgres; progress goes out on a Redis stream."""

import asyncio
import importlib
import json
import logging
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any

from common.auth import Claims, require_claims
from common.clients import Services
from common.config import env
from common.errors import PlatformError
from common.ids import new_id
from common.service import create_app
from common.tenancy import TenantDB
from fastapi import Depends, FastAPI, Header
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.encrypted import EncryptedSerializer
from langgraph.types import Command
from platform_sdk.agent import AgentContext, AgentGraph, StopRun
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel
from redis.asyncio import Redis
from schemas.envelope import Envelope
from telemetry.setup import request_trace, span

log = logging.getLogger("agent-runtime")
db: TenantDB
services: Services
redis: Redis
saver: AsyncPostgresSaver
tasks: set[asyncio.Task[None]] = set()


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    global db, services, redis, saver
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
    yield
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
    module = definition["pattern"]["graph"].get("module", "")
    if not re.fullmatch(r"[a-z_]+\.[a-z_]+", module) or module.split(".")[0] not in env(
        "AGENT_PACKAGES"
    ).split(","):
        raise PlatformError("INVALID_REQUEST", "graph module is not from an installed pack")
    graph = importlib.import_module(module).build()
    if not isinstance(graph, AgentGraph):
        raise PlatformError("INVALID_REQUEST", "agent graphs must be built with the platform SDK")
    return graph.graph.compile(checkpointer=saver)


async def execute(
    claims: Claims,
    token: str,
    run: dict[str, Any],
    definition: dict[str, Any],
    history: list[dict[str, Any]],
    start: Any,
) -> None:
    envelope = Envelope.model_validate_json(run["envelope"])
    attempts: list[dict[str, Any]] = json.loads(run["attempts"])
    stream = f"stream:{envelope.org_id}:{envelope.session_id}"

    async def emit(event: str, data: dict[str, Any]) -> None:
        await redis.xadd(stream, {"event": event, "data": json.dumps(data)}, maxlen=1000)
        await redis.expire(stream, 86400)

    async def save(**fields: Any) -> None:
        columns = ", ".join(f"{name} = ${i}" for i, name in enumerate(fields, 3))
        async with db.tx(claims.org_id) as conn:
            await conn.execute(
                f"UPDATE runs SET attempts=$2, updated_at=now(), {columns} WHERE run_id=$1",  # noqa: S608
                run["run_id"],
                json.dumps(attempts),
                *fields.values(),
            )

    async def finish(outcome: str, answer: str, error: str | None = None) -> None:
        async with db.tx(claims.org_id) as conn:
            await conn.execute(
                "INSERT INTO messages (org_id, message_id, session_id, trace_id, role, content) VALUES ($1,$2,$3,$4,'assistant',$5)",
                claims.org_id,
                new_id("msg"),
                envelope.session_id,
                envelope.trace_id,
                answer,
            )
        await save(
            status="failed" if outcome == "failed" else "done",
            outcome=outcome,
            answer=answer,
            error=error,
            waiting_for=None,
        )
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
        try:
            state = await load_graph(definition).ainvoke(start, config)
            if waiting := state.get("__interrupt__"):
                request = waiting[0].value
                await save(status="waiting", waiting_for=request["request_id"])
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
            await finish("escalated" if state.get("escalated") else "resolved", state["answer"])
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


def launch(*args: Any) -> None:
    task = asyncio.create_task(execute(*args))
    tasks.add(task)
    task.add_done_callback(tasks.discard)


def agent(claims: Annotated[Claims, Depends(require_claims)]) -> Claims:
    if not claims.actor:
        raise PlatformError("FORBIDDEN", "a delegated agent token is required")
    return claims


Agent = Annotated[Claims, Depends(agent)]
Auth = Annotated[str, Header()]


class StartRun(BaseModel):
    envelope: Envelope
    history: list[dict[str, Any]] = []


@app.post("/v1/runs", status_code=202)
async def start_run(body: StartRun, claims: Agent, authorization: Auth) -> dict[str, str]:
    e, token = body.envelope, authorization.split(" ", 1)[1]
    if (e.org_id, e.subtenant_id, e.actor.user_id) != (claims.org_id, claims.subtenant_id, claims.sub):
        raise PlatformError("FORBIDDEN", "the envelope does not match the token")
    version = await services.call("GET", "REGISTRY", f"/v1/versions/{claims.actor}", token)
    if version["name"] != e.target_agent:
        raise PlatformError("FORBIDDEN", "the token is for a different agent")
    async with db.tx(claims.org_id) as conn:
        run = dict(
            await conn.fetchrow(
                "INSERT INTO runs (org_id, run_id, session_id, subtenant_id, user_id, version_id, trace_id, envelope)"
                " VALUES ($1,$2,$3,$4,$5,$6,$7,$8) RETURNING *",
                claims.org_id,
                new_id("run"),
                e.session_id,
                e.subtenant_id,
                claims.sub,
                claims.actor,
                e.trace_id,
                e.model_dump_json(),
            )
        )
    launch(claims, token, run, version["definition"], body.history, {})
    return {"run_id": run["run_id"]}


class ResumeRun(BaseModel):
    request_id: str
    history: list[dict[str, Any]] = []


@app.post("/v1/runs:resume", status_code=202)
async def resume_run(body: ResumeRun, claims: Agent, authorization: Auth) -> dict[str, str]:
    token = authorization.split(" ", 1)[1]
    approval = await services.call("GET", "APPROVAL", f"/v1/requests/{body.request_id}", token)
    if approval["status"] == "pending":
        raise PlatformError("FORBIDDEN", "this confirmation has not been answered")
    async with db.tx(claims.org_id) as conn:
        # Claiming the run here means two resume calls cannot both continue it.
        run = await conn.fetchrow(
            "UPDATE runs SET status='running', waiting_for=NULL, updated_at=now() WHERE waiting_for=$1 AND status='waiting'"
            " AND user_id=$2 AND version_id=$3 AND subtenant_id IS NOT DISTINCT FROM $4 RETURNING *",
            body.request_id,
            claims.sub,
            claims.actor,
            claims.subtenant_id,
        )
    if run is None:
        raise PlatformError("NOT_FOUND", "no run is waiting for this confirmation")
    version = await services.call("GET", "REGISTRY", f"/v1/versions/{claims.actor}", token)
    launch(claims, token, dict(run), version["definition"], body.history, Command(resume=approval["status"]))
    return {"run_id": run["run_id"]}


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
    return dict(row) | {"attempts": json.loads(row["attempts"])}
