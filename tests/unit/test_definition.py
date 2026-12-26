"""The agent definition: valid ones pass, broken ones say exactly what and where (DEV-F01)."""

import copy
import re
from pathlib import Path

import pytest
import yaml
from schemas.definition import check, json_schema, line_of, parse, tool_names

SOURCE = Path("packs/merchant/agents/merchant-support.yaml").read_text()


@pytest.fixture
def good():
    return copy.deepcopy(yaml.safe_load(SOURCE))


def problems(definition):
    return {p.path: p.message for p in check(definition)}


@pytest.mark.req("DEV-F01")
def test_the_agent_in_service_is_valid(good):
    data, lines, wrong = parse(SOURCE)
    assert (data, wrong, check(data)) == (good, [], [])
    assert SOURCE.splitlines()[lines["risk.tier"] - 1].strip() == "tier: L3"
    assert "merchant-devices.push_firmware_update" in tool_names(good)


@pytest.mark.req("DEV-F01")
def test_every_sample_definition_in_the_spec_is_valid():
    text = Path("docs/spec.md").read_text()
    # The spec forgot the quotes here, so YAML reads the words after the comma as another field (ADR-0027).
    for tone in ("concise bullets, one page max", "neutral, evidence-first"):
        assert f"tone: {tone}}}" in text
        text = text.replace(f"tone: {tone}}}", f'tone: "{tone}"}}')
    blocks = re.findall(r"```yaml\n(apiVersion: platform/v1\nkind: Agent\n.*?)```", text, re.S)
    found = {b["metadata"]["name"]: problems(b) for b in map(yaml.safe_load, blocks)}
    assert len(found) == 5
    assert found == {name: {} for name in found}


@pytest.mark.req("DEV-F01")
@pytest.mark.parametrize(
    ("change", "path", "says"),
    [
        (lambda d: d["metadata"].pop("owner_team"), "metadata.owner_team", "required"),
        (
            lambda d: d["purpose"].update(out_of_scop=["x"]),
            "purpose.out_of_scop",
            "did you mean out_of_scope?",
        ),
        (lambda d: d["risk"].update(tier="L9"), "risk.tier", "'L0', 'L1'"),
        (lambda d: d["budgets"].update(monthly_usd="2000"), "budgets.monthly_usd", "number"),
        (lambda d: d["budgets"].update(monthly_usd=0), "budgets.monthly_usd", "greater than 0"),
        (
            lambda d: d["instructions"]["prompts"].update(system="support-device"),
            "instructions.prompts.system",
            "right form",
        ),
        (lambda d: d["context"].update(budget_tokens=3000), "context", "add up to 8000"),
        (lambda d: d["tools"].append("no_server"), "tools[7]", "right form"),
        (
            lambda d: d["tools"].append({"a.b": {"max_per_dy": 1}}),
            "tools[7].a.b.max_per_dy",
            "unknown field",
        ),
        (lambda d: d["models"].update(default={"tier": "mid"}), "models.default.capability", "required"),
        (lambda d: d["slos"].update(speed=1.0), "slos", "quality_floor"),
    ],
)
def test_each_mistake_is_named_with_its_place(good, change, path, says):
    change(good)
    found = problems(good)
    assert list(found) == [path]
    assert says in found[path]


@pytest.mark.req("DEV-F01")
def test_all_mistakes_are_reported_at_once_with_lines():
    data, lines, wrong = parse(
        SOURCE.replace("tier: L3", "tier: high").replace("  cost_center: CS-100\n", "")
    )
    assert not wrong
    found = {p.path: line_of(p.path, lines) for p in check(data)}
    assert found == {"metadata.cost_center": lines["metadata"], "risk.tier": lines["risk.tier"]}


@pytest.mark.req("DEV-F01")
@pytest.mark.parametrize(
    ("text", "says", "line"),
    [
        ("kind: Agent\nrisk: [", "not valid YAML", 2),
        ("kind: Agent\nkind: Agent", "appears twice", 2),
        ("a: &x [1]\nb: *x", "aliases", 2),
        ("just words", "expected fields", 1),
        ("", "expected fields", 1),
        ("a: " + "x" * 100_001, "larger than", None),
    ],
)
def test_text_that_is_not_a_definition(text, says, line):
    _, _, wrong = parse(text)
    assert len(wrong) == 1
    assert says in wrong[0].message
    assert wrong[0].line == line


@pytest.mark.req("DEV-F01")
def test_the_json_schema_accepts_and_refuses_the_same(good):
    from jsonschema import Draft202012Validator

    schema = json_schema()
    Draft202012Validator.check_schema(schema)
    assert Draft202012Validator(schema).is_valid(good)
    good["risk"]["tier"] = "L9"
    assert not Draft202012Validator(schema).is_valid(good)
