"""Rubric judges, the labeling queue and the simulated customer, against the real models and Langfuse."""

import asyncio
import json
import os
from uuid import uuid4

import httpx
import pytest
import yaml

from tests.integration.test_bakery import owner  # noqa: F401
from tests.integration.test_isolation import get
from tests.integration.test_tools import REGISTRY, post, url
from tests.integration.test_trust import DEFINITION, admin, register
from tests.integration.test_versions import EVAL, candidate, finished, served

pytestmark = pytest.mark.integration
LANGFUSE = url("PORT_LANGFUSE", 18030)


async def play(**body):
    r = await post(EVAL, "/v1/runs", await admin(), **body)
    assert r.status_code == 202, r.text
    return await finished(r.json()["run_id"])


@pytest.mark.req("EVAL-F07")
async def test_a_simulated_maria_completes_four_turns():
    out = await play(dataset="support-synthetic@latest", case_ids=["s-maria"])
    [maria] = out["results"]
    assert [t["role"] for t in maria["dialogue"]] == ["user", "assistant"] * 4
    assert len({t["content"] for t in maria["dialogue"][::2]}) == 4, maria["dialogue"]
    assert maria["passed"], (maria["failures"], maria["dialogue"])


@pytest.mark.req("EVAL-F03")
@pytest.mark.req("EVAL-F10")
async def test_judged_conversations_reach_the_labeling_queue():
    out = await play(case_ids=["dev-01", "dep-01"], judge=2)
    assert all(
        set(r["scores"]) == {"helpfulness", "groundedness", "tone", "escalation"} for r in out["results"]
    ), out
    assert out["metrics"]["judged_cases"] == 2
    queued = [
        (await post(EVAL, "/v1/labels", await admin(), run_id=out["run_id"], count=2)).json()
        for _ in range(2)
    ]
    assert [q["added"] for q in queued] == [2, 0]  # sending the same run twice adds nothing

    auth = (os.environ["LANGFUSE_PUBLIC_KEY"], os.environ["LANGFUSE_SECRET_KEY"])
    async with httpx.AsyncClient(auth=auth, base_url=LANGFUSE) as c:
        items = (
            await c.get(f"/api/public/annotation-queues/{queued[0]['queue']}/items", params={"limit": 100})
        ).json()["data"]
        trace = {}
        async with asyncio.timeout(60):
            while not trace.get("output"):
                await asyncio.sleep(1)
                r = await c.get(f"/api/public/traces/{items[0]['objectId']}")
                trace = r.json() if r.status_code == 200 else {}
        assert trace["input"]["conversation"][0]["role"] == "user" and "scores" not in trace["input"]
        # A score written by a program is not a person's label.
        body = {"traceId": items[0]["objectId"], "name": "tone", "value": 5, "dataType": "NUMERIC"}
        assert (await c.post("/api/public/scores", json=body)).status_code == 200
    report = (await get(EVAL, "/v1/calibration", await admin())).json()
    assert report["tone"]["human_labels"] == 0 and not report["tone"]["calibrated"]


@pytest.mark.req("EVAL-F06")
async def test_a_candidate_changes_nothing_about_the_agent_in_service():
    name = f"t-{uuid4().hex[:8]}"
    await register(name, "1")
    definition = yaml.safe_load(DEFINITION)
    definition["metadata"] |= {"name": name, "owner_team": "someone-else"}
    definition["risk"]["tier"] = "L0"
    r = await post(REGISTRY, "/v1/agents/versions", await admin(), semver="2", definition=definition)
    assert r.status_code == 201, r.text
    now = await served(name)
    assert (now["risk_tier"], now["owner_team"]) == ("L3", "customer-success")
    assert await candidate(name, "3")


async def test_evaluators_keep_their_own_words(owner):  # noqa: F811
    """Merchant wording rules would rewrite a simulated customer who asks for a promise."""
    sql = "SELECT findings FROM guardrail_events e JOIN agent_versions v USING (org_id, version_id) JOIN agents a USING (org_id, agent_id)"
    rows = await owner.fetch(f"{sql} WHERE a.name LIKE 'eval-%' AND checkpoint='output'")
    assert rows and not [
        r for r in rows if any(f["detector"].startswith("rule.") for f in json.loads(r["findings"]))
    ]
