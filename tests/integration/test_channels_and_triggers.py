"""The same answer on every channel, agents that start by the clock, and decisions that need two people (M7)."""

import json
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
import yaml

from tests.integration.test_bakery import CHANNEL
from tests.integration.test_definitions import PROVISIONING
from tests.integration.test_developer_tools import in_service, made
from tests.integration.test_sample_agents import get, owner, put_record, run_about, until  # noqa: F401
from tests.integration.test_tools import APPROVAL, EVAL_URL, REGISTRY, post, user_token
from tests.integration.test_trust import admin, verified_admin

pytestmark = pytest.mark.integration
COPILOT = Path("packs/merchant/agents/sales-copilot.yaml").read_text()


async def first_question(channel):
    """What a person sees when the agent wants to update their reader."""
    token = await user_token()
    r = await post(
        CHANNEL, "/v1/messages", token, text="My reader dev_flex_2 keeps disconnecting", channel=channel
    )
    assert r.status_code == 202, r.text
    headers = {"Authorization": f"Bearer {token}"}
    async with (
        httpx.AsyncClient(timeout=90) as c,
        c.stream("GET", f"{CHANNEL}/v1/streams/{r.json()['session_id']}", headers=headers) as s,
    ):
        seen, event = [], None
        async for line in s.aiter_lines():
            if line.startswith("event: "):
                event = line[7:]
            elif line.startswith("data: "):
                seen.append((event, json.loads(line[6:])))
                if event in ("confirmation_request", "done") or "request_id" in seen[-1][1]:
                    return seen


@pytest.mark.req("CHAN-F04")
async def test_a_card_on_the_device_is_text_on_the_phone(owner):  # noqa: F811
    await owner.execute(
        "UPDATE mock_devices SET firmware='4.1', bluetooth_drops_today=14 WHERE device_id='dev_flex_2'"
    )
    device, sms = await first_question("clover_device"), await first_question("sms")
    event, asked = device[-1]
    assert event == "confirmation_request" and asked["options"]
    event, asked = sms[-1]
    assert (
        event == "text"
        and "Reply YES" in asked["text"]
        and not {"card", "confirmation_request"} & {e for e, _ in sms}
    )


@pytest.mark.req("ORCH-F09")
async def test_an_agent_starts_by_the_clock(owner):  # noqa: F811
    name = f"clock-{uuid4().hex[:8]}"
    m = await made(
        "support", name, flow=[{"id": "end", "type": "answer", "text": "The daily check is done."}]
    )
    m["definition"]["triggers"] = {"schedules": ["* * * * *"]}
    body = {k: m[k] for k in ("definition", "prompts", "dataset")}
    r = (await post(PROVISIONING, "/v1/drafts", await admin(), **body)).json()
    assert not r["valid"] and "no account here" in r["problems"][0]["message"], r
    m["definition"]["metadata"]["accountable_user"] = "usr_admin@demo.example"
    version = await in_service(**{k: m[k] for k in ("definition", "prompts", "dataset")})

    async def ran():
        return await owner.fetchval("SELECT status='done' FROM runs WHERE version_id=$1", version)

    try:
        await until(ran, seconds=190)  # a new schedule is noticed within a minute and is due within another
    finally:
        r = await post(
            REGISTRY,
            f"/v1/agents/{name}/status",
            await verified_admin(),
            status="retired",
            reason="only a test",
        )
        assert r.status_code == 200, r.text


@pytest.mark.req("TRUST-F12")
async def test_a_large_volume_needs_two_underwriters_and_the_decision_becomes_test_data(owner):  # noqa: F811
    from scripts.announce import announce

    key = f"app_{uuid4().hex[:10]}"
    await put_record(
        owner,
        "application",
        key,
        missing=[],
        expected_volume_usd=300_000,
        website="http://clean-bakery.example/",
        risk_band="low",
    )
    announce("application_submitted", key, user="usr_omar")
    una, victor = await user_token("usr_una", None), await user_token("usr_victor", None)

    async def asked():
        return next(
            (r for r in await get(APPROVAL, "/v1/queues/underwriting", una) if r["subject_key"] == key), None
        )

    request = await until(asked)
    assert request["evidence"]["recommendation"] == "approve"
    path = f"/v1/requests/{request['request_id']}:decide"
    r = await post(APPROVAL, path, una, decision="approved")
    assert r.json()["status"] == "needs_second_approval"
    assert (
        await post(APPROVAL, path, una, decision="approved")
    ).status_code == 403  # not the same person twice
    assert (await post(APPROVAL, path, victor, decision="approved")).json()["status"] == "approved"
    run = await run_about(owner, "onboarding-risk", key)

    async def over():
        return await owner.fetchval("SELECT status='done' FROM runs WHERE run_id=$1", run["run_id"])

    await until(over)
    body = {"action": "underwriting_decision", "favourable": ["approve", "approve_with_conditions"]}
    first = await post(EVAL_URL, "/v1/datasets/decisions", await admin(), **body)
    assert first.status_code == 201 and first.json()["cases"] >= 1 and 0 < first.json()["agreement"] <= 1, (
        first.text
    )
    again = await post(EVAL_URL, "/v1/datasets/decisions", await admin(), **body)
    assert again.json()["dataset"] == first.json()["dataset"]  # nothing new was decided, so no new version


PAGES = [
    "agents", "tools", "collections", "prompts", "templates", "runs", "intakes", "reviews/pending", "portfolio", "playground/scenarios",
    "datasets", "incidents",
]  # fmt: skip


@pytest.mark.req("DEV-F08")
@pytest.mark.req("DEV-F09")
async def test_the_builder_pages_make_and_deploy_the_sales_copilot():
    """The same calls that the builder page makes, through the portal's own address."""
    token = await admin()
    for path in PAGES:
        assert isinstance(await get(CHANNEL, f"/v1/portal/{path}", token), list), path
    d = yaml.safe_load(COPILOT)
    d["metadata"]["name"] = name = f"copilot-{uuid4().hex[:6]}"
    text = yaml.safe_dump(d, sort_keys=False)
    draft = (await post(CHANNEL, "/v1/portal/drafts", token, text=text)).json()
    assert draft["valid"] and draft["version_id"], draft
    async with httpx.AsyncClient(timeout=200) as c:
        head = {"Authorization": f"Bearer {token}"}
        ask = {
            "versions": [draft["version_id"]],
            "text": "Prep me for Sunrise Cafe",
            "scenario": "SCN-COPILOT",
            "role": "sales_rep",
        }
        [out] = (await c.post(CHANNEL + "/v1/portal/playground", json=ask, headers=head)).json()
    assert out["outcome"] == "resolved" and "grow" in out["answer"].lower(), out
    r = (await post(CHANNEL, "/v1/portal/definitions:apply", token, text=text)).json()
    assert r["status"] == "waiting_for_evals" and r["version_id"] == draft["version_id"], (
        r
    )  # exactly what was tried
    body = {"definition": d, "bypass_reason": "only a test of the builder"}
    assert (await post(PROVISIONING, "/v1/definitions:apply", await verified_admin(), **body)).json()[
        "status"
    ] == "done"
    assert name in [a["name"] for a in await get(CHANNEL, "/v1/portal/agents", token)]
    assert (
        await post(CHANNEL, "/v1/portal/definitions:schema", token)
    ).status_code == 404  # only listed paths
