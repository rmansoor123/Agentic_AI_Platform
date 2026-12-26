"""Quality of real conversations: experiments with automatic rollback, daily scoring, and cases from complaints.

The arithmetic is here, free of I/O. main.py does the reading and writing."""

import math
from typing import Any

SAMPLE, SAMPLE_MIN = (
    0.05,
    5,
)  # 5% of a day's conversations; on a quiet day a few more, or the average means nothing
MIN_RUNS = 5  # before a canary can be judged
MAX_ERRORS = 0.10
SAME = (
    0.45  # measured for all-MiniLM-L6-v2: cosine similarity at which two complaints are about the same thing
)


def breach(stats: dict[str, Any], slo_latency_s: float | None) -> str | None:
    """Why this version must be taken out of service, or None."""
    n = stats["runs"]
    if n < MIN_RUNS:
        return None
    if stats["failed"] / n > MAX_ERRORS:
        return f"{stats['failed']} of {n} conversations ended in an error"
    if stats["corrected"] / n > MAX_ERRORS:
        return f"{stats['corrected']} of {n} answers had to be corrected by a safety rule"
    if slo_latency_s and stats["p95_s"] is not None and stats["p95_s"] > slo_latency_s:
        return f"95% of first answers took up to {stats['p95_s']:.1f} s, the target is {slo_latency_s:g} s"
    return None


def difference(good_a: int, n_a: int, good_b: int, n_b: int) -> dict[str, float | None]:
    """Two shares and how likely a gap this large is by chance (two-sided z-test)."""
    if not n_a or not n_b:
        return {"a": None, "b": None, "p_value": None}
    a, b, pooled = good_a / n_a, good_b / n_b, (good_a + good_b) / (n_a + n_b)
    spread = math.sqrt(pooled * (1 - pooled) * (1 / n_a + 1 / n_b))
    p = math.erfc(abs(a - b) / spread / math.sqrt(2)) if spread else 1.0
    return {"a": round(a, 3), "b": round(b, 3), "p_value": round(p, 4)}


def sample_size(conversations: int) -> int:
    return min(conversations, max(SAMPLE_MIN, math.ceil(conversations * SAMPLE)))


def points(scores: dict[str, int]) -> float:
    """Rubric grades from 1 to 5 as one number from 0 to 100."""
    return round(sum(s - 1 for s in scores.values()) / (4 * len(scores)) * 100, 1)


def cosine(a: list[float], b: list[float]) -> float:
    size = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return sum(x * y for x, y in zip(a, b, strict=True)) / size if size else 0.0


def cluster(
    known: list[tuple[str, list[float]]], new: list[tuple[str, list[float]]]
) -> dict[str | int, list[str]]:
    """Puts each complaint with the nearest group, or starts one. A string key is a group that existed already."""
    size = len(new[0][1]) if new else 0  # a group from before a change of embedding model cannot be compared
    groups: list[tuple[str | int, list[float]]] = [g for g in known if len(g[1]) == size]
    out: dict[str | int, list[str]] = {}
    for i, (trace, vector) in enumerate(new):
        near = max(groups, key=lambda g: cosine(g[1], vector), default=None)
        if near is None or cosine(near[1], vector) < SAME:
            near = (i, vector)
            groups.append(near)
        out.setdefault(near[0], []).append(trace)
    return out
