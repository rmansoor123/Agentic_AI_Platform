"""Flow F3: the run outlives its conversation, its services and its token."""

import asyncio
import os
import subprocess

import httpx
import pytest
from common.waits import Wait, start_wait
from temporalio.client import Client

from tests.integration.test_bakery import CHANNEL, RUNTIME, owner, talk  # noqa: F401
from tests.integration.test_tools import agent_token, post, url, user_token

pytestmark = pytest.mark.integration
EVAL = url("PORT_EVAL", 18010)
STACK = os.environ.get("STACK", "agent-platform")


@pytest.fixture
async def held(owner):  # noqa: F811
    async def hold():
        await owner.execute(
            "UPDATE mock_deposits SET status='HELD', hold_reason='RISK_REVIEW' WHERE subtenant_id='mer_maria_bakery'"
        )
        # Otherwise a case left open by another test would be returned again.
        await owner.execute(
            "UPDATE mock_cases SET status='resolved' WHERE status='open' AND subtenant_id='mer_maria_bakery'"
        )

    await hold()
    yield owner
    await hold()


async def ask_about_deposit(db):
    _, ids = await talk("Where is my deposit from yesterday?")
    run = await db.fetchrow("SELECT * FROM runs WHERE run_id=$1", ids["run_id"])
    assert run["status"] == "waiting" and run["outcome"] == "escalated"
    return ids, run["waiting_for"].split(":")[-1]


async def ended(db, run_id):
    async with asyncio.timeout(60):
        while (run := await db.fetchrow("SELECT * FROM runs WHERE run_id=$1", run_id))["status"] != "done":
            await asyncio.sleep(0.3)
    return run


async def texts():
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {await user_token()}"}) as c:
        return [n["body"] for n in (await c.get(CHANNEL + "/v1/notifications")).json()]


async def restart(*services):
    names = [f"{STACK}-{s}-1" for s in services]
    await asyncio.to_thread(
        subprocess.run, ["docker", "restart", "-t", "2", *names], check=True, capture_output=True
    )


@pytest.mark.req("ORCH-F04")
@pytest.mark.req("CHAN-F08")
async def test_release_reaches_maria_after_every_service_restarted(held):
    ids, case = await ask_about_deposit(held)
    await restart("agent-runtime", "workflow-worker", "temporal")
    assert not any(case in t for t in await texts())
    r = await post(EVAL, f"/v1/simulate/cases/{case}/resolve", await user_token("usr_admin", None))
    assert r.status_code == 200, r.text
    run = await ended(held, ids["run_id"])
    [text] = [t for t in await texts() if case in t]
    assert run["outcome"] == "resolved" and "has been sent" in text and "$1,840.55" in text, text
    assert (
        await held.fetchval(
            "SELECT count(*) FROM messages WHERE trace_id=$1 AND role='assistant'", ids["trace_id"]
        )
        == 2
    )


@pytest.mark.req("TOOL-F07")
async def test_asking_twice_opens_one_case_and_sends_one_text(held):
    (first, case), (second, again) = await ask_about_deposit(held), await ask_about_deposit(held)
    assert first["run_id"] != second["run_id"] and case == again
    assert (
        await held.fetchval(
            "SELECT count(*) FROM approval_requests WHERE type='approve' AND subject_key=$1", case
        )
        == 1
    )
    r = await post(EVAL, f"/v1/simulate/cases/{case}/resolve", await user_token("usr_admin", None))
    assert r.status_code == 200, r.text
    for ids in (first, second):
        assert (await ended(held, ids["run_id"]))["outcome"] == "resolved"
    assert len([t for t in await texts() if case in t]) == 1
    # A new hold is a new review.
    await held.execute("UPDATE mock_deposits SET status='HELD' WHERE subtenant_id='mer_maria_bakery'")
    assert (await ask_about_deposit(held))[1] != case


async def test_event_without_a_real_release_promises_nothing(held):
    ids, case = await ask_about_deposit(held)
    body = {"org_id": "org_demo", "run_id": ids["run_id"], "outcome": "arrived"}
    async with httpx.AsyncClient() as c:
        assert (
            await c.post(RUNTIME + "/v1/runs:wake", json=body, headers={"X-Service-Key": "nope"})
        ).status_code == 401
        for _ in range(2):  # repeating a wake is harmless
            r = await c.post(
                RUNTIME + "/v1/runs:wake", json=body, headers={"X-Service-Key": os.environ["SVC_KEY_WORKER"]}
            )
            assert r.status_code == 202
    run = await ended(held, ids["run_id"])
    [text] = [t for t in await texts() if case in t]
    assert run["outcome"] == "escalated" and "sent" not in text and "contact you" in text


@pytest.mark.req("ORCH-F04")
async def test_missed_deadline_goes_to_a_person(held):
    ids, case = await ask_about_deposit(held)
    temporal = await Client.connect(url("PORT_TEMPORAL", 18033).removeprefix("http://"))
    # The same wait with a one-second deadline, through the real timer.
    await start_wait(temporal, Wait("org_demo", ids["run_id"], "risk_case_resolved", f"{case}-short", 1))
    run = await ended(held, ids["run_id"])
    assert run["outcome"] == "escalated" and any(
        case in t and "longer than usual" in t for t in await texts()
    )
    assert (
        await held.fetchval(
            "SELECT count(*) FROM mock_cases WHERE kind='support' AND summary LIKE $1", f"%{case}%"
        )
        == 1
    )


async def test_only_agents_send_notifications():
    body = {"channel": "sms", "body": "hi", "run_id": "run_x", "idempotency_key": "k"}
    assert (await post(CHANNEL, "/v1/notifications", await user_token(), **body)).status_code == 403
    assert (await post(CHANNEL, "/v1/notifications", await agent_token(), **body)).status_code == 404
    assert (
        await post(CHANNEL, "/v1/notifications", await agent_token(), **(body | {"channel": "email"}))
    ).status_code == 403
