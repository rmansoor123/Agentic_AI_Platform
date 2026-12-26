"""Waits for one event or a deadline, whichever comes first, then wakes the run. Survives restarts of every service."""

import asyncio
from datetime import timedelta
from typing import Any

from temporalio import workflow
from temporalio.common import RetryPolicy

with workflow.unsafe.imports_passed_through():
    from common.waits import Wait


@workflow.defn(name="AwaitEvent")
class AwaitEvent:
    def __init__(self) -> None:
        self._data: dict[str, Any] | None = None
        self._runs: list[str] = []

    @workflow.signal
    def arrived(self, data: dict[str, Any]) -> None:
        self._data = self._data or data

    @workflow.signal
    def join(self, run_id: str) -> None:
        if run_id not in self._runs:
            self._runs.append(run_id)

    @workflow.run
    async def run(self, wait: Wait) -> str:
        self.join(wait.run_id)
        outcome = "arrived"
        try:
            await workflow.wait_condition(
                lambda: self._data is not None, timeout=timedelta(seconds=wait.deadline_s)
            )
        except asyncio.TimeoutError:  # noqa: UP041 - Temporal's documented form
            outcome = "timed_out"
        # The runtime may be down when this fires, so keep trying for days.
        woken = 0
        while woken < len(self._runs):  # another run may join while these are being woken
            batch, woken = self._runs[woken:], len(self._runs)
            await asyncio.gather(
                *(self._wake(wait.org_id, run, outcome) for run in batch), return_exceptions=True
            )
        return outcome

    async def _wake(self, org_id: str, run_id: str, outcome: str) -> None:
        await workflow.execute_activity(
            "wake_run",
            args=[org_id, run_id, outcome, self._data or {}],
            start_to_close_timeout=timedelta(seconds=20),
            retry_policy=RetryPolicy(maximum_interval=timedelta(minutes=1)),
            schedule_to_close_timeout=timedelta(days=3),
        )


@workflow.defn(name="StartAgents")
class StartAgents:
    """One business event, or one tick of a schedule: starts every agent that asked for it, some of them later, such as
    an hour before a meeting (ORCH-F09). Its ID names the event, so an event delivered twice starts nothing twice."""

    @workflow.run
    async def run(self, event: dict[str, Any]) -> list[str]:
        retry = RetryPolicy(maximum_interval=timedelta(minutes=1))
        found: list[dict[str, Any]] = await workflow.execute_activity(
            "agents_for", event, start_to_close_timeout=timedelta(seconds=20),
            schedule_to_close_timeout=timedelta(hours=12), retry_policy=retry,
        )  # fmt: skip
        late = [] if event.get("agent") else [self._late(event, retry)]
        await asyncio.gather(*(self._start(event, f, retry) for f in found), *late)
        return [f["agent"] for f in found]

    async def _late(self, event: dict[str, Any], retry: RetryPolicy) -> None:
        """A very fresh event may beat the run that is about to wait for it, so it is delivered twice more."""
        for pause in (2, 10):
            await asyncio.sleep(pause)
            await workflow.execute_activity(
                "deliver_again", event, start_to_close_timeout=timedelta(seconds=10),
                schedule_to_close_timeout=timedelta(hours=12), retry_policy=retry,
            )  # fmt: skip

    async def _start(self, event: dict[str, Any], agent: dict[str, Any], retry: RetryPolicy) -> None:
        due = (event.get("occurs_at") or event["occurred_at"]) + agent["offset_minutes"] * 60
        if (wait := due - workflow.now().timestamp()) > 0:
            await asyncio.sleep(wait)
        await workflow.execute_activity(
            "start_agent", args=[event, agent["agent"], workflow.info().workflow_id],
            start_to_close_timeout=timedelta(seconds=30), schedule_to_close_timeout=timedelta(hours=12), retry_policy=retry,
        )  # fmt: skip


@workflow.defn(name="DailyJob")
class DailyJob:
    """Asks one service to do its daily work. If that service is down, Temporal keeps trying for hours."""

    @workflow.run
    async def run(self, name: str) -> dict[str, int]:
        done: dict[str, int] = await workflow.execute_activity(
            "daily_job",
            name,
            start_to_close_timeout=timedelta(minutes=30),
            retry_policy=RetryPolicy(maximum_interval=timedelta(minutes=10)),
            schedule_to_close_timeout=timedelta(hours=12),
        )
        return done
