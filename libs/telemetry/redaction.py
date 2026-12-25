"""Pattern redaction applied before any span leaves the process."""

import re
from typing import Any

_SSN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_CARD = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
_BANK = re.compile(r"(?<!\d)\d{9,17}(?!\d)")


def _luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch) * (2 if i % 2 else 1)
        total += n - 9 if n > 9 else n
    return total % 10 == 0


def _card(match: re.Match[str]) -> str:
    return "[CARD]" if _luhn(re.sub(r"\D", "", match[0])) else match[0]


def redact(text: str) -> str:
    return _BANK.sub("[ACCOUNT]", _CARD.sub(_card, _SSN.sub("[SSN]", text)))


def redact_value(value: Any) -> Any:
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, tuple | list):
        return tuple(redact_value(v) for v in value)
    return value
