"""Runs the durable waits and passes business events to whichever run is waiting for them."""

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any

import httpx
from common.config import env
from common.events import consume
from common.service import create_app
from common.waits import QUEUE, handle
from fastapi import FastAPI
from temporalio import activity
from temporalio.client import (
    Client,
    Schedule,
    ScheduleActionStartWorkflow,
    ScheduleAlreadyRunningError,
    ScheduleCalendarSpec,
    SchedulePolicy,
    ScheduleRange,
    ScheduleSpec,
    ScheduleUpdate,
)
from temporalio.service import RPCError, RPCStatusCode
from temporalio.worker import Worker

from workflow_worker.workflows import AwaitEvent, DailyJob

temporal: Client
SETTLE_S = 10
# Name: the service that does it, and when (UTC). Retention runs after the export, so nothing is lost in between.
JOBS = {"online-evals": ("EVAL", 2), "export": ("FINOPS", 3), "retention": ("FINOPS", 4)}


@activity.defn
async def wake_run(org_id: str, run_id: str, outcome: str, data: dict[str, Any]) -> None:
    async with httpx.AsyncClient(timeout=15) as http:
        r = await http.post(
            env("RUNTIME_URL") + "/v1/runs:wake",
            json={"org_id": org_id, "run_id": run_id, "outcome": outcome, "data": data},
            headers={"X-Service-Key": env("SERVICE_KEY")},
        )
    r.raise_for_status()  # Temporal retries


@activity.defn
async def daily_job(name: str) -> dict[str, int]:
    service, _ = JOBS[name]
    async with httpx.AsyncClient(timeout=1700) as http:
        r = await http.post(
            f"{env(service + '_URL')}/v1/jobs/{name}", headers={"X-Service-Key": env("SERVICE_KEY")}
        )
    r.raise_for_status()
    done: dict[str, int] = r.json()
    return done


async def schedule_jobs() -> None:
    """One Temporal schedule per job. A missed night is made up for when the platform is back."""
    for name, (_, hour) in JOBS.items():
        schedule = Schedule(
            action=ScheduleActionStartWorkflow(DailyJob.run, name, id=f"daily-{name}", task_queue=QUEUE),
            spec=ScheduleSpec(calendars=[ScheduleCalendarSpec(hour=[ScheduleRange(hour)])]),
            policy=SchedulePolicy(catchup_window=timedelta(days=2)),
        )
        handle_ = temporal.get_schedule_handle(f"daily-{name}")
        try:
            await temporal.create_schedule(f"daily-{name}", schedule)
        except ScheduleAlreadyRunningError:
            await handle_.update(lambda _, s=schedule: ScheduleUpdate(schedule=s))  # type: ignore[misc]


async def on_event(event: dict[str, Any]) -> None:
    try:
        await handle(temporal, event["org_id"], event["name"], event["key"]).signal(
            "arrived", event.get("data", {})
        )
    except RPCError as exc:
        if exc.status != RPCStatusCode.NOT_FOUND:
            raise
        # Usually nobody is waiting. A very fresh event may just have beaten its run to it, so try again.
        if time.time() - event["occurred_at"] < SETTLE_S:
            raise


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    global temporal
    temporal = await Client.connect(env("TEMPORAL_ADDRESS"))
    async with Worker(
        temporal, task_queue=QUEUE, workflows=[AwaitEvent, DailyJob], activities=[wake_run, daily_job]
    ):
        await schedule_jobs()
        consumer = asyncio.create_task(consume("domain.events", "workflow-worker", on_event))
        yield
        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)


async def ready() -> None:
    await temporal.service_client.check_health()


app = create_app("workflow-worker", ready=ready, lifespan=lifespan)
