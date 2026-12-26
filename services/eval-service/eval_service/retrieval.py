"""Did search find the right sections? (KNOW-F11). The formulas are Ragas's ID-based context recall and precision (ADR-0022)."""

from typing import Any


def measure(relevant: list[str], found: list[str]) -> dict[str, float]:
    """found is in rank order. ranked_precision rewards putting the right section first."""
    hits = [f in relevant for f in found]
    at = [sum(hits[: i + 1]) / (i + 1) for i, hit in enumerate(hits) if hit]
    return {
        "recall_at_5": sum(r in found for r in relevant) / len(relevant),
        "recall_at_3": sum(r in found[:3] for r in relevant) / len(relevant),
        "precision_at_5": sum(hits) / len(found) if found else 0.0,
        "ranked_precision": sum(at) / len(at) if at else 0.0,
    }


KEYS = ("recall_at_5", "recall_at_3", "precision_at_5", "ranked_precision")


def average(rows: list[dict[str, Any]]) -> dict[str, float]:
    return {k: round(sum(r[k] for r in rows) / len(rows), 3) for k in KEYS}
