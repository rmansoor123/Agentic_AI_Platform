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

    @workflow.signal
    def arrived(self, data: dict[str, Any]) -> None:
        self._data = self._data or data

    @workflow.run
    async def run(self, wait: Wait) -> str:
        outcome = "arrived"
        try:
            await workflow.wait_condition(
                lambda: self._data is not None, timeout=timedelta(seconds=wait.deadline_s)
            )
        except asyncio.TimeoutError:  # noqa: UP041 - Temporal's documented form
            outcome = "timed_out"
        # The runtime may be down when this fires, so keep trying for days.
        await workflow.execute_activity(
            "wake_run",
            args=[wait.org_id, wait.run_id, outcome, self._data or {}],
            start_to_close_timeout=timedelta(seconds=20),
            retry_policy=RetryPolicy(maximum_interval=timedelta(minutes=1)),
            schedule_to_close_timeout=timedelta(days=3),
        )
        return outcome
