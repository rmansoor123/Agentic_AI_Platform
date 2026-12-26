"""Runs the durable waits and passes business events to whichever run is waiting for them."""

import asyncio
import hashlib
import logging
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
from temporalio.common import WorkflowIDReusePolicy
from temporalio.exceptions import ApplicationError, WorkflowAlreadyStartedError
from temporalio.service import RPCError, RPCStatusCode
from temporalio.worker import Worker

from workflow_worker.workflows import AwaitEvent, DailyJob, StartAgents

log = logging.getLogger("workflow-worker")
temporal: Client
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


async def channel(path: str, body: dict[str, Any]) -> Any:
    async with httpx.AsyncClient(timeout=25) as http:
        r = await http.post(
            env("CHANNEL_URL") + path, json=body, headers={"X-Service-Key": env("SERVICE_KEY")}
        )
    if r.status_code in (403, 404, 422):  # asking again would not change the answer
        raise ApplicationError(r.text[:300], non_retryable=True)
    r.raise_for_status()
    return r.json()


@activity.defn
async def agents_for(event: dict[str, Any]) -> list[dict[str, Any]]:
    if event.get("agent"):  # a schedule names its agent
        return [{"agent": event["agent"], "offset_minutes": 0}]
    found: list[dict[str, Any]] = await channel("/v1/triggers:match", event)
    return found


@activity.defn
async def start_agent(event: dict[str, Any], agent: str, trigger_id: str) -> None:
    await channel("/v1/triggers:start", {"event": event, "agent": agent, "trigger_id": trigger_id})


async def sync_schedules() -> None:
    """Temporal's schedules follow the definitions in service. Checked every minute, so a new version needs no restart."""
    known: set[str] = set()
    async for s in await temporal.list_schedules():
        if s.id.startswith("agent:"):
            known.add(s.id)
    while True:
        try:
            wanted = {}
            for a in await channel("/v1/triggers:schedules", {}):
                digest = hashlib.sha256(a["cron"].encode()).hexdigest()[:10]
                wanted[f"agent:{a['org_id']}:{a['agent']}:{digest}"] = a
            for gone in known - wanted.keys():
                await temporal.get_schedule_handle(gone).delete()
                known.discard(gone)
            for new in wanted.keys() - known:
                a = wanted[new]
                event = {
                    "org_id": a["org_id"],
                    "agent": a["agent"],
                    "name": "schedule",
                    "key": a["cron"],
                    "occurred_at": 0,
                }
                try:
                    await temporal.create_schedule(
                        new,
                        Schedule(
                            action=ScheduleActionStartWorkflow(
                                StartAgents.run, event, id=new, task_queue=QUEUE
                            ),
                            spec=ScheduleSpec(cron_expressions=[a["cron"]]),
                            policy=SchedulePolicy(catchup_window=timedelta(minutes=10)),
                        ),
                    )
                except ScheduleAlreadyRunningError:
                    pass
                known.add(new)
        except Exception:
            log.exception("could not bring the agents' schedules up to date")
        await asyncio.sleep(60)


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


async def deliver(event: dict[str, Any]) -> None:
    """To the run that waits for it. Usually nobody does. Repeating it is harmless: a wait keeps the first arrival."""
    try:
        await handle(temporal, event["org_id"], event["name"], event["key"]).signal(
            "arrived", event.get("data", {})
        )
    except RPCError as exc:
        if exc.status != RPCStatusCode.NOT_FOUND:
            raise


@activity.defn
async def deliver_again(event: dict[str, Any]) -> None:
    await deliver(event)


async def on_event(event: dict[str, Any]) -> None:
    once = event.get("event_id") or f"{event['name']}:{event['key']}:{event['occurred_at']}"
    try:
        await temporal.start_workflow(
            StartAgents.run, event, id=f"trigger:{event['org_id']}:{once}", task_queue=QUEUE,
            id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
        )  # fmt: skip
    except WorkflowAlreadyStartedError:
        pass
    await deliver(event)


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    global temporal
    temporal = await Client.connect(env("TEMPORAL_ADDRESS"))
    async with Worker(
        temporal,
        task_queue=QUEUE,
        workflows=[AwaitEvent, DailyJob, StartAgents],
        activities=[wake_run, daily_job, agents_for, start_agent, deliver_again],
    ):
        await schedule_jobs()
        running = [
            asyncio.create_task(consume("domain.events", "workflow-worker", on_event)),
            asyncio.create_task(sync_schedules()),
        ]
        yield
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)


async def ready() -> None:
    await temporal.service_client.check_health()


app = create_app("workflow-worker", ready=ready, lifespan=lifespan)
