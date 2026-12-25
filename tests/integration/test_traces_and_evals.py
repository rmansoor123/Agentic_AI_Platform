import asyncio
import json
import os

import httpx
import pytest
from ulid import ULID

from tests.integration.test_bakery import MARIA, owner, talk  # noqa: F401 - owner is a fixture
from tests.integration.test_tools import post, url, user_token

pytestmark = pytest.mark.integration
LANGFUSE, EVAL = url("PORT_LANGFUSE", 18030), url("PORT_EVAL", 18010)


@pytest.mark.req("OBS-F01")
@pytest.mark.req("OBS-F02")
@pytest.mark.req("OBS-F03")
async def test_one_trace_covers_the_run_and_hides_pii(owner):  # noqa: F811
    _, ids = await talk(MARIA)
    trace = int(ULID.from_str(ids["trace_id"].removeprefix("trc_"))).to_bytes(16, "big").hex()
    wanted = {
        "channel clover_device",
        "invoke_agent merchant-support",
        "step route",
        "chat qwen2.5-7b",
        "chat gpt-4o-mini",
        "assemble_context router",
        "merchant-devices.push_firmware_update",
        "merchant-cases.create_risk_case",
        "step merge",
    }
    auth, names, body = (os.environ["LANGFUSE_PUBLIC_KEY"], os.environ["LANGFUSE_SECRET_KEY"]), set(), {}
    async with httpx.AsyncClient(auth=auth) as c:
        for _ in range(45):
            r = await c.get(f"{LANGFUSE}/api/public/traces/{trace}")
            body = r.json() if r.status_code == 200 else {}
            names = {o["name"] for o in body.get("observations", [])}
            if wanted <= names:
                break
            await asyncio.sleep(1)
    assert wanted <= names, wanted - names
    assert "000123456789" not in json.dumps(body)
    chat = next(o for o in body["observations"] if o["name"] == "chat gpt-4o-mini")
    assert "untrusted_data" in json.dumps(
        [o["input"] for o in body["observations"] if o["name"] == "chat gpt-4o-mini"]
    )
    assert chat["type"] == "GENERATION"


@pytest.mark.req("EVAL-F01")
async def test_eval_runs_from_the_api():
    admin = await user_token("usr_admin", None)
    assert (await post(EVAL, "/v1/runs", await user_token())).status_code == 403
    run = (await post(EVAL, "/v1/runs", admin, case_ids=["dep-05", "amb-01"])).json()["run_id"]
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {admin}"}) as c:
        for _ in range(90):
            out = (await c.get(f"{EVAL}/v1/runs/{run}")).json()
            if out["status"] != "running":
                break
            await asyncio.sleep(1)
    assert out["status"] == "done" and out["metrics"]["cases"] == 2, out
    assert out["metrics"]["task_success"] == 1, out["results"]


@pytest.mark.req("ORCH-F06")
async def test_branches_overlap_in_time(owner):  # noqa: F811
    _, ids = await talk(MARIA)
    trace = int(ULID.from_str(ids["trace_id"].removeprefix("trc_"))).to_bytes(16, "big").hex()
    auth, steps = (os.environ["LANGFUSE_PUBLIC_KEY"], os.environ["LANGFUSE_SECRET_KEY"]), {}
    async with httpx.AsyncClient(auth=auth) as c:
        for _ in range(45):
            r = await c.get(f"{LANGFUSE}/api/public/traces/{trace}")
            found = r.json().get("observations", []) if r.status_code == 200 else []
            steps = {
                o["name"]: (o["startTime"], o["endTime"])
                for o in reversed(found)
                if o["name"].startswith("step")
            }
            if "step merge" in steps and "step deposit_check" in steps:
                break
            await asyncio.sleep(1)
    deposit = steps["step deposit_check"]
    first = min((o["startTime"], o["endTime"]) for o in found if o["name"] == "step device_think")
    assert first[0] < deposit[1] and deposit[0] < first[1], (first, deposit)
