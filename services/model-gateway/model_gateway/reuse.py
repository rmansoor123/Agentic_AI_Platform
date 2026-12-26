"""When an answer may be reused (GW-F07) and when a cheap model's answer is not good enough (GW-F06). No I/O here."""

import json
import math
import re
from typing import Any

SIMILAR = 0.93  # a paraphrase; with all-MiniLM-L6-v2, "accept" and "reject a dispute" already reach 0.89
# Signs that a request is about somebody: a masked number, an ID, a long number, or "my".
PERSONAL = re.compile(
    r"\[[A-Z_]{3,}\]|\b(mer|usr|dev|loc|org|ses|run)_\w+|\d{4,}|\b(my|mine|our|ours|me|mi|mis|nuestr[oa]s?)\b|\bCASE-",
    re.I,
)


def generic(messages: list[dict[str, Any]], tools: Any, temperature: float) -> str | None:
    """The question, if this request may use the cache. One question, no tools, no history, and nothing personal in any
    part of the prompt, the instructions included. When in doubt it is personal."""
    asked = [m for m in messages if m["role"] != "system"]
    if tools or temperature or len(asked) != 1 or asked[0]["role"] != "user":
        return None
    texts = [m.get("content") for m in messages]
    if not all(isinstance(t, str) and not PERSONAL.search(t) for t in texts):
        return None
    return " ".join(str(asked[0]["content"]).lower().split())


def nearest(question: str, vector: list[float], kept: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The kept entry that asks the same thing. Different numbers mean a different question, however alike they read."""
    size, best, score = math.sqrt(sum(x * x for x in vector)), None, SIMILAR
    for entry in kept:
        if re.findall(r"\d+", entry["question"]) != re.findall(r"\d+", question):
            continue
        other = entry["vector"]
        product = size * math.sqrt(sum(x * x for x in other))
        near = sum(a * b for a, b in zip(vector, other, strict=True)) / product if product else 0.0
        if near >= score:
            best, score = entry, near
    return best


def confidence(message: dict[str, Any]) -> float:
    """What the model said about its own answer. No usable statement counts as no confidence."""
    try:
        value = float(json.loads(message.get("content") or "")["confidence"])
    except (ValueError, KeyError, TypeError):
        return 0.0
    return value if 0 <= value <= 1 else 0.0
