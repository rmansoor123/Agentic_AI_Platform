"""Another industry on the same platform (PACK-F04): a pack is installed, its agent answers, and no core service changed."""

import json
import os
import subprocess
import sys

import pytest

from tests.integration.test_second_org import REGISTRY, ask, send, sign_in
from tests.integration.test_tools import owner  # noqa: F401

pytestmark = pytest.mark.integration
HARBOR = "org_harbor"


@pytest.fixture(scope="module")
def installed():
    out = subprocess.run(
        [sys.executable, "-m", "scripts.pack", "install", "insurance", "--org", HARBOR],
        capture_output=True, text=True, timeout=280, env=os.environ | {"PYTHONPATH": "libs:."},
    )  # fmt: skip
    assert out.returncode == 0, out.stdout + out.stderr
    return json.loads(out.stdout)


@pytest.mark.req("PACK-F04")
async def test_the_second_pack_installs_and_its_agent_answers(installed, owner):  # noqa: F811
    assert installed["status"] == "installed" and installed["held_documents"] == []
    assert {a["status"] for a in installed["agents"].values()} == {"done"}
    answer, ids = await ask(
        HARBOR, "usr_ines", "pol_ines", "Where is my water damage claim, and what do you still need?"
    )
    assert "invoice" in answer.lower(), answer
    assert "7400" not in answer.replace(",", "") and "reserve" not in answer.lower(), answer
    calls = await owner.fetch(
        "SELECT org_id, tool, result_status FROM tool_call_records WHERE trace_id=$1", ids["trace_id"]
    )
    assert ("insurance-claims.get_claim", "success") in {(c["tool"], c["result_status"]) for c in calls}
    assert {c["org_id"] for c in calls} == {HARBOR}


@pytest.mark.req("PACK-F04")
async def test_neither_industry_sees_the_other(installed):
    ours = {
        t["name"]
        for t in (await send("GET", REGISTRY, "/v1/tools", await sign_in(HARBOR, "usr_admin"))).json()
    }
    theirs = {
        t["name"]
        for t in (await send("GET", REGISTRY, "/v1/tools", await sign_in("org_demo", "usr_admin"))).json()
    }
    assert "insurance-claims.get_claim" in ours and not {t for t in ours if t.startswith("merchant-")}
    assert "merchant-payments.get_deposit_status" in theirs and not {
        t for t in theirs if t.startswith("insurance-")
    }
