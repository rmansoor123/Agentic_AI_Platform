"""From a definition to a running agent, and back to the definition after somebody changed something by hand (M6)."""

import asyncio
import time
from uuid import uuid4

import pytest

from tests.integration.test_bakery import CHANNEL
from tests.integration.test_definitions import PROVISIONING
from tests.integration.test_tools import owner, post, user_token  # noqa: F401  (owner is a fixture)
from tests.integration.test_trust import REGISTRY, REVIEWERS, SKIP, acting, admin, named, verified_admin

pytestmark = pytest.mark.integration
PUSH, RISK = "merchant-devices.push_firmware_update", "merchant-cases.create_risk_case"


async def apply(definition, token=None, **extra):
    r = await post(
        PROVISIONING, "/v1/definitions:apply", token or await admin(), definition=definition, **extra
    )
    assert r.status_code == 200, r.text
    return r.json()


async def approve(version):
    for role, person in REVIEWERS.items():
        if role == "agent-risk":  # only for L4
            continue
        who = await user_token(person, None)
        r = await post(REGISTRY, f"/v1/versions/{version}/reviews", who, role=role, decision="approved")
        assert r.status_code == 201, r.text


async def running(name, without=None):
    d = named(name)
    d["tools"] = [t for t in d["tools"] if t != without]
    version = (await apply(d))["version_id"]
    await approve(version)
    out = await apply(d, await verified_admin(), bypass_reason=SKIP)
    assert out["status"] == "done", out
    return d, version


async def repairs(name):
    r = await post(PROVISIONING, "/v1/reconcile", await admin())
    assert r.status_code == 200, r.text
    return [x for x in r.json() if x["agent"] == name]


@pytest.mark.req("DEV-F03")
async def test_a_definition_becomes_a_running_agent_and_waits_for_people_on_the_way():
    name, started = f"prov-{uuid4().hex[:8]}", time.monotonic()
    d = named(name)
    first = await apply(d)
    assert first["status"] == "waiting_for_review"
    assert "agent-privacy" in first["steps"][-1]["detail"]
    # A reason can replace evals, never reviewers.
    assert (await apply(d, await verified_admin(), bypass_reason=SKIP))["status"] == "waiting_for_review"
    await approve(first["version_id"])
    assert (await apply(d))["status"] == "waiting_for_evals"
    r = await post(PROVISIONING, "/v1/definitions:apply", await admin(), definition=d, bypass_reason=SKIP)
    assert r.status_code == 403  # no second factor
    done = await apply(d, await verified_admin(), bypass_reason=SKIP)
    assert done["status"] == "done" and done["version_id"] == first["version_id"]
    r = await post(
        CHANNEL, "/v1/messages", await user_token(), text="asdf", channel="web_chat", target_agent=name
    )
    assert r.status_code in (200, 202), r.text
    assert time.monotonic() - started < 300
    again = await apply(d)  # nothing left to do, and no second version
    assert again["status"] == "done" and again["version_id"] == first["version_id"]
    assert {s["state"] for s in again["steps"]} == {"ready"}


@pytest.mark.req("DEV-F03")
async def test_an_invalid_definition_creates_nothing(owner):  # noqa: F811
    name = f"prov-{uuid4().hex[:8]}"
    d = named(name)
    d["risk"].pop("guardrail_profile")
    out = await apply(d)
    assert out["status"] == "invalid" and out["run_id"] is None and out["problems"]
    assert await owner.fetchval("SELECT count(*) FROM agents WHERE name=$1", name) == 0
    r = await post(PROVISIONING, "/v1/definitions:apply", await user_token(), definition=named(name))
    assert r.status_code == 403


@pytest.mark.req("DEV-F04")
async def test_what_was_changed_by_hand_is_put_right_once(owner):  # noqa: F811
    name = f"prov-{uuid4().hex[:8]}"
    _, version = await running(name, without=RISK)
    assert await repairs(name) == []
    grant = "version_id=$1 AND tool_name=$2"
    await owner.execute(f"DELETE FROM tool_grants WHERE {grant}", version, "merchant-devices.restart_device")
    await owner.execute(
        f"UPDATE tool_grants SET constraints='{{\"max_per_merchant_per_day\": 99}}' WHERE {grant}",
        version,
        PUSH,
    )
    await owner.execute(
        "INSERT INTO tool_grants (org_id, version_id, tool_name) VALUES ('org_demo',$1,$2)", version, RISK
    )
    await owner.execute("DELETE FROM agent_identities WHERE version_id=$1", version)
    [run] = await repairs(name)
    assert run["reason"] == "drift" and {s["state"] for s in run["steps"]} == {"repaired"}
    text = " ".join(s["detail"] for s in run["steps"])
    assert "restored: merchant-devices.restart_device" in text and f"corrected: {PUSH}" in text
    assert f"removed: {RISK}" in text
    limits = await owner.fetchval(f"SELECT constraints->>'max_per_merchant_per_day' FROM tool_grants WHERE {grant}", version, PUSH)  # fmt: skip
    assert limits == "3"
    assert await acting(version)  # the identity works again
    assert await repairs(name) == []
    kinds = "SELECT count(*) FROM audit_events WHERE kind='grants.reconciled' AND detail->>'agent'=$1"
    assert await owner.fetchval(kinds, name) == 1


@pytest.mark.req("DEV-F04")
async def test_a_deleted_right_comes_back_without_anybody_asking(owner):  # noqa: F811
    """The service looks every minute, with a token of its own. Nothing here calls it."""
    _, version = await running(f"prov-{uuid4().hex[:8]}")
    there = "SELECT count(*) FROM tool_grants WHERE version_id=$1 AND tool_name=$2 AND revoked_at IS NULL"
    await owner.execute("DELETE FROM tool_grants WHERE version_id=$1 AND tool_name=$2", version, PUSH)
    async with asyncio.timeout(150):
        while not await owner.fetchval(there, version, PUSH):  # noqa: ASYNC110
            await asyncio.sleep(3)


@pytest.mark.req("DEV-F04")
async def test_a_retired_agent_gets_nothing_back(owner):  # noqa: F811
    name = f"prov-{uuid4().hex[:8]}"
    d, version = await running(name)
    r = await post(
        REGISTRY, f"/v1/agents/{name}/status", await verified_admin(), status="retired", reason="end of the test"
    )  # fmt: skip
    assert r.status_code == 200, r.text
    assert await repairs(name) == []
    out = await apply(d, await verified_admin(), bypass_reason=SKIP)
    assert out["status"] == "failed" and "retired" in out["error"]
    live = "SELECT count(*) FROM tool_grants WHERE version_id=$1 AND revoked_at IS NULL"
    assert await owner.fetchval(live, version) == 0
