"""How long the platform itself takes, apart from the models, tools and services it waits for.

    with watch("tool_call"):            # writes one line when it ends
        with waiting("tool"):           # this part is somebody else's time
            ...

The load test reads the lines (scripts/load.py). Waits that overlap, as in parallel branches, are counted once."""

import json
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

Wait = tuple[str, float, float]
_waits: ContextVar[list[Wait] | None] = ContextVar("waits", default=None)


def covered(waits: list[Wait], kinds: set[str]) -> float:
    """Seconds in which at least one wait of these kinds was going on."""
    total, end = 0.0, float("-inf")
    for _, a, b in sorted((w for w in waits if w[0] in kinds), key=lambda w: w[1]):
        total += max(0.0, b - max(a, end))
        end = max(end, b)
    return total


@contextmanager
def watch(what: str, **facts: Any) -> Iterator[None]:
    waits: list[Wait] = []
    mark, started = _waits.set(waits), time.monotonic()
    try:
        yield
    finally:
        total = time.monotonic() - started
        _waits.reset(mark)
        kinds = {w[0] for w in waits}
        line = {"timing": what, "total_ms": round(total * 1000, 1)} | facts
        line |= {f"{k}_ms": round(covered(waits, {k}) * 1000, 1) for k in sorted(kinds)}
        line["own_ms"] = round((total - covered(waits, kinds)) * 1000, 1)
        sys.stdout.write(json.dumps(line) + "\n")


@contextmanager
def waiting(kind: str) -> Iterator[None]:
    waits, started = _waits.get(), time.monotonic()
    try:
        yield
    finally:
        if waits is not None:
            waits.append((kind, started, time.monotonic()))
