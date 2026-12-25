"""Durable waits (ORCH-F04). Temporal keeps the timer and the wait; Postgres keeps the run."""

from dataclasses import dataclass
from typing import Any

from temporalio.client import Client, WorkflowHandle
from temporalio.exceptions import WorkflowAlreadyStartedError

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
    """Safe to repeat: the ID names the event waited for."""
    try:
        await client.start_workflow(
            "AwaitEvent", wait, id=wait_id(wait.org_id, wait.event, wait.key), task_queue=QUEUE
        )
    except WorkflowAlreadyStartedError:
        return


def handle(client: Client, org_id: str, event: str, key: str) -> "WorkflowHandle[Any, Any]":
    return client.get_workflow_handle(wait_id(org_id, event, key))
