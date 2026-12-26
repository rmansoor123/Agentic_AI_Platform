"""Who has to approve what (DEV-F11)."""

import pytest
from registry_service.reviews import EXISTING, changes, missing, review_tier


def said(*pairs):
    return [{"reviewer_role": r, "decision": d} for r, d in pairs]


@pytest.mark.req("DEV-F11")
def test_each_tier_has_its_reviewers():
    assert missing("L0", []) == missing("L1", []) == []
    assert missing("L2", []) == ["agent-security"]
    assert missing("L3", []) == ["agent-security", "agent-privacy"]
    assert missing("L4", []) == ["agent-security", "agent-privacy", "agent-risk"]


@pytest.mark.req("DEV-F11")
def test_the_last_word_of_each_role_counts():
    security = ("agent-security", "approved")
    assert missing("L3", said(security)) == ["agent-privacy"]
    assert missing("L3", said(security, ("agent-privacy", "approved_with_conditions"))) == []
    assert missing("L2", said(security, ("agent-security", "rejected"))) == ["agent-security"]
    assert missing("L2", said(("agent-security", "rejected"), security)) == []
    assert missing("L3", said(("policy", "approved"))) == ["agent-security", "agent-privacy"]
    assert missing("L4", said((EXISTING, "approved_with_conditions"))) == []


@pytest.mark.req("TRUST-F27")
def test_nobody_escapes_review_by_declaring_a_low_tier():
    assert review_tier("L1", "L1", ["T0", "T2"]) == "L1"
    assert review_tier("L0", "L3", []) == "L3"  # the agent in service is L3
    assert review_tier("L1", "L1", ["T0", "T3"]) == "L2"  # it can act
    assert review_tier("L4", "L2", []) == "L4"


@pytest.mark.req("DEV-F11")
def test_a_reviewer_sees_exactly_what_changed():
    old = {"a": {"b": 1, "c": [1]}, "gone": True}
    assert changes(old, {"a": {"b": 2, "c": [1]}, "new": {"x": 1}}) == [
        {"path": "a.b", "was": 1, "now": 2},
        {"path": "gone", "was": True, "now": None},
        {"path": "new.x", "was": None, "now": 1},
    ]
    assert changes(None, old) == []
