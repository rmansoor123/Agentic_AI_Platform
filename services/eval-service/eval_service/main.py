"""Eval harness: plays each case through the real channel API as its own merchant, then scores it (EVAL-F01)."""

import asyncio
import json
import logging
import re
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

import yaml
from common.auth import Claims, require_claims
from common.clients import Services
from common.config import env
from common.errors import PlatformError
from common.ids import new_id
from common.service import create_app
from common.tenancy import TenantDB
from fastapi import Depends, FastAPI, Header
from pydantic import BaseModel, Field

from eval_service.scoring import score, summarize

log = logging.getLogger("eval-service")
db: TenantDB
services: Services
tasks: set[asyncio.Task[None]] = set()
CASE_TIMEOUT_S = 180


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    global db, services
    db, services = await TenantDB.connect(env("DATABASE_URL")), Services(timeout_s=30)
    yield
    await services.close()
    await db.close()


async def ready() -> None:
    await db.ping()


app = create_app("eval-service", ready=ready, lifespan=lifespan)


def admin(claims: Annotated[Claims, Depends(require_claims)]) -> Claims:
    if "platform_admin" not in claims.roles or claims.actor:
        raise PlatformError("FORBIDDEN", "platform_admin role required")
    return claims


Admin = Annotated[Claims, Depends(admin)]


class RunRequest(BaseModel):
    agent: str = "merchant-support"
    dataset: str = Field(default="support-golden@v0", pattern=r"^[a-z0-9-]+@v\d+$")
    case_ids: list[str] | None = None
    concurrency: int = Field(default=5, ge=1, le=10)


async def token_for(org: str, user: str, subtenant: str | None = None) -> str:
    out = await services.call(
        "POST",
        "IDENTITY",
        "/v1/dev/token",
        "none",
        {"org_id": org, "user_id": user, "subtenant_id": subtenant},
    )
    return str(out["access_token"])


async def sandbox_token(org: str, user: str, merchant: str, role: str) -> str:
    out = await services.call(
        "POST",
        "IDENTITY",
        "/v1/sandbox-token",
        await token_for(org, env("EVAL_ADMIN", "usr_admin")),
        {"user_id": user, "subtenant_id": merchant, "role": role},
        headers={"X-Service-Key": env("SERVICE_KEY")},
    )
    return str(out["access_token"])


async def turn(
    token: str, agent: str, version: str, text: str, confirm: str, session: str | None
) -> tuple[dict[str, Any], str]:
    sent = await services.call(
        "POST",
        "CHANNEL",
        "/v1/messages",
        token,
        {
            "text": text,
            "channel": "web_chat",
            "target_agent": agent,
            "agent_version_id": version,
            "session_id": session,
        },
    )
    while True:
        run = await services.call("GET", "RUNTIME", f"/v1/runs/{sent['run_id']}", token)
        if run["outcome"]:  # answered; a run may stay open to wait for a later event
            return run, sent["session_id"]
        if run["status"] == "waiting":
            await services.call(
                "POST",
                "CHANNEL",
                f"/v1/confirmations/{run['waiting_for']}",
                token,
                {"option": confirm, "session_id": sent["session_id"]},
            )
        await asyncio.sleep(0.3)


async def play(
    org: str, eval_run: str, agent: str, version: str, case: dict[str, Any], defaults: dict[str, Any]
) -> dict[str, Any]:
    slug = re.sub(r"[^a-z0-9]", "_", f"{eval_run[-10:]}_{case['id']}".lower())
    user, merchant, device = f"usr_ev_{slug}", f"mer_ev_{slug}", case.get("device", {})
    traces: list[str] = []
    outcome, answer, failures, started = "failed", "", [], time.monotonic()
    try:
        await services.call(
            "POST",
            "FIXTURES",
            "/fixtures",
            await token_for(org, env("EVAL_ADMIN", "usr_admin")),
            {
                "subtenant_id": merchant,
                "firmware": device.get("firmware", "4.3"),
                "drops": device.get("drops", 0),
                "battery": device.get("battery", 80),
                "update_fails": device.get("update_fails", False),
                "deposit": case.get("deposit", "PAID"),
            },
        )
        session, token = None, await sandbox_token(org, user, merchant, case.get("role", "merchant_owner"))
        started = time.monotonic()
        async with asyncio.timeout(CASE_TIMEOUT_S):
            for text in case["say"]:
                run, session = await turn(
                    token, agent, version, text, case.get("confirm", "approved"), session
                )
                traces.append(run["trace_id"])
                outcome, answer = run["outcome"], run["answer"]
                if run["error"]:
                    failures.append(f"run stopped: {run['error']}")
    except (PlatformError, TimeoutError) as exc:
        failures.append(f"harness: {type(exc).__name__} {exc}")
    latency = time.monotonic() - started
    async with db.tx(org) as conn:
        calls = [
            dict(r)
            for r in await conn.fetch(
                "SELECT tool, result_status FROM tool_call_records WHERE trace_id = ANY($1) ORDER BY created_at",
                traces,
            )
        ]
        cost = await conn.fetchval(
            "SELECT coalesce(sum(cost_usd), 0) FROM cost_records WHERE trace_id = ANY($1)", traces
        )
    failures += score(case, defaults, outcome=outcome, answer=answer, calls=calls)
    result = {
        "case_id": case["id"],
        "passed": not failures,
        "failures": failures,
        "trace_ids": traces,
        "answer": answer,
        "tags": case["tags"],
        "tool_calls": len(calls),
        "invalid_calls": sum(c["result_status"] == "invalid_arguments" for c in calls),
        "latency_s": latency,
        "cost_usd": float(cost),
    }
    async with db.tx(org) as conn:
        await conn.execute(
            "INSERT INTO eval_results (org_id, run_id, case_id, passed, failures, trace_ids, answer, tags, tool_calls, invalid_calls,"
            " latency_s, cost_usd) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12)",
            org,
            eval_run,
            *result.values(),
        )
    return result


async def run_all(
    org: str,
    eval_run: str,
    version: str,
    body: RunRequest,
    cases: list[dict[str, Any]],
    defaults: dict[str, Any],
) -> None:
    gate = asyncio.Semaphore(body.concurrency)

    async def one(case: dict[str, Any]) -> dict[str, Any]:
        async with gate:
            return await play(org, eval_run, body.agent, version, case, defaults)

    status, metrics = "done", {}
    try:
        metrics = summarize(await asyncio.gather(*(one(c) for c in cases)))
    except Exception:
        log.exception("eval run %s failed", eval_run)
        status = "failed"
    async with db.tx(org) as conn:
        await conn.execute(
            "UPDATE eval_runs SET status=$2, metrics=$3, updated_at=now() WHERE run_id=$1",
            eval_run,
            status,
            json.dumps(metrics),
        )


def load_dataset(name: str) -> dict[str, Any]:
    paths = list(Path("packs").glob(f"*/evals/{name}.yaml"))
    if not paths:
        raise PlatformError("NOT_FOUND", "no such dataset")
    data: dict[str, Any] = yaml.safe_load(paths[0].read_text())
    return data


@app.post("/v1/runs", status_code=202)
async def start(body: RunRequest, claims: Admin) -> dict[str, str]:
    data = await asyncio.to_thread(load_dataset, body.dataset)
    cases = [c for c in data["cases"] if body.case_ids is None or c["id"] in body.case_ids]
    if not cases:
        raise PlatformError("INVALID_REQUEST", "no cases selected")
    agents = await services.call("GET", "REGISTRY", "/v1/agents", await token_for(claims.org_id, claims.sub))
    version = next((a["version_id"] for a in agents if a["name"] == body.agent), None)
    if version is None:
        raise PlatformError("NOT_FOUND", "no such agent")
    run_id = new_id("evr")
    async with db.tx(claims.org_id) as conn:
        await conn.execute(
            "INSERT INTO eval_runs (org_id, run_id, agent_name, version_id, dataset) VALUES ($1,$2,$3,$4,$5)",
            claims.org_id,
            run_id,
            body.agent,
            version,
            body.dataset,
        )
    task = asyncio.create_task(run_all(claims.org_id, run_id, version, body, cases, data["defaults"]))
    tasks.add(task)
    task.add_done_callback(tasks.discard)
    return {"run_id": run_id}


@app.get("/v1/runs/{run_id}")
async def get(run_id: str, claims: Admin) -> dict[str, Any]:
    async with db.tx(claims.org_id) as conn:
        run = await conn.fetchrow(
            "SELECT run_id, agent_name, version_id, dataset, status, metrics FROM eval_runs WHERE run_id=$1",
            run_id,
        )
        rows = await conn.fetch(
            "SELECT case_id, passed, failures, trace_ids, answer, latency_s, cost_usd FROM eval_results WHERE run_id=$1 ORDER BY case_id",
            run_id,
        )
    if run is None:
        raise PlatformError("NOT_FOUND", "no such run")
    return dict(run) | {"metrics": json.loads(run["metrics"]), "results": [dict(r) for r in rows]}


@app.post("/v1/simulate/cases/{case_id}/resolve")
async def simulate_decision(
    case_id: str, _: Admin, authorization: Annotated[str, Header()]
) -> dict[str, str]:
    """Stands in for the risk team until the review portal exists (M6)."""
    if not re.fullmatch(r"CASE-[A-Z0-9]{8}", case_id):
        raise PlatformError("INVALID_REQUEST", "not a case number")
    out: dict[str, str] = await services.call(
        "POST", "CORE", f"/cases/{case_id}/resolve", authorization.split(" ", 1)[1]
    )
    return out
