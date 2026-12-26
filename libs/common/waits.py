"""Durable waits (ORCH-F04). Temporal keeps the timer and the wait; Postgres keeps the run."""

from dataclasses import dataclass
from typing import Any

from temporalio.client import Client, WorkflowHandle

QUEUE = "waits"


@dataclass
class Wait:
    org_id: str
    run_id: str
    event: str
    key: str
    deadline_s: int


def wait_id(org_id: str, event: str, key: str) -> str:
    return f"wait:{org_id}:{event}:{key}"


async def start_wait(client: Client, wait: Wait) -> None:
    """Safe to repeat. One wait per event, which any number of runs can join; the first one sets the deadline."""
    await client.start_workflow(
        "AwaitEvent",
        wait,
        id=wait_id(wait.org_id, wait.event, wait.key),
        task_queue=QUEUE,
        start_signal="join",
        start_signal_args=[wait.run_id],
    )


def handle(client: Client, org_id: str, event: str, key: str) -> "WorkflowHandle[Any, Any]":
    return client.get_workflow_handle(wait_id(org_id, event, key))
