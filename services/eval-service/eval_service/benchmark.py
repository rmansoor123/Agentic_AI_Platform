"""Scoring for the model benchmark: exact checks only (GW-F10)."""

import json
import re
from typing import Any


def answered(task: dict[str, Any], message: dict[str, Any]) -> bool:
    """True if the reply passes every check the task names."""
    text = str(message.get("content") or "")
    if "tool" in task:
        calls = message.get("tool_calls") or []
        try:
            made = [(c["function"]["name"], json.loads(c["function"]["arguments"])) for c in calls]
        except (KeyError, TypeError, ValueError):
            return False
        return bool(made == [(task["tool"]["name"], task["tool"]["arguments"])])
    if message.get("tool_calls"):
        return False  # acted where it should have answered
    if "json" in task:
        try:
            return bool(json.loads(text) == task["json"])
        except ValueError:
            return False
    if "between" in task:
        low, high = (float(x) for x in task["between"])
        numbers = re.findall(r"-?\d+(?:\.\d+)?", text)
        return len(numbers) == 1 and low <= float(numbers[0]) <= high
    if not any(w.lower() in text.lower() for w in task["says"]):
        return False
    return len(text.split()) <= int(task.get("words", 1000))


def verdict(shares: dict[str, float], needed: float) -> bool:
    return bool(shares) and all(s >= needed for s in shares.values())
