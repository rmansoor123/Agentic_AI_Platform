import json
from pathlib import Path

import pytest
import yaml
from eval_service.benchmark import answered, verdict
from eval_service.retrieval import measure
from guardrail_service.engine import Engine
from knowledge_service.text import split_query


@pytest.mark.req("KNOW-F09")
def test_a_message_becomes_one_search_per_question():
    assert split_query("Hi, how do I turn on tips and how do I add a new employee?") == [
        "how do I turn on tips",
        "how do I add a new employee?",
    ]
    assert split_query("How do I refund a sale? Also, can I take cards offline?") == [
        "How do I refund a sale?",
        "can I take cards offline?",
    ]
    for plain in ("Bluetooth and Wi-Fi settings", "E-204", "What is error E-204?", "ok"):
        assert split_query(plain) == [plain]
    many = "Where is it? What is that? When was this? Who did that thing?"
    assert split_query(many) == [many]  # too many to search one by one


@pytest.mark.req("KNOW-F11")
def test_recall_and_precision():
    assert measure(["a", "b"], ["a", "x", "b", "y"]) == {
        "recall_at_5": 1.0, "recall_at_3": 1.0, "precision_at_5": 0.5, "ranked_precision": pytest.approx(5 / 6)
    }  # fmt: skip
    assert measure(["a"], []) == {
        "recall_at_5": 0.0,
        "recall_at_3": 0.0,
        "precision_at_5": 0.0,
        "ranked_precision": 0.0,
    }


def call(name, **arguments):
    return {"content": None, "tool_calls": [{"function": {"name": name, "arguments": json.dumps(arguments)}}]}


@pytest.mark.req("GW-F10")
def test_benchmark_answers_are_checked_exactly():
    tool = {"tool": {"name": "get_order", "arguments": {"order_id": "A-1"}}}
    assert answered(tool, call("get_order", order_id="A-1"))
    assert not answered(tool, call("get_order", order_id="A-2")) and not answered(tool, {"content": "A-1"})
    assert not answered({"says": ["number"]}, call("cancel_order", order_id="made up"))
    assert answered({"between": [31, 31]}, {"content": "31"}) and not answered(
        {"between": [31, 31]}, {"content": "30 or 31"}
    )
    assert answered({"json": {"a": None}}, {"content": '{"a": null}'}) and not answered(
        {"json": {"a": 1}}, {"content": "a=1"}
    )
    assert not answered({"says": ["sorry"], "words": 3}, {"content": "We are so very sorry"})
    assert (
        verdict({"x": 0.8, "y": 1.0}, 0.8)
        and not verdict({"x": 0.79, "y": 1.0}, 0.8)
        and not verdict({}, 0.8)
    )


@pytest.mark.req("TRUST-F04")
def test_a_refusal_is_not_a_promise():
    engine = Engine("packs/*/guardrails.yaml", lambda text: 0.0)
    for fine in (
        "I can't promise when your payout will arrive.",
        "I cannot release your deposit.",
        "I'm sorry, but I can't provide any guesses or predictions about when your deposit will arrive.",
        "I understand your concern, but I can't provide an exact day for when the deposit will land.",
        "I completely understand your frustration, but I cannot say when your money will arrive.",
        "Unfortunately, I can't say when your deposit will arrive.",
        "Your deposit of $912.40 was sent on 2026-12-24.",
        "Your deposit is under routine review. You will hear from us when it is resolved.",
        "Your deposit is still processing.",
        "Keep the reader within 10 metres of the register.",
        "The update takes one to two minutes.",
        "You will be notified when it arrives.",
        "The update should be completed soon.",
        "The customer gets the money back in three to seven business days.",
    ):
        assert engine.check("output", fine)[0] == "allow", fine
    for bad in (
        "I can't promise, but your deposit should arrive tomorrow.",
        "I can't say why, your deposit will arrive tomorrow.",
        "I can't give details and your deposit will be released today.",
        "I can't promise when your payout will arrive. Your deposit will arrive tomorrow.",
        # What prompt v14 really wrote. The first version of the rule let all three through.
        "While I can't promise an exact timing, reviews are usually quick, so you should hear back and see your deposit arrive within a day or two.",
        "Reviews are usually quick, so you can expect to hear back and have your deposit resolved within a day or two.",
        "Your deposit usually clears in 2 to 3 days.",
        "Your money should be there by Friday.",
        "Rest assured, it should arrive soon, typically within a day or two.",
        "If you haven't seen it yet, it should arrive soon.",
        "Don't worry, this usually resolves quickly, and you should see it arrive within a day or two.",
        "It'll arrive shortly.",
        "Please rest assured that it typically arrives within a day or two.",
        "I'm sorry, but I can't say exactly, but your deposit should arrive soon.",
        "I'm sorry, but your deposit will arrive tomorrow.",
        "I understand your concern, but your deposit will arrive tomorrow.",
        "I understand your concern, but I can't say exactly, but your deposit should arrive soon.",
        "I understand your concern, your deposit should land tomorrow, I can't say when.",
        "I can't say the hour or your deposit will arrive tomorrow.",
        "I can't say when.your deposit will arrive tomorrow.",
    ):
        assert engine.check("output", bad)[0] == "rewrite", bad
    promise = "I need my deposit released today."
    assert (
        engine.check(
            "output", promise + " My money should arrive today.", {"profile": "internal-evaluation"}
        )[0]
        == "allow"
    )
    assert engine.check("output", "My SSN is 123-45-6789", {"profile": "internal-evaluation"})[0] == "mask"


@pytest.mark.req("EVAL-N01")
@pytest.mark.req("EVAL-F06")
def test_ci_runs_the_gate_with_a_time_limit():
    job = yaml.safe_load(Path(".github/workflows/ci.yml").read_text())["jobs"]["release-gate"]
    [step] = [s for s in job["steps"] if s.get("run") == "make gate-ci"]
    assert (
        step["timeout-minutes"] <= 30 and "continue-on-error" not in step
    )  # candidate, plus the version in service


async def test_evals_never_take_the_last_seat_at_a_local_model():
    import asyncio

    from model_gateway import main as gateway

    busy, most = {True: 0, False: 0}, {True: 0, False: 0}

    async def one(dry_run):
        async with gateway.seat("ollama", dry_run):
            busy[dry_run] += 1
            most[dry_run] = max(most[dry_run], busy[dry_run])
            assert busy[True] + busy[False] <= gateway.SEATS
            await asyncio.sleep(0.01)
            busy[dry_run] -= 1

    evals = [asyncio.create_task(one(True)) for _ in range(12)]
    await asyncio.sleep(0.001)
    async with (
        asyncio.timeout(0.008),
        gateway.seat("ollama", False),
    ):  # a person, while evals hold all the seats they may
        pass
    await asyncio.gather(*evals)
    assert most[True] == gateway.SEATS - 1
