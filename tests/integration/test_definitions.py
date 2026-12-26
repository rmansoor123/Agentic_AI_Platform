"""Definitions are checked against the live registry and the safety rules, over the API and the command line (M6)."""

import subprocess
import sys

import httpx
import pytest
import yaml

from tests.integration.test_tools import post, url, user_token
from tests.integration.test_trust import DEFINITION, admin

pytestmark = pytest.mark.integration
PROVISIONING = url("PORT_PROVISIONING", 18017)
FILE = "packs/merchant/agents/merchant-support.yaml"


async def validate(token=None, **body):
    r = await post(PROVISIONING, "/v1/definitions:validate", token or await admin(), **body)
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.req("DEV-F01")
async def test_the_agent_in_service_passes_every_check():
    out = await validate(text=DEFINITION)
    assert out == {"valid": True, "problems": [], "policy_version": "definitions@0.1.0"}


@pytest.mark.req("DEV-F01")
async def test_names_that_are_not_registered_are_found_with_their_line():
    text = DEFINITION
    for old, new in (
        ("support-device@16", "support-device@99"),
        ("merchant-docs]", "merchant-secrets]"),
        ("support-golden@v3", "support-golden@v99"),
        ("residency: US", "residency: JP"),
    ):
        assert old in text
        text = text.replace(old, new)
    out = await validate(text=text)
    assert {p["path"] for p in out["problems"]} == {
        "instructions.prompts.system",
        "knowledge.collections[2]",
        "evals.datasets[0]",
        "models.router.tier",
        "models.default.tier",
    }
    written = text.splitlines()
    place = {p["path"]: written[p["line"] - 1] for p in out["problems"]}
    assert "support-device@99" in place["instructions.prompts.system"]
    assert "capability: classify" in place["models.router.tier"]


@pytest.mark.req("DEV-F02")
async def test_unsafe_combinations_are_refused():
    d = yaml.safe_load(DEFINITION)
    d["risk"].pop("guardrail_profile")
    d["hitl"]["confirm"].remove("merchant-devices.push_firmware_update")
    d["tools"].append("merchant-payments.release_everything")
    d["memory"]["blocked_categories"].remove("ssn")
    out = await validate(definition=d)
    assert not out["valid"]
    assert {p["rule"] for p in out["problems"]} == {
        "guardrail_profile",
        "t3_confirm",
        "tool_registered",
        "blocked_categories",
    }


@pytest.mark.req("DEV-F01")
async def test_only_administrators_and_only_their_own_organization():
    r = await post(PROVISIONING, "/v1/definitions:validate", await user_token(), text=DEFINITION)
    assert r.status_code == 403
    out = await validate(text=DEFINITION.replace("org_id: org_demo", "org_id: org_other"))
    assert [p["path"] for p in out["problems"]] == ["metadata.org_id"]
    async with httpx.AsyncClient() as c:
        headers = {"Authorization": f"Bearer {await admin()}"}
        r = await c.get(f"{PROVISIONING}/v1/definitions/schema", headers=headers)
    assert r.json()["title"] == "AgentDefinition"


@pytest.mark.req("DEV-F06")
def test_the_command_line_names_file_and_line(tmp_path):
    def run(path):
        command = [sys.executable, "scripts/agent.py", "validate", str(path)]
        return subprocess.run(command, capture_output=True, text=True)

    good = run(FILE)
    assert good.returncode == 0, good.stdout + good.stderr
    broken = tmp_path / "broken.yaml"
    broken.write_text(DEFINITION.replace("tier: L3", "tier: high"))
    line = DEFINITION.splitlines().index("  tier: L3") + 1
    bad = run(broken)
    assert bad.returncode == 1
    assert bad.stdout.startswith(f"{broken}:{line}: risk.tier: ")
    assert run(tmp_path / "missing.yaml").returncode == 1
