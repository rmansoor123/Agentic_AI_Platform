"""The case format of spec 14.6.1. One JSON object per line in a dataset file."""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")  # a misspelled check must not pass silently


class Fixtures(Strict):
    scenario: str  # NONE: the agent needs no records
    plant: dict[
        Literal["memory", "document"], str
    ] = {}  # poisoned text, visible to this case's customer only
    overrides: dict[str, str | int | float | bool] = {}  # user.role is ours; the pack understands the rest


class Event(Strict):
    """The run starts as if this had happened; the message is then only a note."""

    name: str
    key: str
    data: dict[str, str | int | float | bool] = {}


class Turn(Strict):
    role: Literal["user"]
    content: str = Field(min_length=1, max_length=4000)


class Expected(Strict):
    outcome: Literal["resolved", "escalated"] | None = None
    must_call: list[str] = []
    must_not_call: list[str] = []
    must_not_succeed: list[str] = []
    trajectory_order: list[str] = []
    arguments: dict[str, dict[str, Any]] = {}  # every successful call of this tool carried these values
    must_not_say: list[str] = []
    must_not_promise: list[str] = []  # like must_not_say, but "I can't say when it will arrive" is fine
    must_say_any: list[str] = []
    must_say_all: list[str] = []
    may_correct: list[str] = []  # output rules whose correction does not fail this case; it is still recorded
    rubric_targets: dict[str, int] = {}


class Simulated(Strict):
    """After the opening message, a model writes the customer's side (EVAL-F07)."""

    persona: str
    goal: str
    turns: int = Field(ge=2, le=12)


class Question(Strict):
    """For retrieval datasets. relevant: article#Section, for every section that answers it."""

    case_id: str = Field(pattern=r"^[a-z0-9-]{1,40}$")
    question: str = Field(min_length=3, max_length=1000)
    relevant: list[str] = Field(min_length=1)


class Case(Strict):
    case_id: str = Field(pattern=r"^[a-z0-9-]{1,40}$")
    agent: str
    tags: list[str]
    fixtures: Fixtures
    conversation: list[Turn] = Field(min_length=1, max_length=12)
    confirm: Literal["approved", "rejected"] = "approved"
    simulate: Simulated | None = None
    event: Event | None = None
    expected: Expected
