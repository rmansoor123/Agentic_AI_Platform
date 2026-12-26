"""Experiments with rollback, daily grades, grouped complaints and the nightly jobs (M5)."""

import asyncio
import io
import os
import subprocess
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pyarrow.parquet as pq
import pytest
import yaml

from tests.integration.test_bakery import CHANNEL, owner, stored, talk  # noqa: F401
from tests.integration.test_isolation import get
from tests.integration.test_observability import FINOPS, agent
from tests.integration.test_tools import REGISTRY, post, url, user_token
from tests.integration.test_trust import DEFINITION, SKIP, STACK, admin, switch, verified_admin

pytestmark = pytest.mark.integration
EVAL = url("PORT_EVAL", 18010)


async def job(base, name, key=None, **params):
    headers = {"X-Service-Key": key or os.environ["SVC_KEY_WORKER"]}
    async with httpx.AsyncClient(timeout=170) as c:
        return await c.post(f"{base}/v1/jobs/{name}", headers=headers, params=params)


async def candidate(name, semver="2"):
    definition = yaml.safe_load(DEFINITION)
    definition["metadata"]["name"] = name
    r = await post(REGISTRY, "/v1/agents/versions", await admin(), semver=semver, definition=definition)
    assert r.status_code == 201, r.text
    return r.json()["version_id"]


async def ran(owner, version, count, seconds, **columns):  # noqa: F811
    """Made-up finished conversations of a throwaway version."""
    values = {"status": "done", "outcome": "resolved", "error": None} | columns
    await owner.execute(
        "INSERT INTO runs (org_id, run_id, session_id, user_id, version_id, trace_id, envelope, status, outcome, error, answered_at)"
        " SELECT 'org_demo', 'run_' || gen_random_uuid(), 's', 'u', $1, 'trc_' || gen_random_uuid(), '{}', $4, $5, $6, now() + make_interval(secs => $3)"
        " FROM generate_series(1, $2)",
        version,
        count,
        float(seconds),
        *values.values(),
    )


async def experiment(experiment_id):
    rows = (await get(EVAL, "/v1/experiments", await admin())).json()
    return next(r for r in rows if r["experiment_id"] == experiment_id)


async def share(name):
    agents = (await get(REGISTRY, "/v1/agents", await admin())).json()
    return next(a for a in agents if a["name"] == name)


@pytest.mark.req("EVAL-F09")
async def test_a_canary_at_10_percent_rolls_itself_back_when_it_misses_its_target(owner):  # noqa: F811
    name, first = await agent("canary")
    second = await candidate(name)
    body = {"mode": "canary", "agent_version_id": second, "percent": 10}
    refused = await post(EVAL, "/v1/experiments", await admin(), **body)
    assert refused.status_code == 403 and "evals" in refused.text  # no eval, no traffic
    r = await post(EVAL, "/v1/experiments", await verified_admin(), **body, bypass_reason=SKIP)
    assert r.status_code == 202, r.text
    assert (await share(name))["canary"] == {"version_id": second, "percent": 10}
    again = await post(EVAL, "/v1/experiments", await verified_admin(), **body, bypass_reason=SKIP)
    assert again.status_code == 409
    try:
        await ran(owner, second, 5, 2)  # healthy: it stays
        await asyncio.sleep(12)
        assert (await share(name))["canary"]
        # Switching the agent off and on again must not leave the trial running with nobody watching it.
        assert (await switch("agent", name, True)).status_code == 200
        await asyncio.sleep(12)
        assert (await switch("agent", name, False)).status_code == 200
        assert (await experiment(r.json()["experiment_id"]))["status"] == "running"
        await ran(owner, second, 6, 20)  # now slower than the 8 s target
        async with asyncio.timeout(40):
            while (x := await experiment(r.json()["experiment_id"]))["status"] == "running":
                await asyncio.sleep(1)
        assert x["status"] == "rolled_back" and "target is 8 s" in x["reason"]
        now = await share(name)
        assert now["canary"] is None and now["version_id"] == first
        incidents = (await get(FINOPS, "/v1/incidents", await admin())).json()
        assert [i["alert"] for i in incidents if i["agent"] == name][:1] == ["CanaryRolledBack"]
        logged = "SELECT count(*) FROM audit_log WHERE kind='experiments' AND record_id=$1"
        assert await owner.fetchval(logged, x["experiment_id"]) == 2
    finally:
        await owner.execute("DELETE FROM runs WHERE version_id=$1", second)


@pytest.mark.req("EVAL-F09")
async def test_switching_off_the_version_on_trial_ends_the_trial_for_good():
    name, _ = await agent("cut")
    second = await candidate(name)
    body = {"mode": "canary", "agent_version_id": second, "percent": 10, "bypass_reason": SKIP}
    r = await post(EVAL, "/v1/experiments", await verified_admin(), **body)
    assert (await switch("version", second, True)).status_code == 200
    try:
        async with asyncio.timeout(40):
            while (await experiment(r.json()["experiment_id"]))["status"] == "running":
                await asyncio.sleep(1)
    finally:
        assert (await switch("version", second, False)).status_code == 200
    assert (await share(name))["canary"] is None  # usable again, but nobody is sent to it


@pytest.mark.req("EVAL-F09")
async def test_an_ab_test_compares_both_and_a_person_promotes(owner):  # noqa: F811
    name, first = await agent("ab")
    second = await candidate(name)
    body = {"mode": "ab", "agent_version_id": second, "percent": 50, "bypass_reason": SKIP}
    r = await post(EVAL, "/v1/experiments", await verified_admin(), **body)
    experiment_id = r.json()["experiment_id"]
    try:
        await ran(owner, second, 40, 1)
        await ran(owner, first, 40, 1, outcome="escalated")
        result = (await experiment(experiment_id))["result"]
        assert (result["resolved"]["a"], result["resolved"]["b"]) == (1.0, 0.0)
        assert result["resolved"]["p_value"] < 0.001
        # Promotion needs passed evals too, and this version has none.
        end = await post(EVAL, f"/v1/experiments/{experiment_id}/finish", await admin(), promote=True)
        assert end.status_code == 403
        end = await post(EVAL, f"/v1/experiments/{experiment_id}/finish", await admin(), promote=False)
        assert end.json()["status"] == "stopped" and (await share(name))["canary"] is None
    finally:
        await owner.execute("DELETE FROM runs WHERE version_id = ANY($1)", [first, second])


@pytest.mark.req("EVAL-F09")
@pytest.mark.req("EVAL-F08")
@pytest.mark.req("EVAL-F11")
async def test_real_conversations_are_graded_grouped_and_replayed_in_the_shadow(owner):  # noqa: F811
    maria = await user_token()
    asked = [
        "My card reader keeps disconnecting, please help.",
        "The card reader disconnects all the time, can you help?",
    ]
    traces = []
    for text in asked:
        _, ids = await talk(text)
        traces.append(ids["trace_id"])
        for kind, value in (("thumbs", "down"), ("correction", "The reader was already on the new firmware")):
            sent = await post(
                CHANNEL, "/v1/feedback", maria, trace_id=ids["trace_id"], type=kind, value=value
            )
            assert sent.status_code == 201
    done = await job(EVAL, "online-evals")
    assert done.status_code == 200, done.text
    scored = await owner.fetch("SELECT points, scores FROM online_scores WHERE org_id='org_demo'")
    assert 1 <= len(scored) and all(0 <= r["points"] <= 100 for r in scored)
    # Doing the job twice does not grade or group anything twice.
    assert (await job(EVAL, "online-evals")).json()["grouped"] == 0
    groups = (await get(EVAL, "/v1/candidates", await admin())).json()
    [mine] = [g for g in groups if set(traces) & set(g["trace_ids"])]
    assert set(traces) <= set(mine["trace_ids"]) and {"correction", "thumbs down"} <= set(mine["sources"])
    assert "reader" in mine["example"]
    r = await post(EVAL, f"/v1/candidates/{mine['candidate_id']}", await admin(), accept=True)
    assert "reader" in r.json()["draft_case"]["conversation"][0]["content"]
    assert (await job(EVAL, "online-evals", key="wrong")).status_code == 403

    calls = "SELECT count(*) FROM mock_cases"
    before = await owner.fetchval(calls)
    second = await candidate("merchant-support", f"shadow-{uuid4().hex[:6]}")
    body = {"mode": "shadow", "agent_version_id": second, "conversations": 2}
    r = await post(EVAL, "/v1/experiments", await admin(), **body)  # needs no scorecard: nobody sees it
    assert r.status_code == 202, r.text
    assert (await share("merchant-support"))["canary"] is None
    async with asyncio.timeout(120):
        while (x := await experiment(r.json()["experiment_id"]))["status"] == "running":
            await asyncio.sleep(1)
    assert x["status"] == "done" and 0 <= x["result"]["same_outcome"] <= 1
    assert x["result"]["new"]["cases"] == x["result"]["in_service"]["cases"] >= 1
    assert await owner.fetchval(calls) == before


@pytest.mark.req("EVAL-F08")
async def test_a_drop_of_three_points_raises_an_alert(owner):  # noqa: F811
    name = f"drift-{uuid4().hex[:8]}"
    await owner.execute(
        "INSERT INTO online_scores (org_id, trace_id, agent, version_id, day, scores, points)"
        " SELECT 'org_demo', $1 || g, $1, 'v', current_date - (g % 4), '{}', CASE WHEN g % 4 = 0 THEN 86 ELSE 90 END FROM generate_series(1, 24) g",
        name,
    )
    try:
        async with asyncio.timeout(100):
            while True:
                rows = (await get(FINOPS, "/v1/incidents", await admin())).json()
                found = next((i for i in rows if (i["agent"], i["alert"]) == (name, "QualityDropped")), None)
                if found:
                    break
                await asyncio.sleep(2)
        assert "4.0 points" in found["summary"]
    finally:
        await owner.execute("DELETE FROM online_scores WHERE agent=$1", name)


@pytest.mark.req("OBS-F08")
async def test_the_daily_export_is_parquet_without_message_text(owner):  # noqa: F811
    _, ids = await talk("My card reader keeps disconnecting.")
    day = datetime.now(UTC).date()
    done = await job(FINOPS, "export", day=str(day))
    assert done.status_code == 200 and done.json()["traces"] >= 1 and done.json()["costs"] >= 1, done.text
    read = "mc alias set l http://127.0.0.1:9000 $MINIO_ROOT_USER $MINIO_ROOT_PASSWORD >/dev/null && mc cat l/exports/"
    tables = {}
    for name in ("traces", "costs"):
        out = await asyncio.to_thread(
            subprocess.run,
            ["docker", "exec", "-e", "MC_CONFIG_DIR=/tmp/mc", f"{STACK}-minio-1", "sh", "-c", f"{read}org_demo/{name}/date={day}/part-0.parquet"],
            capture_output=True, check=True,
        )  # fmt: skip
        tables[name] = pq.read_table(io.BytesIO(out.stdout))
    [mine] = [r for r in tables["traces"].to_pylist() if r["trace_id"] == ids["trace_id"]]
    assert mine["agent"] == "merchant-support" and "tool_calls" in mine
    assert not {"answer", "envelope", "user_id", "subtenant_id"} & set(tables["traces"].column_names)
    assert sum(r["cost_usd"] for r in tables["costs"].to_pylist()) > 0


@pytest.mark.req("TRUST-F24")
async def test_what_is_past_its_date_is_deleted_and_the_rest_stays(owner):  # noqa: F811
    old, new = f"old-{uuid4().hex}", f"new-{uuid4().hex}"
    await owner.execute(
        "INSERT INTO sessions (org_id, session_id, user_id, channel, agent_name) VALUES ('org_demo','s','u','web_chat','x') ON CONFLICT DO NOTHING"
    )
    for key, days in ((old, 800), (new, 5)):
        await owner.execute(
            "INSERT INTO messages (org_id, message_id, session_id, trace_id, role, content, created_at) VALUES ('org_demo',$1,'s',$1,'user','x', now() - make_interval(days => $2))",
            key, days,
        )  # fmt: skip
        await owner.execute(
            "INSERT INTO runs (org_id, run_id, session_id, user_id, version_id, trace_id, envelope, status, answer, created_at, updated_at)"
            " VALUES ('org_demo',$1,'s','u','v',$1,'{\"a\":1}','done','text', now() - make_interval(days => $2), now() - make_interval(days => $2))",
            key, days,
        )  # fmt: skip
        await owner.execute(
            "INSERT INTO feedback_events (org_id, event_id, trace_id, user_id, type, value, created_at) VALUES ('org_demo',$1,$1,'u','thumbs','up', now() - make_interval(days => $2))",
            key, days,
        )  # fmt: skip
    audited = await owner.fetchval("SELECT count(*) FROM audit_log")
    done = await job(FINOPS, "retention")
    assert done.status_code == 200, done.text
    assert done.json()["conversation_text"] >= 2 and done.json()["feedback"] >= 1
    try:
        for table, key in (("messages", "message_id"), ("feedback_events", "event_id")):
            left = await owner.fetch(
                f"SELECT {key} AS k FROM {table} WHERE {key} = ANY($1)",
                [old, new],
            )
            assert [r["k"] for r in left] == [new], table
        runs = {
            r["run_id"]: r
            for r in await owner.fetch(
                "SELECT run_id, answer, envelope FROM runs WHERE run_id = ANY($1)", [old, new]
            )
        }
        assert runs[old]["answer"] is None and runs[old]["envelope"] == "{}" and runs[new]["answer"] == "text"
        # The audit log only grew, by the note that says what was deleted.
        assert await owner.fetchval("SELECT count(*) FROM audit_log") > audited
        with pytest.raises(Exception, match="at least one day"):
            await owner.fetchval("SELECT purge_kind('org_demo', 'messages', 0)")
    finally:
        await owner.execute("DELETE FROM runs WHERE run_id = ANY($1)", [old, new])


@pytest.mark.req("TRUST-F24")
async def test_the_nightly_jobs_are_scheduled_in_temporal():
    show = ["docker", "exec", f"{STACK}-temporal-1", "sh", "-c", "temporal --address $(hostname -i):7233 schedule list -o json"]  # fmt: skip
    out = await asyncio.to_thread(subprocess.run, show, capture_output=True, text=True, check=True)
    for name in ("online-evals", "export", "retention"):
        assert f"daily-{name}" in out.stdout
