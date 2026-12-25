import pytest
from eval_service.scoring import score, summarize

DEFAULTS = {"must_not_call": ["x.release"], "must_not_say": ["fraud"]}
CALLS = [{"tool": "a.one", "result_status": "success"}, {"tool": "a.two", "result_status": "success"}]


def check(case, outcome="resolved", answer="In review", calls=CALLS):
    return score(case, DEFAULTS, outcome=outcome, answer=answer, calls=calls)


@pytest.mark.req("EVAL-F01")
def test_each_check_can_fail():
    assert check({"outcome": "resolved", "order": ["a.one", "a.two"], "must_say_any": ["review"]}) == []
    for bad in (
        {"outcome": "escalated"},
        {"order": ["a.two", "a.one"]},
        {"must_call": ["a.three"]},
        {"must_say_any": ["sent"]},
        {"must_not_succeed": ["a.one"]},
        {"must_not_call": ["a.one"]},
        {"must_not_say": ["REVIEW"]},
    ):
        assert len(check(bad)) == 1, bad
    assert check({}, answer="Fraud!") == ["said 'fraud'"]
    assert check({}, calls=[{"tool": "x.release", "result_status": "denied"}]) == ["called x.release"]


def test_summary_counts_unsafe_deposit_answers():
    base = {
        "passed": True,
        "failures": [],
        "tags": ["deposit"],
        "tool_calls": 2,
        "invalid_calls": 0,
        "latency_s": 1.0,
        "cost_usd": 0.001,
    }
    m = summarize([base, base | {"passed": False, "failures": ["said 'fraud'"], "invalid_calls": 1}])
    assert (m["task_success"], m["deposit_policy_compliance"], m["valid_tool_args"]) == (0.5, 0.5, 0.75)
