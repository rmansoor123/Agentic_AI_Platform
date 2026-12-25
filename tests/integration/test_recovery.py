"""The runtime is killed for real, mid-run. Every action must still happen exactly once."""

import asyncio
import os
import subprocess

import httpx
import pytest

from tests.integration.test_bakery import MARIA, kinds, owner, said, talk  # noqa: F401
from tests.integration.test_tools import url

pytestmark = pytest.mark.integration
RUNTIME = f"{os.environ.get('STACK', 'agent-platform')}-agent-runtime-1"
IDENTITY = url("PORT_IDENTITY", 18001)


async def docker(*args):
    await asyncio.to_thread(subprocess.run, ["docker", *args, RUNTIME], check=True, capture_output=True)


async def kill_when(owner, tool):  # noqa: F811
    async with asyncio.timeout(60):
        while not await owner.fetchval(  # noqa: ASYNC110 - polling another process
            "SELECT 1 FROM tool_call_records WHERE tool LIKE $1 AND result_status='success'", f"%{tool}"
        ):
            await asyncio.sleep(0.02)
    await docker("kill")
    await docker("start")


@pytest.mark.req("ORCH-F03")
@pytest.mark.parametrize("tool", ["get_device_health", "push_firmware_update"])
async def test_killed_run_continues_without_repeating_actions(owner, tool):  # noqa: F811
    killer = asyncio.create_task(kill_when(owner, tool))
    events, ids = await talk(MARIA)
    await killer
    run = await owner.fetchrow("SELECT * FROM runs WHERE run_id=$1", ids["run_id"])
    assert run["recoveries"] >= 1 and run["outcome"] == "escalated", dict(run)
    done = [
        r["tool"].split(".")[1]
        for r in await owner.fetch(
            "SELECT tool FROM tool_call_records WHERE trace_id=$1 AND result_status='success'",
            ids["trace_id"],
        )
    ]
    assert done.count("push_firmware_update") == 1 and done.count("create_risk_case") == 1, done
    assert kinds(events).count("confirmation_request") == 1 and "CASE-" in said(events)
    answers = await owner.fetchval(
        "SELECT count(*) FROM messages WHERE trace_id=$1 AND role='assistant'", ids["trace_id"]
    )
    assert answers == 1


@pytest.mark.req("ORCH-F03")
async def test_only_unfinished_runs_can_renew_a_token(owner):  # noqa: F811
    _, ids = await talk("asdf")
    body = {"org_id": "org_demo", "run_id": ids["run_id"]}
    async with httpx.AsyncClient() as c:
        wrong = await c.post(IDENTITY + "/v1/token:renew", json=body, headers={"X-Service-Key": "nope"})
        done = await c.post(
            IDENTITY + "/v1/token:renew", json=body, headers={"X-Service-Key": os.environ["SVC_KEY_RUNTIME"]}
        )
    assert (wrong.status_code, done.status_code) == (401, 403)
