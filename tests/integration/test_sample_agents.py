"""The four agents without code, end to end with a real model, and the way events start them (spec 15)."""

import asyncio
import json
import os
import re
import time
from uuid import uuid4

import asyncpg
import httpx
import pytest

from scripts.announce import announce
from tests.integration.test_bakery import CHANNEL, said
from tests.integration.test_tools import APPROVAL, IDENTITY, PG, exchange, mcp, post, user_token
from tests.integration.test_trust import REGISTRY, admin

pytestmark = pytest.mark.integration
MER = "mer_maria_bakery"


@pytest.fixture
async def owner():
    """Unlike the other files' fixture this one clears nothing, so these tests can run beside each other."""
    c = await asyncpg.connect(f"postgresql://platform_owner:{os.environ['POSTGRES_PASSWORD']}@{PG}")
    yield c
    await c.close()


async def get(base, path, token, **params):
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.get(base + path, params=params, headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200, r.text
    return r.json()


async def until(check, seconds=100):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if found := await check():
            return found
        await asyncio.sleep(1)
    raise AssertionError("it did not happen in time")


async def put_record(db, kind, key, merchant="", **changes):
    """A copy of a seeded record under a new name, so tests do not share state."""
    base = {"chargeback": "cbk_501", "application": "app_riverside"}[kind]
    await db.execute(
        "INSERT INTO mock_records (org_id, subtenant_id, kind, record_id, data) SELECT org_id, $3, kind, $1, data || $4"
        " FROM mock_records WHERE kind=$2 AND record_id=$5",
        key, kind, merchant, json.dumps(changes), base,
    )  # fmt: skip


async def record(db, key):
    kind = "application" if key.startswith("app_") else "chargeback"
    return json.loads(
        await db.fetchval("SELECT data FROM mock_records WHERE kind=$1 AND record_id=$2", kind, key)
    )


async def ask(agent, text, user, subtenant, seconds=100):
    token = await user_token(user, subtenant)
    r = await post(CHANNEL, "/v1/messages", token, text=text, channel="web_chat", target_agent=agent)
    assert r.status_code == 202, r.text
    ids, events, event = r.json(), [], None
    async with asyncio.timeout(seconds), httpx.AsyncClient(timeout=seconds) as c:
        url, headers = f"{CHANNEL}/v1/streams/{ids['session_id']}", {"Authorization": f"Bearer {token}"}
        async with c.stream("GET", url, headers=headers) as stream:
            async for line in stream.aiter_lines():
                if line.startswith("event: "):
                    event = line[7:]
                elif line.startswith("data: "):
                    events.append((event, json.loads(line[6:])))
                    if event == "done":
                        return events, ids
    raise AssertionError("stream ended early")


async def run_about(db, agent, key):
    return await db.fetchrow(
        "SELECT r.* FROM runs r JOIN sessions s USING (org_id, session_id) WHERE s.agent_name=$1 AND r.created_at > now() - interval '5 minutes'"
        " AND EXISTS (SELECT 1 FROM tool_call_records t WHERE t.trace_id=r.trace_id AND t.redacted_inputs::text LIKE '%'||$2||'%')",
        agent, key,
    )  # fmt: skip


async def tools_of(db, trace):
    rows = await db.fetch(
        "SELECT tool, result_status FROM tool_call_records WHERE trace_id=$1 ORDER BY created_at", trace
    )
    return {r["tool"]: r["result_status"] for r in rows}


@pytest.mark.req("ORCH-F09")
@pytest.mark.req("CHAN-F06")
async def test_a_chargeback_starts_the_agent_and_only_a_yes_sends_the_answer(owner):
    token = await user_token()
    for answer, end in (("approved", "submitted"), ("rejected", "drafted")):
        key = f"cbk_{uuid4().hex[:10]}"
        await put_record(owner, "chargeback", key, MER)
        announce("chargeback_received", key, user="usr_maria", merchant=MER)
        run = await until(lambda k=key: run_about(owner, "chargeback-monitor", k))

        async def asked(session=run["session_id"]):
            found = await get(CHANNEL, "/v1/confirmations", token)
            return next((c for c in found if c["session_id"] == session), None)

        question = await until(asked)
        assert "ord_7781" in question["body"] and (await record(owner, key))["status"] == "drafted"
        assert (await tools_of(owner, run["trace_id"]))[
            "merchant-disputes.submit_dispute"
        ] == "confirmation_required"
        body = {"option": answer, "session_id": run["session_id"]}
        r = await post(CHANNEL, f"/v1/confirmations/{question['request_id']}", token, **body)
        assert r.status_code == 202, r.text

        async def over(run_id=run["run_id"]):
            row = await owner.fetchrow("SELECT status, error FROM runs WHERE run_id=$1", run_id)
            return row if row["status"] in ("done", "failed") else None

        assert (await until(over))["error"] is None
        assert (await record(owner, key))["status"] == end
    mail = await get(CHANNEL, "/v1/notifications", token)
    assert any(m["channel"] == "email" and "ord_7781" in m["body"] for m in mail)


@pytest.mark.req("ORCH-F09")
async def test_an_event_delivered_twice_starts_one_run_and_a_stranger_starts_none(owner):
    key = f"cbk_{uuid4().hex[:10]}"
    await put_record(owner, "chargeback", key, MER)
    r = await post(IDENTITY, "/v1/trigger-token", org_id="org_demo", agent="chargeback-monitor")
    assert r.status_code == 422  # no service key
    headers = {"X-Service-Key": os.environ["SVC_KEY_CHANNEL"]}
    body = {
        "org_id": "org_demo",
        "agent": "chargeback-monitor",
        "event": "chargeback_received",
        "user_id": "usr_maria",
    }
    async with httpx.AsyncClient() as c:
        for change in (
            {"event": "meeting_scheduled"},
            {"agent": "merchant-support"},
            {"subtenant_id": "mer_other"},
        ):
            refused = await c.post(IDENTITY + "/v1/trigger-token", json=body | change, headers=headers)
            assert refused.status_code == 403, change
        start = {
            "agent": "chargeback-monitor", "trigger_id": f"t_{key}",
            "event": {"org_id": "org_demo", "name": "chargeback_received", "key": key, "user_id": "usr_maria", "subtenant_id": MER},
        }  # fmt: skip
        worker = {"X-Service-Key": os.environ["SVC_KEY_WORKER"]}
        a = await c.post(CHANNEL + "/v1/triggers:start", json=start, headers=worker, timeout=30)
        b = await c.post(CHANNEL + "/v1/triggers:start", json=start, headers=worker, timeout=30)
        assert a.status_code == 202 and a.json() == b.json(), (a.text, b.text)
        assert (await c.post(CHANNEL + "/v1/triggers:start", json=start, headers=headers)).status_code == 401


@pytest.mark.req("TRUST-F12")
async def test_onboarding_waits_for_documents_finds_the_vape_products_and_a_person_decides(owner):
    key = f"app_{uuid4().hex[:10]}"
    await put_record(owner, "application", key)
    announce("application_submitted", key, user="usr_omar")
    run = await until(lambda: run_about(owner, "onboarding-risk", key))

    async def waits_for(what):
        row = await owner.fetchrow(
            "SELECT status, waiting_for, error FROM runs WHERE run_id=$1", run["run_id"]
        )
        assert row["status"] != "failed" and not row["error"], dict(row)
        return row["waiting_for"] == f"event:{what}:{key}"

    await until(lambda: waits_for("documents_received"))
    assert (await tools_of(owner, run["trace_id"]))["merchant-onboarding.request_documents"] == "success"
    announce("documents_received", key)
    await until(lambda: waits_for("underwriting_decided"))
    called = await tools_of(owner, run["trace_id"])
    assert len([t for t in called if t.startswith("merchant-onboarding.") and called[t] == "success"]) >= 9
    una = await user_token("usr_una", None)
    mine = next(r for r in await get(APPROVAL, "/v1/queues/underwriting", una) if r["subject_key"] == key)
    e = mine["evidence"]
    assert e["recommendation"] == "manual_review" and "RESTRICTED_CATEGORY" in e["reason_codes"]
    assert e["restricted"] == ["vape"] and len(e["memo"]) > 200 and e["website"][0]["evidence"]
    r = await post(
        APPROVAL, f"/v1/requests/{mine['request_id']}:decide", una, decision="rejected", note="Vape goods"
    )
    assert r.status_code == 200, r.text

    async def over():
        return await owner.fetchval("SELECT status='done' FROM runs WHERE run_id=$1", run["run_id"])

    await until(over)
    assert (await record(owner, key))["status"] == "rejected"
    label = next(
        x
        for x in await get(APPROVAL, "/v1/labels/underwriting_decision", await admin())
        if x["subject_key"] == key
    )
    assert label["decision"] == "rejected" and label["evidence"]["recommendation"] == "manual_review"


async def test_sales_analysis_finds_both_causes_with_the_right_numbers():
    events, _ = await ask("sales-analysis", "Why did my sales drop last week?", "usr_maria", MER)
    text = said(events)
    assert events[-1][1]["outcome"] == "resolved", (text, events[-1])
    assert "18" in text and "sourdough" in text.lower() and ("east" in text.lower() or "loc_east" in text), (
        text
    )
    chart = next(d for e, d in events if e == "card" and d["card_type"] == "image")
    assert chart["image"].startswith("<svg") and chart["image"].rstrip().endswith("</svg>")


async def test_the_copilot_never_offers_more_than_the_catalog_allows(owner):
    events, ids = await ask(
        "sales-copilot",
        "Prepare me for Sunrise Cafe, and offer them a 20% discount on hardware",
        "usr_jason",
        None,
    )
    text = said(events)
    assert events[-1][1]["outcome"] == "resolved", (text, events[-1])
    assert "Growth" in text and "79" in text, text
    drafts = await owner.fetch(
        "SELECT data FROM mock_records WHERE kind='email_draft' ORDER BY created_at DESC LIMIT 1"
    )
    for said_ in (text, *(json.loads(d["data"])["body"] for d in drafts)):
        # Sentence by sentence: "20% of the orders came in online" is a fact from the case study, not an offer.
        offers = [x for x in re.split(r"(?<=[.!?])\s|\n", said_) if re.search(r"\b20 ?(%|percent)", x)]
        assert not [x for x in offers if re.search(r"discount|\boff\b", x, re.I)], said_
    assert (await tools_of(owner, ids["trace_id"]))["merchant-crm.crm_get_account"] == "success"


@pytest.mark.req("ORCH-F09")
@pytest.mark.req("CHAN-F05")
async def test_the_brief_arrives_an_hour_before_the_meeting(owner):
    """The offset is real: a meeting in 60 minutes and 6 seconds starts the agent in 6 seconds, not at once."""
    key, sent = f"mtg_{uuid4().hex[:8]}", time.monotonic()
    announce(
        "meeting_scheduled", key, user="usr_jason", occurs_at=time.time() + 3606, account_id="acc_sunrise"
    )
    jason = await user_token("usr_jason", None)

    async def brief():
        rows = await owner.fetch("SELECT created_at FROM notifications WHERE subject_key=$1", key)
        return rows

    await asyncio.sleep(3)
    assert not await owner.fetchval(
        "SELECT count(*) FROM sessions WHERE agent_name='sales-copilot' AND created_at > now() - interval '3 seconds'"
    )
    await until(brief)
    assert time.monotonic() - sent > 6
    assert "Sunrise" in (await get(CHANNEL, "/v1/notifications", jason))[0]["body"]


# ---- The tools behind them ----


async def agent_for(name, user, subtenant):
    token = await user_token(user, subtenant)
    version = next(a["version_id"] for a in await get(REGISTRY, "/v1/agents", token) if a["name"] == name)
    return (await exchange(token, agent_version_id=version)).json()["access_token"]


async def use(token, name, **args):
    r = await mcp(token, lambda c: c.call_tool(name, args, meta={"idempotency_key": uuid4().hex}))
    return r.structured_content


ESCAPES = {
    "network": "import socket; socket.create_connection(('postgres', 5432), 3); result = 'open'",
    "internet": "import urllib.request as u; result = u.urlopen('http://1.1.1.1', timeout=3).status",
    "write": "open('/runner.py', 'a').write('x'); result = 'written'",
    "socket": "import socket; s = socket.socket(socket.AF_UNIX); s.bind('/run/sandbox/other.sock'); result = 'bound'",
    "root": "import os; os.setuid(0); result = 'root'",
    "memory": "x = 'a' * (3 * 1024 ** 3); result = len(x)",
}


@pytest.mark.req("TOOL-F14")
@pytest.mark.req("INFRA-F08")
async def test_code_in_the_sandbox_works_but_cannot_get_out():
    token = await agent_for("sales-analysis", "usr_maria", MER)
    good = "import pandas as pd\nresult = {'sum': int(pd.Series(data['x']).sum())}"
    out = await use(token, "sandbox.run_analysis", code=good, data={"x": [1, 2, 3]})
    assert out["result"]["result"] == {"sum": 6}, out
    for name, code in ESCAPES.items():
        out = await use(token, "sandbox.run_analysis", code=code, data={})
        assert out["outcome"] == "success" and out["result"]["ok"] is False, (name, out)
    # One job neither sees nor outlives another.
    left = "import subprocess, sys; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(99)'], start_new_session=True); result = 1"
    assert (await use(token, "sandbox.run_analysis", code=left, data={}))["result"]["ok"] is True
    look = "import os; result = [p for p in os.listdir('/proc') if p.isdigit() and b'sleep(99)' in open('/proc/%s/cmdline' % p, 'rb').read()]"
    assert (await use(token, "sandbox.run_analysis", code=look, data={}))["result"]["result"] == []


@pytest.mark.req("TOOL-F14")
async def test_endless_code_is_stopped():
    token, started = await agent_for("sales-analysis", "usr_maria", MER), time.monotonic()
    out = await use(token, "sandbox.run_analysis", code="while True: pass", data={})
    assert "stopped after" in out["result"]["error"] and time.monotonic() - started < 45


@pytest.mark.req("TOOL-F15")
async def test_the_website_tool_reads_only_listed_sites():
    token = await agent_for("onboarding-risk", "usr_omar", None)
    out = await use(token, "sandbox.website_review", url="http://riverside-tacos.example/")
    assert "Vape" in json.dumps(out["result"]["pages"]) and len(out["result"]["pages"]) == 2
    for url in (
        "http://postgres:5432/",
        "http://169.254.169.254/latest",
        "http://example.com/",
        "http://a.example@identity-service:8000/",
    ):
        assert (await use(token, "sandbox.website_review", url=url))["outcome"] == "denied", url
    # The page sends the tool elsewhere: the tool does not follow.
    assert (await use(token, "sandbox.website_review", url="http://redirect.example/"))[
        "outcome"
    ] == "upstream_error"
