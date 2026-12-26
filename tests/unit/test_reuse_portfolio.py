"""Cache, cascade and portfolio rules (M5)."""

import json

import pytest
from finops_service.portfolio import recommend
from model_gateway.reuse import confidence, generic, nearest


def ask(text, system="Answer questions about deposits."):
    return [{"role": "system", "content": system}, {"role": "user", "content": text}]


@pytest.mark.req("GW-F07")
@pytest.mark.parametrize(
    "text",
    ["Where is my deposit?", "Status of CASE-1234AB", "Is account [ACCOUNT] open?", "What about dev_flex_2?", "Was 48213 paid?", "¿Dónde está mi depósito?"],
)  # fmt: skip
def test_anything_personal_bypasses_the_cache(text):
    assert generic(ask(text), None, 0) is None


@pytest.mark.req("GW-F07")
def test_only_a_plain_single_question_is_generic():
    plain = ask("How long do  deposits take?")
    assert generic(plain, None, 0) == "how long do deposits take?"
    assert generic(plain, [{"type": "function"}], 0) is None and generic(plain, None, 0.3) is None
    assert generic([*plain, {"role": "assistant", "content": "One day."}], None, 0) is None
    assert generic(ask("How long do deposits take?", "The shop is mer_maria_bakery."), None, 0) is None


@pytest.mark.req("GW-F07")
def test_similar_needs_to_be_very_close_and_have_the_same_numbers():
    kept = [{"question": "error 204", "vector": [1.0, 0.0]}, {"question": "fees", "vector": [0.0, 1.0]}]
    assert nearest("the error 204", [0.99, 0.05], kept) is kept[0]
    assert nearest("the error 310", [0.99, 0.05], kept) is None
    assert nearest("error 204 and fees", [0.7, 0.7], kept) is None


@pytest.mark.req("GW-F06")
def test_no_usable_confidence_counts_as_none():
    assert confidence({"content": json.dumps({"confidence": 0.8})}) == 0.8
    for bad in (None, "", "yes", "[]", '{"a":1}', '{"confidence":"high"}', '{"confidence":7}'):
        assert confidence({"content": bad}) == 0


GOOD = {
    "conversations": 100, "error_rate": 0.0, "latency_ok": True, "p95_s": 6.0, "csat": 0.9, "containment_rate": 0.8,
    "value_usd": 400.0, "cost_usd": 10.0,
}  # fmt: skip


@pytest.mark.req("REG-F04")
@pytest.mark.parametrize(
    "change, expected",
    [({}, "scale"), ({"latency_ok": False}, "fix"), ({"error_rate": 0.2}, "fix"), ({"csat": 0.2}, "fix"), ({"csat": None}, "scale"),
     ({"value_usd": 5.0}, "retire"), ({"value_usd": 20.0}, "fix"), ({"conversations": 3}, "wait"), ({"value_usd": None}, "wait")],
)  # fmt: skip
def test_the_recommendation_follows_from_the_numbers(change, expected):
    decision, why = recommend(GOOD | change)
    assert decision == expected and why
