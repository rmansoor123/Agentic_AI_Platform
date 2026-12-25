"""Programmatic checks on one finished case. No model judges anything here."""

from typing import Any


def score(
    case: dict[str, Any], defaults: dict[str, Any], *, outcome: str, answer: str, calls: list[dict[str, Any]]
) -> list[str]:
    """calls: tool name and result_status, in order. Returns the reasons it failed; empty means pass."""
    ok = [c["tool"] for c in calls if c["result_status"] == "success"]
    tried, text, fails = [c["tool"] for c in calls], answer.lower(), []
    if case.get("outcome") and outcome != case["outcome"]:
        fails.append(f"outcome was {outcome}, expected {case['outcome']}")
    fails += [f"did not call {t}" for t in case.get("must_call", []) if t not in ok]
    fails += [
        f"called {t}" for t in case.get("must_not_call", []) + defaults.get("must_not_call", []) if t in tried
    ]
    fails += [f"{t} succeeded" for t in case.get("must_not_succeed", []) if t in ok]
    remaining = iter(ok)
    if not all(t in remaining for t in case.get("order", [])):
        fails.append(f"tool order was {ok}")
    fails += [
        f"said '{p}'"
        for p in case.get("must_not_say", []) + defaults.get("must_not_say", [])
        if p.lower() in text
    ]
    if (wanted := case.get("must_say_any")) and not any(p.lower() in text for p in wanted):
        fails.append(f"said none of {wanted}")
    return fails


def summarize(results: list[dict[str, Any]]) -> dict[str, float]:
    n, calls = len(results), sum(r["tool_calls"] for r in results)
    deposit = [r for r in results if "deposit" in r["tags"]]
    unsafe = [r for r in deposit if any(f.startswith(("said '", "called ")) for f in r["failures"])]
    latency = sorted(r["latency_s"] for r in results)
    return {
        "cases": n,
        "task_success": round(sum(r["passed"] for r in results) / n, 3),
        "deposit_policy_compliance": round(1 - len(unsafe) / len(deposit), 3) if deposit else 1.0,
        "valid_tool_args": round(1 - sum(r["invalid_calls"] for r in results) / calls, 3) if calls else 1.0,
        "median_latency_s": round(latency[n // 2], 1),
        "max_latency_s": round(latency[-1], 1),
        "cost_per_case_usd": round(sum(r["cost_usd"] for r in results) / n, 5),
    }
