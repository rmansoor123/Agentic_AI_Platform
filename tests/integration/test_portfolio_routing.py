"""Portfolio, reports, cached answers, cascade routing and two-person approval, on the running stack (M5)."""

import time
from uuid import uuid4

import httpx
import pytest
import yaml

from tests.integration.test_isolation import get
from tests.integration.test_live_quality import ran
from tests.integration.test_memory import MEMORY, clean, search  # noqa: F401
from tests.integration.test_models import chat, owner  # noqa: F401
from tests.integration.test_observability import FINOPS, agent, spend
from tests.integration.test_portal import CHANNEL, PORTAL
from tests.integration.test_tools import agent_token, exchange, post, user_token
from tests.integration.test_trust import DEFINITION, admin

pytestmark = pytest.mark.integration

# Six random digits would look like an account number, which the privacy filter rightly refuses.
LETTERS = str.maketrans("0123456789", "ghijklmnop")


async def acting(version):
    return (await exchange(await user_token(), agent_version_id=version)).json()["access_token"]


def models(**router):
    m = yaml.safe_load(DEFINITION)["models"]
    return m | {"router": m["router"] | router}


async def ask(token, text, system, **extra):
    messages = [{"role": "system", "content": system}, {"role": "user", "content": text}]
    r, meta = await chat(token, text, messages=messages, **extra)
    assert r.status_code == 200, r.text
    return r.json(), meta


@pytest.mark.req("GW-F07")
async def test_a_general_question_is_answered_from_the_cache_and_a_personal_one_never(owner):  # noqa: F811
    _, version = await agent("cache", models=models(cache="generic"))
    token, system = await acting(version), f"Answer in one short sentence. {uuid4().hex[:3]}"
    first, meta = await ask(token, "How long do card deposits take to arrive?", system)
    assert "cache" not in first
    again, meta = await ask(token, "How long do card deposits take  to arrive?", system)
    assert again["cache"] == "exact" and again["choices"] == first["choices"]
    assert await owner.fetchval("SELECT count(*) FROM cost_records WHERE run_id=$1", meta["run_id"]) == 0
    alike, _ = await ask(token, "How long does a card deposit take to arrive?", system)
    assert alike["cache"] == "semantic"
    other, _ = await ask(token, "How do I change the paper in the printer?", system)
    assert "cache" not in other
    for _ in range(2):
        mine, _ = await ask(token, "How long does my deposit take to arrive?", system)
        assert "cache" not in mine
    # An agent whose definition does not ask for it gets no cache, whatever the request says.
    plain = await agent_token()
    for _ in range(2):
        out, _ = await ask(plain, "How long do card deposits take to arrive?", system)
        assert "cache" not in out


@pytest.mark.req("GW-F06")
@pytest.mark.req("GW-F11")
async def test_an_unsure_local_model_hands_over_to_a_better_one(owner):  # noqa: F811
    _, version = await agent("cascade", models=models(cascade={"to": "mid", "below": 0.7}))
    token = await acting(version)
    says = 'Reply with exactly this JSON and nothing else: {{"answer": "ok", "confidence": {}}}'
    for value, used in ((0.95, ["qwen2.5-7b"]), (0.2, ["qwen2.5-7b", "gpt-4o-mini"])):
        out, meta = await ask(token, "go", says.format(value), response_format={"type": "json_object"})
        rows = await owner.fetch(
            "SELECT model FROM cost_records WHERE run_id=$1 ORDER BY created_at", meta["run_id"]
        )
        assert [r["model"] for r in rows] == used, out
        assert out.get("escalated_to") == ("mid" if len(used) == 2 else None)


@pytest.mark.req("REG-F04")
@pytest.mark.req("REG-F06")
@pytest.mark.req("OPS-F03")
async def test_the_portfolio_shows_value_cost_goals_and_exports(owner):  # noqa: F811
    name, version = await agent("folio")
    try:
        await ran(owner, version, 30, 2)
        await spend(owner, version, 1.5)
        rows = (await get(CHANNEL, PORTAL + "portfolio", await admin())).json()
        mine = next(r for r in rows if r["agent"] == name)
        assert (mine["conversations"], mine["containment_rate"], mine["live_usd"]) == (30, 1.0, 1.5)
        assert mine["cost_per_resolved_case"] == 0.05 and mine["latency_ok"] is True
        assert mine["recommendation"] == "wait" and mine["value_usd"] is None  # nobody said what it is worth
        real = next(r for r in rows if r["agent"] == "merchant-support")
        assert real["value_basis"] and real["recommendation"] in ("scale", "fix", "retire", "wait")
        assert real["slos"]["latency_p95_s"] == 8 and real["budgets"]["monthly_usd"] == 2000
        assert "containment_rate" in real["kpis"]
        async with httpx.AsyncClient(headers={"Authorization": f"Bearer {await admin()}"}) as c:
            sheet = await c.get(CHANNEL + PORTAL + "portfolio", params={"format": "csv"})
            assert "attachment" in sheet.headers["content-disposition"] and name in sheet.text
            text = (await c.get(CHANNEL + PORTAL + "portfolio", params={"format": "md"})).text
        assert text.startswith("| month | agent |") and f"| {name} |" in text
        assert (await get(FINOPS, "/v1/portfolio", await user_token())).status_code == 403
    finally:
        for table_ in ("runs", "cost_records"):
            await owner.execute(f"DELETE FROM {table_} WHERE version_id=$1", version)


@pytest.mark.req("REG-F04")
async def test_the_portfolio_counts_returning_users_and_stays_quick_with_many_runs(owner):  # noqa: F811
    name, version = await agent("many")
    add = (
        "INSERT INTO runs (org_id, run_id, session_id, user_id, version_id, trace_id, envelope, status, outcome, created_at, answered_at)"
        " SELECT 'org_demo', 'run_' || gen_random_uuid(), $2 || n, $3 || n, $1, 'trc_' || gen_random_uuid(), '{}', 'done', $4,"
        " now() - make_interval(secs => $5), now() FROM generate_series(1, $6::int) n"
    )
    try:
        await owner.execute(add, version, "first", "u", "resolved", 60.0, 3000)
        await owner.execute(
            add, version, "first", "u", "resolved", 50.0, 100
        )  # the same conversation goes on
        await owner.execute(add, version, "second", "u", "escalated", 30.0, 300)  # 300 people come back
        started = time.monotonic()
        rows = (await get(CHANNEL, PORTAL + "portfolio", await admin())).json()
        assert time.monotonic() - started < 3
        mine = next(r for r in rows if r["agent"] == name)
        assert mine["conversations"] == 3400
        # Users 1-100 have two solved turns each before they return, users 101-300 one.
        assert mine["repeat_contact_7d"] == round(400 / 3100, 3)
    finally:
        await owner.execute("DELETE FROM runs WHERE version_id=$1", version)


@pytest.mark.req("MEM-F10")
async def test_a_way_of_working_needs_a_second_administrator(clean):  # noqa: F811
    text = f"Offer to restart the reader before anything else {uuid4().hex[:6].translate(LETTERS)}"
    name, version = await agent(
        "ways", memory=yaml.safe_load(DEFINITION)["memory"] | {"types": ["procedural"]}
    )
    body = {"text": text, "type": "procedural", "scope": "agent", "scope_id": name, "source_user": "usr_x"}
    r = await post(MEMORY, "/v1/memories", await admin(), **body)
    memory_id = r.json()["memory_id"]
    assert r.json()["status"] == "proposed"
    token, path = await acting(version), f"/v1/memories/{memory_id}/review"
    assert text not in await search(token, "restart the reader")
    assert (await post(MEMORY, path, await admin(), approve=True)).status_code == 403  # the proposer
    assert (await post(MEMORY, path, await user_token(), approve=True)).status_code == 403
    second = await user_token("usr_ada", None)
    waiting = (await get(CHANNEL, PORTAL + "memories/proposed", second)).json()
    assert text in [w["content"] for w in waiting]
    r = await post(CHANNEL, f"{PORTAL}memories/{memory_id}/review", second, approve=True)
    assert r.json()["status"] == "approved"
    assert text in await search(token, "restart the reader")
    kinds = await clean.fetch(
        "SELECT kind FROM audit_events WHERE detail->>'memory_id'=$1 ORDER BY created_at", memory_id
    )
    assert [k["kind"] for k in kinds] == ["memory.proposed", "memory.approved"]
