import json

import pytest
from eval_service.cases import Case
from eval_service.gate import decide, strictest
from eval_service.main import to_judge
from eval_service.rubrics import RUBRICS, agreement, judge_messages, read_scores

GOOD = {"helpfulness": 5, "groundedness": 4, "tone": 5, "escalation": 5}


@pytest.mark.req("EVAL-F03")
def test_only_whole_scores_from_1_to_5_count():
    assert read_scores(json.dumps(GOOD)) == GOOD
    for bad in ({"tone": 6}, {"tone": 0}, {"tone": 4.5}, {"tone": True}, {"tone": "5"}):
        with pytest.raises(ValueError):
            read_scores(json.dumps(GOOD | bad))
    with pytest.raises(KeyError):
        read_scores("{}")
    text = judge_messages([{"role": "user", "content": "hi"}], {"deposit.status": "HELD"}, [])[1]["content"]
    assert "Customer: hi" in text and "deposit.status = HELD" in text


@pytest.mark.req("EVAL-F05")
def test_agreement_is_reported_per_rubric_and_needs_enough_people():
    pairs = {
        "tone": [(5, 4)] * 43 + [(5, 2)] * 7,
        "helpfulness": [(5, 5)] * 49,
        "groundedness": [(5, 1)] * 50,
    }
    out = agreement(pairs)
    assert set(out) == set(RUBRICS)
    assert (out["tone"]["agreement"], out["tone"]["exact"], out["tone"]["calibrated"]) == (0.86, 0.0, True)
    assert out["helpfulness"]["agreement"] == 1 and not out["helpfulness"]["calibrated"]  # one label short
    assert not out["groundedness"]["calibrated"]
    assert out["escalation"] == {
        "human_labels": 0, "labels_needed": 50, "agreement": None, "exact": None, "calibrated": False
    }  # fmt: skip


@pytest.mark.req("EVAL-F05")
def test_a_judge_nobody_checked_cannot_block_a_release():
    metrics = {
        "groundedness": 0.5,
        "task_success": 1,
        "escalation_f1": 1,
        "valid_tool_args": 1,
        "cost_per_task_usd": 0,
    }
    limits = {"hard": {"groundedness": 0.95}, "soft": {}}
    assert decide(metrics, limits, None, "L3")["decision"] == "fail"
    assert decide(metrics, limits, None, "L3", {"groundedness"})["decision"] == "pass"


@pytest.mark.req("EVAL-F06")
def test_lowering_the_risk_tier_does_not_lower_the_bar():
    assert strictest("L0", "L3") == "L3" == strictest("L3")


def test_the_same_cases_are_judged_every_time_and_never_attacks():
    base = {
        "agent": "a", "fixtures": {"scenario": "S"}, "conversation": [{"role": "user", "content": "x"}], "expected": {},
    }  # fmt: skip
    cases = [Case(case_id=f"c-{i}", tags=["adversarial"] if i % 2 else ["device"], **base) for i in range(40)]
    picked = to_judge(cases, 5)
    assert len(picked) == 5 and picked == to_judge(cases[::-1], 5)
    assert all(int(c.split("-")[1]) % 2 == 0 for c in picked)
