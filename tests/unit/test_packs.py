"""Pack manifests, and no industry in the core."""

import shutil
import sys
from pathlib import Path

import pytest
import yaml
from schemas.pack import ROOT, Pack, data_classes, for_org, packs, problems

sys.path.insert(0, str(Path(__file__).parents[2]))
from scripts.neutral import findings, modules, words


@pytest.mark.req("PACK-F01")
@pytest.mark.parametrize("name", sorted(p.parent.name for p in ROOT.glob("*/manifest.yaml")))
def test_every_manifest_agrees_with_its_folder(name):
    assert problems(ROOT / name) == []


@pytest.fixture
def broken(tmp_path):
    """A copy of the merchant pack and a way to change its manifest."""
    folder = tmp_path / "merchant"
    shutil.copytree(ROOT / "merchant", folder, ignore=shutil.ignore_patterns("__pycache__"))

    def change(edit):
        path = folder / "manifest.yaml"
        manifest = yaml.safe_load(path.read_text())
        edit(manifest)
        path.write_text(yaml.safe_dump(manifest))
        return problems(folder)

    return folder, change


@pytest.mark.req("PACK-F01")
@pytest.mark.parametrize(
    ("edit", "said"),
    [
        (lambda m: m.pop("version"), "version: Field required"),
        (lambda m: m.update(colour="red"), "colour: Extra inputs are not permitted"),
        (lambda m: m["servers"].pop("merchant-crm"), "server merchant-crm has tools but no address"),
        (lambda m: m["tools"].pop("merchant-devices.restart_device"), "returns fields without a data class"),
        (lambda m: m["data_classes"].pop("restricted_pii"), "data class restricted_pii is used but not explained"),
        (lambda m: m["knowledge"].pop("merchant-docs"), "collection merchant-docs is in the folder but not in"),
        (lambda m: m["agents"].update(ghost="support"), "agent ghost is in the manifest but not in the folder"),
        (lambda m: m["policies"].remove("platform.merchant.sales"), "policy platform.merchant.sales is in the folder"),
        (lambda m: m["files"].update(glossary="gone.yaml"), "file gone.yaml does not exist"),
        (lambda m: m.update(default_agent="ghost"), "default_agent: there is no agent ghost"),
    ],
)  # fmt: skip
def test_a_manifest_that_promises_something_else_is_refused(broken, edit, said):
    assert any(said in p for p in broken[1](edit))


@pytest.mark.req("PACK-F03")
def test_the_core_names_nothing_from_a_pack(tmp_path):
    forbidden = words(packs()["merchant"])
    assert {
        "merchant",
        "merchant-support",
        "merchant_owner",
        "get_deposit_status",
        "help-center",
    } <= forbidden
    assert findings(Path(), forbidden, modules(ROOT)) == []
    # And the check does find what it is for.
    core = tmp_path / "services"
    core.mkdir()
    (core / "a.py").write_text(
        "from merchant_agents.support import graph\nif agent == 'merchant-support':\n    pass\n"
    )
    found = findings(tmp_path, forbidden, modules(ROOT))
    assert len(found) == 2 and "names merchant-support" in found[0] and "imports merchant_agents" in found[1]


def test_an_agent_moves_to_another_organization_without_touching_the_original():
    [d] = [a for a in packs()["merchant"].agents() if a["metadata"]["name"] == "merchant-support"]
    other = for_org(d, "org_beta", "EU", 50)
    assert (other["metadata"]["org_id"], other["models"]["residency"], other["budgets"]["monthly_usd"]) == (
        "org_beta",
        "EU",
        50,
    )
    assert (d["metadata"]["org_id"], d["models"]["residency"]) == ("org_demo", "US")


def test_what_a_reviewer_approves_is_every_tool_once():
    for pack in packs().values():
        assert isinstance(pack, Pack)
        listed = [t["name"] for s in pack.servers() for t in s["tools"]]
        assert sorted(listed) == sorted(t["name"] for t in pack.tools())
        assert {c for t in pack.tools() for c in t["field_classes"].values()} <= data_classes()


async def test_the_final_answer_is_checked_under_the_agents_own_profile():
    """A rule that skips a profile has to skip it here too, not only at the model."""
    from types import SimpleNamespace as N

    from platform_sdk.agent import AgentContext

    asked = []

    async def call(*args):
        asked.append(args[-1])
        return {"action": "allow", "content": {"text": "ok"}}

    ctx = N(
        definition={"risk": {"tier": "L4", "guardrail_profile": "regulated-decision"}}, token="t", _services=N(call=call),
        claims=N(actor="ver_1", org_id="org_demo"), envelope=N(trace_id="trc_1"),
    )  # fmt: skip
    assert await AgentContext.guard_output(ctx, "A memo") == "ok"
    assert asked[0]["context"] == {"risk_tier": "L4", "profile": "regulated-decision"}
