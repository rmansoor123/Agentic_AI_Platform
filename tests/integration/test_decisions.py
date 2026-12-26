"""The review queue, policy decisions and the audit trail (M3)."""

import asyncio
import json
from pathlib import Path
from uuid import uuid4

import pytest
import yaml

from tests.integration.test_bakery import CHANNEL, owner  # noqa: F401
from tests.integration.test_isolation import get
from tests.integration.test_tools import (
    APPROVAL,
    IDENTITY,
    PUSH,
    REGISTRY,
    agent_token,
    call,
    confirmed_push,
    post,
    url,
    user_token,
)
from tests.integration.test_trust import HEALTH, SKIP, acting, admin, verified_admin
from tests.integration.test_waits import ask_about_deposit, ended, held, restart, texts  # noqa: F401

pytestmark = pytest.mark.integration
AUDIT, POLICY = url("PORT_AUDIT", 18013), url("PORT_POLICY", 18003)
QUEUE = "/v1/queues/risk-review"


async def rosa():
    return await user_token("usr_rosa", None)


async def request_for(case):
    rows = (await get(APPROVAL, QUEUE, await rosa())).json()
    return next(r for r in rows if r["subject_key"] == case)


@pytest.mark.req("TRUST-F11")
@pytest.mark.parametrize(
    ("decision", "status", "outcome"), [("approved", "PAID", "resolved"), ("rejected", "HELD", "escalated")]
)
async def test_a_reviewers_decision_resumes_the_run(held, decision, status, outcome):  # noqa: F811
    ids, case = await ask_about_deposit(held)
    request = await request_for(case)
    assert request["evidence"]["amount_usd"] == 1840.55 and "0.71" not in json.dumps(request)
    await restart("approval-service", "workflow-worker")
    async with asyncio.timeout(30):
        while True:
            try:
                r = await post(
                    CHANNEL,
                    f"/v1/reviews/{request['request_id']}",
                    await rosa(),
                    decision=decision,
                    note="checked",
                )
                if r.status_code == 200:
                    break
            except Exception:  # noqa: S110 - the service is still starting
                pass
            await asyncio.sleep(0.5)
    run = await ended(held, ids["run_id"])
    [text] = [t for t in await texts() if case in t]
    assert run["outcome"] == outcome and ("has been sent" in text) == (decision == "approved"), text
    assert (
        await held.fetchval("SELECT status FROM mock_deposits WHERE subtenant_id='mer_maria_bakery'")
        == status
    )
    assert case not in (await get(APPROVAL, QUEUE, await rosa())).text


@pytest.mark.req("TRUST-F11")
async def test_only_the_right_reviewer_decides(held):  # noqa: F811
    _, case = await ask_about_deposit(held)
    path = f"/v1/requests/{(await request_for(case))['request_id']}:decide"
    for token in (await user_token(), await agent_token(), await admin()):
        assert (await post(APPROVAL, path, token, decision="approved")).status_code in (403, 404)
        assert (await get(APPROVAL, QUEUE, token)).status_code == 403
    assert (
        await held.fetchval("SELECT status FROM mock_deposits WHERE subtenant_id='mer_maria_bakery'")
        == "HELD"
    )
    r = await post(
        APPROVAL, "/v1/requests", await agent_token(), type="approve", tool="pay_everyone", summary="x"
    )
    assert r.status_code == 403


@pytest.mark.req("TRUST-F10")
async def test_the_fourth_firmware_push_of_the_day_is_denied(owner):  # noqa: F811
    token = await agent_token()
    await owner.execute("DELETE FROM limit_resets")
    for _ in range(3):
        key = f"day-{uuid4().hex}"
        out = await call(
            token,
            PUSH,
            {"device_id": "dev_flex_2"},
            idempotency_key=key,
            confirmation_id=await confirmed_push(token, key),
        )
        assert out["outcome"] == "success", out
    out = await call(token, PUSH, {"device_id": "dev_flex_2"}, idempotency_key=f"day-{uuid4().hex}")
    assert out == {"outcome": "denied", "reasons": ["daily_limit"]}


@pytest.mark.req("TOOL-F05")
async def test_releasing_a_hold_is_impossible_for_an_agent():
    out = await call(
        await agent_token(), "merchant-payments.release_risk_hold", {}, idempotency_key=uuid4().hex
    )
    assert out == {"outcome": "denied", "reasons": ["not_granted"]}


@pytest.mark.req("TRUST-F13")
async def test_step_up_is_needed_where_the_definition_asks(owner):  # noqa: F811
    definition = yaml.safe_load(DEFINITION)
    definition["metadata"]["name"] = f"t-{uuid4().hex[:8]}"
    definition["hitl"]["step_up"] = [PUSH]
    r = await post(
        REGISTRY,
        "/v1/agents/versions",
        await verified_admin(),
        semver="1",
        definition=definition,
        bypass_reason=SKIP,
    )
    token, maria = await acting(r.json()["version_id"]), await user_token()
    ask = await call(token, PUSH, {"device_id": "dev_flex_2"}, idempotency_key=uuid4().hex)
    path = f"/v1/requests/{ask['request_id']}:decide"
    r = await post(APPROVAL, path, maria, decision="approved")
    assert (r.status_code, r.json()["code"]) == (403, "STEP_UP_REQUIRED")
    assert (await post(IDENTITY, "/v1/dev/step-up", maria, code="111111")).status_code == 401
    stronger = (await post(IDENTITY, "/v1/dev/step-up", maria, code="000000")).json()["access_token"]
    assert (await post(APPROVAL, path, stronger, decision="approved")).status_code == 200


DEFINITION = Path("packs/merchant/agents/merchant-support.yaml").read_text()


@pytest.mark.req("TRUST-F08")
async def test_every_kind_of_access_is_decided_and_recorded(held):  # noqa: F811
    ids, _ = await ask_about_deposit(held)
    rows = await held.fetch(
        "SELECT action->>'type' AS type, outcome, policy_version FROM policy_decisions WHERE created_at > now() - interval '1 minute'"
    )
    assert {"tool_call", "memory_read", "knowledge_read", "model_call"} <= {
        r["type"] for r in rows if r["outcome"] == "allow"
    }
    assert all(r["policy_version"] for r in rows)


STRICTER = """package platform.tools
import rego.v1
default outcome := "allow"
outcome := "deny" if input.action.tool == "merchant-devices.get_device_health"
decision := {"outcome": outcome, "reasons": ["trial"], "policy_version": "trial"}
"""


@pytest.mark.req("TRUST-F09")
async def test_a_new_policy_is_tried_on_past_decisions():
    await call(await agent_token(), HEALTH)
    r = await post(POLICY, "/v1/simulate", await admin(), rego=STRICTER)
    assert r.status_code == 200, r.text
    changed = r.json()["changed"]
    assert r.json()["checked"] > 0 and any(
        c["tool"] == HEALTH and (c["was"], c["now"]) == ("allow", "deny") for c in changed
    )
    assert (await call(await agent_token(), HEALTH))["outcome"] == "success"  # the live policy is untouched
    assert (
        await post(POLICY, "/v1/simulate", await admin(), rego="package platform.tools\nnonsense {{")
    ).status_code == 422
    leaky = STRICTER + '\nx := http.send({"method": "get", "url": "http://identity-service:8000"})'
    assert (await post(POLICY, "/v1/simulate", await admin(), rego=leaky)).status_code == 422
    assert (await post(POLICY, "/v1/simulate", await user_token(), rego=STRICTER)).status_code == 403


@pytest.mark.req("TRUST-F25")
async def test_changing_or_deleting_a_record_is_detected(owner):  # noqa: F811
    await call(await agent_token(), HEALTH)
    auditor = await admin()

    async def verify():
        r = await get(AUDIT, "/v1/verify", auditor)
        assert r.status_code == 200, r.text
        return r.json()

    clean = await verify()
    assert clean["broken_at"] is None and clean["modified"] == [] and clean["entries"] > 0
    call_id = await owner.fetchval("SELECT call_id FROM tool_call_records ORDER BY created_at DESC LIMIT 1")
    change = "UPDATE tool_call_records SET result_status=$2 WHERE call_id=$1"
    # Someone with full database access, who also switches the trigger off.
    await owner.execute("ALTER TABLE tool_call_records DISABLE TRIGGER audit")
    try:
        await owner.execute(change, call_id, "denied")
        assert (await verify())["modified"] == [f"tool_call_records/{call_id}"]
        await owner.execute(change, call_id, "success")
        assert (await verify())["modified"] == []
    finally:
        await owner.execute("ALTER TABLE tool_call_records ENABLE TRIGGER audit")
    before = (await verify())["missing_count"]
    gone = await agent_token()
    await call(gone, HEALTH)
    await owner.execute(
        "DELETE FROM tool_call_records WHERE call_id=(SELECT call_id FROM tool_call_records ORDER BY created_at DESC LIMIT 1)"
    )
    after = await verify()
    assert after["missing_count"] == before + 1 and not after["ok"]
    entry = await owner.fetchrow(
        "SELECT seq, payload::text AS body FROM audit_log WHERE record_id=$1", call_id
    )
    await owner.execute(
        "UPDATE audit_log SET payload = payload || '{\"result_status\":\"denied\"}' WHERE seq=$1 AND org_id='org_demo'",
        entry["seq"],
    )
    assert (await verify())["broken_at"] == entry["seq"]
    await owner.execute(
        "UPDATE audit_log SET payload=$2::jsonb WHERE seq=$1 AND org_id='org_demo'",
        entry["seq"],
        entry["body"],
    )
    assert (await verify())["broken_at"] is None
    assert (await get(AUDIT, "/v1/verify", await user_token())).status_code == 403


@pytest.mark.req("TRUST-F25")
async def test_one_trace_shows_the_whole_story(held):  # noqa: F811
    ids, _ = await ask_about_deposit(held)
    rows = (await get(AUDIT, f"/v1/traces/{ids['trace_id']}/audit", await admin())).json()
    assert {"policy_decisions", "tool_call_records", "guardrail_events", "approval_requests"} <= {
        r["kind"] for r in rows
    }
    assert [r["seq"] for r in rows] == sorted(r["seq"] for r in rows)
