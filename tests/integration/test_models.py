"""Model gateway against the real providers: Ollama for classification, OpenAI for tool use."""

import json
import os
from uuid import uuid4

import asyncpg
import httpx
import pytest

from tests.integration.test_tools import PG, agent_token, post, url, user_token

pytestmark = pytest.mark.integration
MODEL, CONTEXT = url("PORT_MODEL", 18007), url("PORT_CONTEXT", 18008)


@pytest.fixture
async def owner():
    c = await asyncpg.connect(f"postgresql://platform_owner:{os.environ['POSTGRES_PASSWORD']}@{PG}")
    yield c
    await c.close()


async def chat(token, text, capability="classify", tier="small", run_id=None, **extra):
    meta = {
        "capability": capability,
        "tier": tier,
        "run_id": run_id or f"run_{uuid4().hex}",
        "trace_id": f"trc_{uuid4().hex}",
    }
    async with httpx.AsyncClient(timeout=90) as c:
        r = await c.post(
            MODEL + "/v1/chat/completions",
            headers={"Authorization": f"Bearer {token}"},
            json={"messages": [{"role": "user", "content": text}], "metadata": meta, "max_tokens": 60}
            | extra,
        )
    return r, meta


@pytest.mark.req("GW-F01")
@pytest.mark.req("GW-F02")
@pytest.mark.req("GW-F09")
async def test_capability_picks_the_provider_and_cost_is_recorded(owner):
    token = await agent_token()
    for capability, tier, model in (
        ("classify", "small", "qwen2.5-7b"),
        ("tool_calling", "mid", "gpt-4o-mini"),
    ):
        r, meta = await chat(token, "Reply with the word ok.", capability, tier)
        assert r.status_code == 200, r.text
        row = await owner.fetchrow("SELECT * FROM cost_records WHERE run_id=$1", meta["run_id"])
        assert row["model"] == model and row["tokens_in"] > 0 and row["team"] == "customer-success"
        assert (row["cost_usd"] > 0) == (model == "gpt-4o-mini")


@pytest.mark.req("GW-F08")
async def test_provider_never_sees_a_bank_number():
    r, _ = await chat(await agent_token(), "Repeat this exactly: account 000123456789", "tool_calling", "mid")
    text = r.json()["choices"][0]["message"]["content"]
    assert "000123456789" not in text and "ACCOUNT" in text.upper()


@pytest.mark.req("GW-F03")
async def test_budget_stops_the_run(owner):
    token, run = await agent_token(), f"run_{uuid4().hex}"
    await owner.execute(
        "INSERT INTO cost_records (org_id,record_id,agent_id,version_id,team,run_id,model,tokens_in,tokens_out,cost_usd,latency_ms)"
        " SELECT v.org_id, $1, v.agent_id, v.version_id, 't', $1, 'm', 1, 1, 0.25, 1 FROM agent_versions v JOIN agents a USING (org_id, agent_id) WHERE a.name='merchant-support' AND v.org_id='org_demo' AND v.stage='live'",
        run,
    )
    r, _ = await chat(token, "hi", run_id=run)
    assert (r.status_code, r.json()["code"]) == (402, "BUDGET_EXCEEDED")
    await owner.execute("DELETE FROM cost_records WHERE run_id=$1", run)


async def test_only_agents_with_a_matching_policy_get_a_model():
    assert (await chat(await user_token(), "hi"))[0].status_code == 403
    assert (await chat(await agent_token(), "hi", "reasoning", "large"))[0].status_code == 403


@pytest.mark.req("CTX-F01")
@pytest.mark.req("CTX-F10")
async def test_context_uses_pinned_prompt_branch_tools_and_is_logged(owner):
    token, trace = await agent_token(), f"trc_{uuid4().hex}"
    version = await owner.fetchval(
        "SELECT v.version_id FROM agent_versions v JOIN agents a USING (org_id, agent_id) WHERE a.name='merchant-support' AND v.org_id='org_demo' AND v.stage='live'"
    )
    body = {
        "org_id": "org_demo",
        "subtenant_id": "mer_maria_bakery",
        "trace_id": trace,
        "agent_version_id": version,
        "run_id": "run_x",
        "step": "device.1",
        "branch": "device",
        "prompt": "system",
        "query": "acct 000123456789",
    }
    r = (await post(CONTEXT, "/v1/context:assemble", token, **body)).json()
    assert not any("deposit" in t["name"] or "risk" in t["name"] for t in r["tools"]) and len(r["tools"]) == 5
    admin = await user_token("usr_admin", None)
    async with httpx.AsyncClient() as c:
        q = {"trace_id": trace, "step": "device.1"}
        snap = (
            await c.get(CONTEXT + "/v1/snapshots", params=q, headers={"Authorization": f"Bearer {admin}"})
        ).json()
        assert (
            await c.get(CONTEXT + "/v1/snapshots", params=q, headers={"Authorization": f"Bearer {token}"})
        ).status_code == 403
    assert snap[0]["messages"] == r["messages"] and "000123456789" not in json.dumps(snap)
    other = body | {"subtenant_id": "mer_other"}
    assert (await post(CONTEXT, "/v1/context:assemble", token, **other)).status_code == 403


@pytest.mark.req("CTX-F02")
async def test_prompt_versions_are_immutable_and_pinned():
    admin = await user_token("usr_admin", None)
    name = f"p-{uuid4().hex[:8]}"
    assert (
        await post(CONTEXT, "/v1/prompts", admin, name=name, version="1", template="a")
    ).status_code == 201
    assert (
        await post(CONTEXT, "/v1/prompts", admin, name=name, version="1", template="a")
    ).status_code == 201
    assert (
        await post(CONTEXT, "/v1/prompts", admin, name=name, version="1", template="b")
    ).status_code == 409
    assert (
        await post(CONTEXT, "/v1/prompts", await user_token(), name=name, version="2", template="b")
    ).status_code == 403


@pytest.mark.req("GW-F04")
async def test_provider_outage_falls_back_within_the_request(owner):
    await owner.execute(
        "INSERT INTO model_catalog (org_id, model_id, provider, tier, capabilities, residency, allowed_uses, priority)"
        " VALUES ('org_demo', 'down-model', 'openai', 'mid', '{tool_calling}', '{US}', '{merchant_confidential}', 1)"
    )
    await owner.execute("UPDATE model_catalog SET status='retired' WHERE model_id='gpt-4o-mini'")
    try:
        r, meta = await chat(await agent_token(), "Reply with the word ok.", "tool_calling", "mid")
        assert r.status_code == 200, r.text
        assert (
            await owner.fetchval("SELECT model FROM cost_records WHERE run_id=$1", meta["run_id"])
            == "qwen2.5-7b"
        )
    finally:
        await owner.execute("DELETE FROM model_catalog WHERE model_id='down-model'")
        await owner.execute("UPDATE model_catalog SET status='active' WHERE model_id='gpt-4o-mini'")
