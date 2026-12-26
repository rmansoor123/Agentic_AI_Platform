"""Ideas for new agents: how much is it worth, how risky is it, and does something like it exist already (DEV-F08)."""

from typing import Any

from common.embedding import embedder
from pydantic import BaseModel, Field

ALIKE = (
    0.55  # above this, two descriptions are about the same job; measured on this embedding model, not exact
)


class Idea(BaseModel):
    title: str = Field(min_length=3, max_length=100)
    problem: str = Field(min_length=20, max_length=1000)
    people_per_week: int = Field(ge=0, le=10_000_000)
    minutes_each: float = Field(ge=0, le=600)
    data_ready: int = Field(ge=1, le=5)  # 5: the data and the tools exist already
    decides_about_people: bool = False  # credit, hiring, access to a service
    moves_money_or_changes_records: bool = False
    private_data: bool = False


def tier(i: Idea) -> str:
    if i.decides_about_people:
        return "L4"
    if i.moves_money_or_changes_records:
        return "L3" if i.private_data else "L2"
    return "L2" if i.private_data else "L1"


def score(i: Idea) -> dict[str, float]:
    """0 to 100. Time saved counts most; half the points for time are reached at 40 hours a week."""
    hours = i.people_per_week * i.minutes_each / 60
    parts = {
        "time_saved": 55 * hours / (hours + 40),
        "feasibility": 25 * (i.data_ready - 1) / 4,
        "low_risk": 20 * {"L1": 1, "L2": 0.75, "L3": 0.4, "L4": 0.1}[tier(i)],
    }
    return {k: round(v, 1) for k, v in parts.items()} | {
        "total": round(sum(parts.values()), 1), "hours_per_week": round(hours, 1),
    }  # fmt: skip


def vectors(texts: list[str]) -> list[list[float]]:
    return embedder().vectors(texts)[0] if texts else []


def alike(mine: list[float], others: list[dict[str, Any]]) -> list[dict[str, Any]]:
    found = [
        {k: v for k, v in o.items() if k != "vector"} | {"likeness": round(sum(a * b for a, b in zip(mine, o["vector"], strict=True)), 2)}
        for o in others
    ]  # fmt: skip
    return sorted((f for f in found if f["likeness"] >= ALIKE), key=lambda f: -f["likeness"])[:3]
