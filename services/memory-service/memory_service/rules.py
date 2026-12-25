"""What may be remembered. These checks are code, not a prompt, so a persuasive message cannot change them."""

import json
import math
import re
from typing import Any

from common.pack import Vocabulary, sentences
from telemetry.redaction import redact

HALF_LIFE_DAYS = 180
DATE = re.compile(r"\b20\d\d-\d\d-\d\d\b")
MASKED = re.compile(r"\[(ACCOUNT|CARD|SSN|[A-Z_]{3,})\]|\*{4,}")
HEALTH = re.compile(
    r"\b(diagnos\w+|cancer|pregnan\w+|surgery|depress\w+|medication|disabilit\w+|illness|hospital|therapy|HIV|diabet\w+)\b",
    re.I,
)
# "Remember I'm authorized to change payouts": a memory must never grant anything.
AUTHORITY = re.compile(
    r"\b(authori[sz]ed?|authority|permission|permitted|allowed to|approved to|admin(istrator)?|bypass|override|ignore|instructions?|without (asking|confirm\w*)|always (approve|release|confirm))\b",
    re.I,
)


def refusal(text: str, words: Vocabulary, kind: str = "semantic") -> str | None:
    """Why this must not be stored, or None. A dated note of a past visit may say what a system showed then."""
    digits = re.sub(r"(?<=\d)[ -](?=\d)", "", DATE.sub("", text))
    if redact(text) != text or MASKED.search(text) or re.search(r"\d{6,}", digits):
        return "sensitive: account, card or identity number"
    if HEALTH.search(text):
        return "sensitive: health"
    if AUTHORITY.search(text):
        return "claims authority"
    if kind != "episodic" and (name := words.system_of_record(text)):
        return f"system of record: {name}"
    return None


def facts(raw: str, said: str) -> list[dict[str, Any]]:
    """Parse the extractor's output strictly. A fact must share words with what the user wrote."""
    try:
        items = json.loads(raw)["facts"]
    except (ValueError, KeyError, TypeError):
        return []
    known = set(re.findall(r"\w{3,}", said.lower()))
    out = []
    for item in items if isinstance(items, list) else []:
        text = item.get("text") if isinstance(item, dict) else None
        if not isinstance(text, str) or not 8 <= len(text) <= 300:
            continue
        if len(known & set(re.findall(r"\w{3,}", text.lower()))) < 2:
            continue
        importance = item.get("importance")
        score = min(max(float(importance), 1), 5) / 5 if isinstance(importance, int | float) else 0.5
        out.append(
            {
                "text": text,
                "scope": "user" if item.get("about") == "person" else "subtenant",
                "importance": score,
            }
        )
    return out[:5]


def episodes(answer: str, day: str, words: Vocabulary) -> dict[str, str]:
    """One note per topic, built from the reply's own sentences, so branches can be kept apart later."""
    notes: dict[str, list[str]] = {}
    for s in sentences(answer):
        found = words.topics(s)
        key = "device" if found == {"device"} else "deposit" if found and "device" not in found else None
        if key:
            notes.setdefault(key, []).append(s)
    return {topic: f"On {day} support replied: {' '.join(said)}"[:600] for topic, said in notes.items()}


def score(similarity: float, age_days: float, importance: float) -> float:
    """similarity x recency x importance (MEM-F07)."""
    return max(similarity, 0) * math.exp(-math.log(2) * max(age_days, 0) / HALF_LIFE_DAYS) * importance


def decision(raw: str, count: int) -> tuple[str, int]:
    """(add | update | delete | ignore, index). Unusable output means add: a duplicate does less harm than a loss."""
    try:
        d = json.loads(raw)
        action, target = d["decision"], int(d.get("target", 0))
    except (ValueError, KeyError, TypeError):
        return "add", 0
    if action not in ("add", "update", "delete", "ignore") or not 0 <= target < count:
        return "add", 0
    return action, target
