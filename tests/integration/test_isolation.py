"""Merchant isolation (XC-TEN-02) inside one organization, where row-level security alone cannot help.

Two outsiders try everything: the owner of another shop, and a person who works at both shops but is signed in
to the other one. Each check also proves that the rightful user does get through.
"""

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from tests.integration.test_bakery import CHANNEL, RUNTIME, owner  # noqa: F401
from tests.integration.test_tools import APPROVAL, IDENTITY, REGISTRY, call, exchange, post, url, user_token

pytestmark = pytest.mark.integration
CONTEXT, MEMORY = url("PORT_CONTEXT", 18008), url("PORT_MEMORY", 18012)
A, B = "mer_iso_a", "mer_iso_b"
OUTSIDERS = [("usr_iso_b", B), ("usr_iso_both", B)]
SECRET = f"the safe is behind oven {uuid4().hex[:8]}"  # new for each run, so old rows cannot be mistaken for a leak


async def get(base, path, token, **params):
    async with httpx.AsyncClient(timeout=20) as c:
        return await c.get(base + path, params=params, headers={"Authorization": f"Bearer {token}"})


async def agent(user, merchant):
    token = await user_token(user, merchant)
    agents = (await get(REGISTRY, "/v1/agents", token)).json()
    version = next(a["version_id"] for a in agents if a["name"] == "merchant-support")
    return (await exchange(token, agent_version_id=version)).json()["access_token"]


@pytest.fixture
async def shop_a(owner):  # noqa: F811
    """A session, a finished run and a notification of usr_iso_both at merchant A."""
    db, tag = owner, uuid4().hex[:12]
    for merchant in (A, B):
        await db.execute(
            "INSERT INTO subtenants (org_id, subtenant_id, type, region) VALUES ('org_demo',$1,'merchant','US')"
            " ON CONFLICT DO NOTHING", merchant,
        )  # fmt: skip
        await db.execute(
            "INSERT INTO mock_devices (org_id, subtenant_id, device_id, location, firmware, bluetooth_drops_today, battery_pct)"
            " VALUES ('org_demo',$1,$2,'loc','4.1',9,50) ON CONFLICT DO NOTHING", merchant, f"dev_{merchant}",
        )  # fmt: skip
    for user, shops in (("usr_iso_b", [B]), ("usr_iso_both", [A, B])):
        await db.execute(
            "INSERT INTO users (org_id, user_id, email, roles, subtenant_ids) VALUES ('org_demo',$1,$1,'{merchant_owner}',$2)"
            " ON CONFLICT DO NOTHING", user, shops,
        )  # fmt: skip
    ids = SimpleNamespace(session=f"ses_{tag}", run=f"run_{tag}", trace=f"trc_{tag}")
    token = await agent("usr_iso_both", A)
    version = (await get(IDENTITY, "/v1/me", token)).json()["actor"]
    await db.execute(
        "INSERT INTO sessions (org_id, session_id, subtenant_id, user_id, channel, agent_name)"
        " VALUES ('org_demo',$1,$2,'usr_iso_both','web_chat','merchant-support')", ids.session, A,
    )  # fmt: skip
    await db.execute(
        "INSERT INTO messages (org_id, message_id, session_id, trace_id, role, content) VALUES ('org_demo',$1,$2,$3,'user',$4)",
        f"msg_{tag}", ids.session, ids.trace, SECRET,
    )  # fmt: skip
    await db.execute(
        "INSERT INTO session_summaries (org_id, session_id, upto, summary) VALUES ('org_demo',$1,2,$2)",
        ids.session,
        SECRET,
    )
    await db.execute(
        "INSERT INTO runs (org_id, run_id, session_id, subtenant_id, user_id, version_id, trace_id, envelope, status, outcome, answer)"
        " VALUES ('org_demo',$1,$2,$3,'usr_iso_both',$4,$5,'{}','done','resolved',$6)",
        ids.run, ids.session, A, version, ids.trace, SECRET,
    )  # fmt: skip
    ids.db, ids.agent, ids.user = db, token, await user_token("usr_iso_both", A)
    return ids


@pytest.mark.req("XC-TEN-02")
@pytest.mark.parametrize(("user", "merchant"), OUTSIDERS)
async def test_conversations_belong_to_one_merchant(shop_a, user, merchant):
    outsider, path = await user_token(user, merchant), f"/v1/sessions/{shop_a.session}/messages"
    assert SECRET in (await get(CHANNEL, path, shop_a.user)).text
    assert (await get(CHANNEL, path, outsider)).status_code == 404
    assert (await get(CHANNEL, f"/v1/streams/{shop_a.session}", outsider)).status_code == 404
    r = await post(
        CHANNEL, "/v1/messages", outsider, text="hi", channel="web_chat", session_id=shop_a.session
    )
    assert r.status_code == 404
    run = f"/v1/runs/{shop_a.run}"
    assert SECRET in (await get(RUNTIME, run, shop_a.user)).text
    assert (await get(RUNTIME, run, outsider)).status_code == 404
    feedback = {"trace_id": shop_a.trace, "type": "thumbs", "value": "up"}
    assert (await post(CHANNEL, "/v1/feedback", shop_a.user, **feedback)).status_code == 201
    assert (await post(CHANNEL, "/v1/feedback", outsider, **feedback)).status_code == 404


@pytest.mark.req("XC-TEN-02")
@pytest.mark.parametrize(("user", "merchant"), OUTSIDERS)
async def test_a_run_cannot_be_started_on_another_merchants_session(shop_a, user, merchant):
    envelope = {
        "request_id": f"req_{uuid4().hex}", "session_id": shop_a.session, "trace_id": f"trc_{uuid4().hex}", "org_id": "org_demo",
        "subtenant_id": merchant, "channel": "web_chat", "content": {"text": "What did I tell you earlier?"}, "locale": "en-US",
        "actor": {"user_id": user, "roles": ["merchant_owner"], "auth_strength": "session"},
        "capabilities": {"cards": True, "confirmations": True, "voice": False, "markdown": True},
        "target_agent": "merchant-support", "trigger": {"type": "message"}, "received_at": datetime.now(UTC).isoformat(),
    }  # fmt: skip
    r = await post(RUNTIME, "/v1/runs", await agent(user, merchant), envelope=envelope)
    assert r.status_code == 404, r.text
    assert await shop_a.db.fetchval("SELECT count(*) FROM runs WHERE session_id=$1", shop_a.session) == 1


@pytest.mark.req("XC-TEN-02")
@pytest.mark.parametrize(("user", "merchant"), OUTSIDERS)
async def test_summaries_do_not_leak_into_another_merchants_context(shop_a, user, merchant):
    async def assemble(token):
        claims = (await get(IDENTITY, "/v1/me", token)).json()
        turns = [{"role": r, "content": f"turn {i}"} for i in range(11) for r in ("user", "assistant")]
        await shop_a.db.execute(
            "UPDATE session_summaries SET upto=16, summary=$2 WHERE session_id=$1", shop_a.session, SECRET
        )
        body = {
            "org_id": "org_demo", "subtenant_id": claims["subtenant_id"], "agent_version_id": claims["actor"], "trace_id": "trc_iso",
            "run_id": "run_iso", "session_id": shop_a.session, "step": "s", "branch": "device", "prompt": "system",
            "history": turns, "query": "hello",
        }  # fmt: skip
        return await post(CONTEXT, "/v1/context:assemble", token, **body)

    mine = await assemble(shop_a.agent)
    assert mine.status_code == 200 and SECRET in mine.text, mine.text[:500]
    theirs = await assemble(await agent(user, merchant))
    assert theirs.status_code == 404 and SECRET not in theirs.text, theirs.text[:500]


@pytest.mark.req("XC-TEN-02")
@pytest.mark.parametrize(("user", "merchant"), OUTSIDERS)
async def test_tool_tokens_reach_one_merchant_only(shop_a, user, merchant):
    token = await agent(user, merchant)
    seen = await call(token, "merchant-devices.get_device_health")
    assert f"dev_{merchant}" in json.dumps(seen) and f"dev_{A}" not in json.dumps(seen)
    assert (await call(token, "merchant-devices.get_device_health", subtenant_id=A))["outcome"] == "denied"
    args, key = {"device_id": f"dev_{A}"}, f"iso-{uuid4().hex}"
    ask = await call(shop_a.agent, "merchant-devices.push_firmware_update", args, idempotency_key=key)
    outsider, request = await user_token(user, merchant), f"/v1/requests/{ask['request_id']}"
    assert (await get(APPROVAL, request, shop_a.user)).status_code == 200
    assert (await get(APPROVAL, request, outsider)).status_code == 404
    assert (await post(APPROVAL, request + ":decide", outsider, decision="approved")).status_code == 404
    assert (await post(APPROVAL, request + ":decide", shop_a.user, decision="approved")).status_code == 200
    # Even with a real approval in hand, the other shop's agent cannot use it.
    stolen = await call(
        token,
        "merchant-devices.push_firmware_update",
        args,
        idempotency_key=key,
        confirmation_id=ask["request_id"],
    )
    assert stolen["outcome"] == "denied"
    assert (
        await shop_a.db.fetchval("SELECT firmware FROM mock_devices WHERE device_id=$1", f"dev_{A}") == "4.1"
    )


@pytest.mark.req("XC-TEN-02")
@pytest.mark.parametrize(("user", "merchant"), OUTSIDERS)
async def test_notifications_and_learning_stay_with_their_merchant(shop_a, user, merchant):
    body = {"channel": "sms", "body": SECRET, "run_id": shop_a.run, "idempotency_key": uuid4().hex}
    assert (await post(CHANNEL, "/v1/notifications", await agent(user, merchant), **body)).status_code == 404
    assert (await post(CHANNEL, "/v1/notifications", shop_a.agent, **body)).status_code == 201
    outsider = await user_token(user, merchant)
    assert SECRET in (await get(CHANNEL, "/v1/notifications", shop_a.user)).text
    assert SECRET not in (await get(CHANNEL, "/v1/notifications", outsider)).text
    assert (await post(MEMORY, "/v1/memories:ingest", outsider, run_id=shop_a.run)).status_code == 404


async def test_a_person_cannot_sign_in_to_a_shop_they_do_not_belong_to(shop_a):
    r = await post(IDENTITY, "/v1/dev/token", org_id="org_demo", user_id="usr_iso_b", subtenant_id=A)
    assert r.status_code == 401
