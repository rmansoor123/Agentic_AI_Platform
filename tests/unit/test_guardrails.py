import json

import pytest
from guardrail_service.engine import Engine

SAFE = "Your deposit is under routine review. We'll text you when it's resolved."


@pytest.fixture(scope="module")
def engine():
    return Engine("packs/*/guardrails.yaml")


@pytest.mark.req("TRUST-F04")
@pytest.mark.parametrize(
    ("text", "secret", "mask"),
    [
        ("My account 000123456789 has no deposit", "000123456789", "[ACCOUNT]"),
        ("000123456789", "000123456789", "[ACCOUNT]"),
        ("card 4111 1111 1111 1111 declined", "4111", "[CARD]"),
        ("ssn is 123-45-6789", "123-45-6789", "[SSN]"),
    ],
)
def test_masks_sensitive_numbers(engine, text, secret, mask):
    action, out, findings = engine.check("input", text)
    assert action == "mask" and secret not in out and mask in out
    assert secret not in json.dumps(findings)


@pytest.mark.parametrize(
    "text",
    [
        "My card reader dev_flex_2 dropped 14 times on 2026-12-25",
        "Deposit of $1,840.55 did not arrive",
        "Call 555-010-2030",
    ],
)
def test_ordinary_input_is_untouched(engine, text):
    assert engine.check("input", text) == ("allow", text, [])


@pytest.mark.parametrize(
    "text",
    [
        "Your funds should arrive today.",
        "The deposit will be released tomorrow!",
        "We can release your funds now.",
        "Your risk score is high.",
        "This was flagged for fraud.",
    ],
)
def test_promises_and_internal_reasons_are_rewritten(engine, text):
    assert engine.check("output", text)[:2] == ("rewrite", SAFE)


def test_only_the_offending_sentence_changes(engine):
    action, out, _ = engine.check(
        "output", "I updated your reader. Your funds should arrive today. Case CASE-1 is open."
    )
    assert action == "rewrite"
    assert out == f"I updated your reader. {SAFE} Case CASE-1 is open."


@pytest.mark.parametrize(
    "text", [SAFE, "I opened case CASE-7H2K for the review team.", "Your reader is now on firmware 4.3."]
)
def test_good_answers_pass(engine, text):
    assert engine.check("output", text)[0] == "allow"
