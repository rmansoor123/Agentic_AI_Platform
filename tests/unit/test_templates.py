"""Every template gives a definition that has the right shape and whose steps fit together (DEV-F07)."""

import pytest
from provisioning_service.intake import Idea, alike, score, tier
from provisioning_service.validate import flow_checks
from schemas.definition import check
from schemas.templates import TEMPLATES, Answers, build

ANSWERS = {
    "name": "any-agent", "goal": "Answer questions about orders", "owner_team": "orders", "accountable_user": "o@demo.example",
    "cost_center": "OR-1", "in_scope": ["order status"], "out_of_scope": ["refunds"], "tools": ["shop.look_up"],
    "instructions": "You look up orders and say what you found.", "event": "order_stuck", "notify": "email", "collections": ["help"],
}  # fmt: skip


@pytest.mark.req("DEV-F07")
@pytest.mark.parametrize("name", TEMPLATES)
def test_every_template_makes_a_valid_agent(name):
    made = build(name, Answers(**ANSWERS))
    assert check(made["definition"]) == []
    problems = []
    flow_checks(made["definition"], lambda path, message: problems.append((path, message)))
    assert problems == []
    assert made["dataset"]["cases"] and made["definition"]["evals"]["datasets"][0].startswith(
        "any-agent-golden@v"
    )
    assert build(name, Answers(**ANSWERS)) == made  # the same answers are the same version


@pytest.mark.req("DEV-F08")
def test_ideas_are_scored_and_risky_ones_need_more_review():
    idea = Idea(
        title="Refund helper",
        problem="People wait days for refunds",
        people_per_week=500,
        minutes_each=10,
        data_ready=4,
    )
    risky = idea.model_copy(update={"decides_about_people": True})
    assert (tier(idea), tier(risky)) == ("L1", "L4")
    assert score(idea)["total"] > score(risky)["total"] > 0
    assert score(idea.model_copy(update={"people_per_week": 5}))["total"] < score(idea)["total"]
    close, far = {"name": "a", "vector": [1.0, 0.0]}, {"name": "b", "vector": [0.0, 1.0]}
    assert [x["name"] for x in alike([1.0, 0.0], [far, close])] == ["a"]
