"""Candidates, canaries and the sandbox: nothing untested reaches a customer, and tests never touch live data (M4)."""

import asyncio
import hashlib
import os
import subprocess
from uuid import uuid4

import httpx
import pytest
import yaml

from tests.integration.test_bakery import CHANNEL, owner, talk  # noqa: F401
from tests.integration.test_decisions import QUEUE, rosa
from tests.integration.test_isolation import get
from tests.integration.test_tools import APPROVAL, IDENTITY, REGISTRY, exchange, post, url, user_token
from tests.integration.test_trust import DEFINITION, STACK, admin, register, verified_admin
from tests.integration.test_waits import ended  # noqa: F401

pytestmark = pytest.mark.integration
EVAL = url("PORT_EVAL", 18010)


async def candidate(name, semver="2"):
    definition = yaml.safe_load(DEFINITION)
    definition["metadata"]["name"] = name
    r = await post(REGISTRY, "/v1/agents/versions", await admin(), semver=semver, definition=definition)
    assert r.status_code == 201, r.text
    return r.json()["version_id"]


async def attach(version, decision, key=None):
    headers = {"Authorization": f"Bearer {await admin()}", "X-Service-Key": key or os.environ["SVC_KEY_EVAL"]}
    async with httpx.AsyncClient() as c:
        body = {"decision": decision, "report": {"metrics": {}}}
        return await c.post(f"{REGISTRY}/v1/versions/{version}/scorecard", json=body, headers=headers)


async def traffic(version, percent, token=None, **extra):
    return await post(
        REGISTRY, f"/v1/versions/{version}/traffic", token or await admin(), percent=percent, **extra
    )


async def sandbox_person(tag):
    headers = {"Authorization": f"Bearer {await admin()}", "X-Service-Key": os.environ["SVC_KEY_EVAL"]}
    async with httpx.AsyncClient() as c:
        body = {"user_id": f"usr_ev_{tag}", "subtenant_id": f"mer_ev_{tag}", "role": "merchant_owner"}
        r = await c.post(f"{IDENTITY}/v1/sandbox-token", json=body, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


async def served(name):
    agents = (await get(REGISTRY, "/v1/agents", await user_token())).json()
    return next(a for a in agents if a["name"] == name)


@pytest.mark.req("ORCH-F11")
@pytest.mark.req("EVAL-F12")
async def test_only_a_version_that_passed_its_evals_can_go_live():
    name = f"t-{uuid4().hex[:8]}"
    first, second = await register(name, "1"), await candidate(name)
    assert (await served(name))["version_id"] == first
    assert (await exchange(await user_token(), agent_version_id=second)).status_code == 403
    assert (await exchange(await sandbox_person("x"), "EVAL", agent_version_id=second)).status_code == 200

    assert (await traffic(second, 10)).status_code == 403  # no scorecard
    assert (await attach(second, "pass", key="typed-in-by-hand")).status_code == 403
    assert (await attach(second, "fail")).status_code == 201
    assert (await traffic(second, 100)).status_code == 403
    reason = {"bypass_reason": "a throwaway agent in a test"}
    assert (await traffic(second, 100, **reason)).json()["code"] == "STEP_UP_REQUIRED"
    assert (await traffic(second, 100, await user_token())).status_code == 403

    assert (await attach(second, "pass")).status_code == 201
    assert (await traffic(second, 100)).status_code == 200
    assert (await served(name))["version_id"] == second
    [newest, _] = (await get(REGISTRY, f"/v1/agents/{name}/versions", await admin())).json()
    assert (newest["version_id"], newest["stage"], newest["decision"]) == (second, "live", "pass")
    assert (await traffic(first, 100, await verified_admin(), **reason)).status_code == 200  # and back again
    assert (await served(name))["version_id"] == first


@pytest.mark.req("ORCH-F11")
async def test_a_canary_gets_its_share_and_each_run_has_one_version(owner):  # noqa: F811
    name = f"t-{uuid4().hex[:8]}"
    first, second = await register(name, "1"), await candidate(name)
    await attach(second, "pass")
    assert (await traffic(second, 50)).status_code == 200
    token, seen = await user_token(), set()

    async def one():
        r = await post(CHANNEL, "/v1/messages", token, text="asdf", channel="web_chat", target_agent=name)
        ids = r.json()
        again = await post(
            CHANNEL,
            "/v1/messages",
            token,
            text="asdf",
            channel="web_chat",
            target_agent=name,
            session_id=ids["session_id"],
        )
        used = {
            await owner.fetchval("SELECT version_id FROM runs WHERE run_id=$1", i["run_id"])
            for i in (ids, again.json())
        }
        side = int(hashlib.sha256(ids["session_id"].encode()).hexdigest(), 16) % 100 < 50
        assert used == {second if side else first}
        seen.update(used)

    for _ in range(12):
        await one()
        if len(seen) == 2:
            break
    assert seen == {first, second}
    assert (await traffic(second, 0)).status_code == 200
    assert (await served(name))["canary"] is None


@pytest.mark.req("ORCH-F11")
async def test_an_answer_reaches_the_version_that_asked(owner):  # noqa: F811
    """A new version goes live while the merchant is looking at the confirmation card."""
    name = f"t-{uuid4().hex[:8]}"
    first, token = await register(name, "1"), await user_token()
    text = "My card reader keeps disconnecting"
    ids = (
        await post(CHANNEL, "/v1/messages", token, text=text, channel="web_chat", target_agent=name)
    ).json()
    waiting = "SELECT waiting_for FROM runs WHERE run_id=$1"
    async with asyncio.timeout(60):
        while not (request := await owner.fetchval(waiting, ids["run_id"])):  # noqa: ASYNC110
            await asyncio.sleep(0.5)
    await register(name, "2")
    r = await post(
        CHANNEL, f"/v1/confirmations/{request}", token, option="approved", session_id=ids["session_id"]
    )
    assert r.status_code == 202, r.text
    run = await ended(owner, ids["run_id"])
    assert (run["outcome"], run["version_id"]) == ("resolved", first)


async def finished(run):
    async with asyncio.timeout(150):
        while (out := (await get(EVAL, f"/v1/runs/{run}", await admin())).json())["status"] == "running":
            await asyncio.sleep(1)
    return out


@pytest.mark.req("TOOL-F11")
async def test_evals_never_touch_live_systems(owner):  # noqa: F811
    async def count(table, who="mer_ev_%"):
        return await owner.fetchval(f"SELECT count(*) FROM {table} WHERE subtenant_id LIKE $1", who)

    r = await post(EVAL, "/v1/runs", await admin(), case_ids=["mix-01"])
    out = await finished(r.json()["run_id"])
    assert out["metrics"]["task_success"] == 1, out
    mine = f"mer_ev_{out['run_id'][-10:].lower()}%"
    assert [await count(f"sandbox.mock_{t}", mine) for t in ("cases", "devices")] == [1, 1]
    for table in ("mock_cases", "mock_devices", "mock_deposits", "subtenants", "memories", "notifications"):
        assert await count(table) == 0, table
    assert "mer_ev_" not in (await get(APPROVAL, QUEUE, await rosa())).text
    assert (
        await owner.fetchval("SELECT count(*) FROM runs WHERE dry_run AND status IN ('waiting','running')")
        == 0
    )


PROBE = """
import httpx, sys
for host in ("mock-domain-apis", "sandbox-domain-apis"):
    print(httpx.get(f"http://{host}:8000/devices", headers={"Authorization": "Bearer " + sys.argv[1]}).status_code)
"""


@pytest.mark.req("TOOL-F11")
async def test_each_core_system_refuses_the_others_tokens():
    health, statuses = "merchant-devices.get_device_health", []
    for person in (await user_token(), await sandbox_person("y")):
        version = (await served("merchant-support"))["version_id"]
        agent = (await exchange(person, "EVAL", agent_version_id=version)).json()["access_token"]
        tool = (await exchange(agent, "MCP", tool=health)).json()["access_token"]
        out = await asyncio.to_thread(
            subprocess.run, ["docker", "exec", f"{STACK}-mcp-gateway-1", "python", "-c", PROBE, tool],
            capture_output=True, text=True, check=True,
        )  # fmt: skip
        statuses.append(out.stdout.split())
    assert statuses == [["200", "403"], ["403", "200"]]


@pytest.mark.req("TOOL-F11")
async def test_only_eval_service_can_make_sandbox_people_and_live_users_cannot_pick_a_version():
    body = {"user_id": "usr_ev_z", "subtenant_id": "mer_ev_z", "role": "merchant_owner"}
    async with httpx.AsyncClient() as c:
        for token, key, changes in (
            (await admin(), os.environ["SVC_KEY_CHANNEL"], {}),
            (await user_token(), os.environ["SVC_KEY_EVAL"], {}),
            (await admin(), os.environ["SVC_KEY_EVAL"], {"role": "platform_admin"}),
        ):
            headers = {"Authorization": f"Bearer {token}", "X-Service-Key": key}
            r = await c.post(f"{IDENTITY}/v1/sandbox-token", json=body | changes, headers=headers)
            assert r.status_code == 403, r.text
    version = (await served("merchant-support"))["version_id"]
    r = await post(
        CHANNEL, "/v1/messages", await user_token(), text="hi", channel="web_chat", agent_version_id=version
    )
    assert r.status_code == 403
