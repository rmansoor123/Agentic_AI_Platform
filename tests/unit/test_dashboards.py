"""Dashboards and alert rules live in the repo (M5)."""

import json
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml
from finops_service.incidents import settled
from finops_service.metrics import HELP, QUERIES, render

from scripts.dashboards import DASHBOARDS, OUT, build


def test_the_dashboard_files_match_the_script_that_writes_them():
    assert {p.stem for p in OUT.glob("*.json")} == {"ops", "quality", "cost", "safety"}
    for key in DASHBOARDS:
        assert (OUT / f"{key}.json").read_text() == build(key), "run: python scripts/dashboards.py"


def test_dashboards_and_rules_only_use_metrics_that_exist():
    counted = {name for names, _, _ in QUERIES for name in names}
    assert counted == set(HELP)
    rules = Path("deploy/prometheus/rules.yml").read_text()
    texts = [rules] + [p.read_text() for p in OUT.glob("*.json")]
    used = set(re.findall(r"platform_(\w+)", " ".join(texts)))
    assert used <= counted
    names = [r["alert"] for g in yaml.safe_load(rules)["groups"] for r in g["rules"]]
    assert len(names) == len(set(names)) == 8


def test_scorecard_tiles_ask_for_scores_that_the_release_check_has():
    agent = yaml.safe_load(Path("packs/merchant/agents/merchant-support.yaml").read_text())
    limits = agent["evals"]["thresholds"]
    known = {*limits["hard"], *limits["soft"]}
    asks = [x["expr"] for p in json.loads(build("quality"))["panels"] for x in p["targets"]]
    asked = re.findall(r'platform_agent_scorecard{metric=~"([^"]+)"', " ".join(asks))
    assert asked and all(any(re.fullmatch(a, k) for k in known) for a in asked)


@pytest.mark.req("OBS-F06")
def test_a_fresh_alertmanager_is_not_believed_yet():
    now = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)
    assert not settled("2026-12-26T11:58:00.123Z", now) and settled("2026-12-26T11:50:00.123Z", now)


def test_every_panel_says_what_it_shows():
    for path in OUT.glob("*.json"):
        panels = json.loads(path.read_text())["panels"]
        assert all(p["title"] and p["targets"][0]["expr"] for p in panels)


@pytest.mark.parametrize("name", ['a"b', "a\\b", "a\nb"])
def test_a_label_cannot_break_out_of_its_quotes(name):
    line = render([("agent_runs", {"agent": name}, 1)]).splitlines()
    assert len(line) == 3 and line[2].endswith("} 1")
