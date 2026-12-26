"""The agent definition: its shape, and errors a person can act on (DEV-F01, spec section 7).

This checks one document on its own. Safety rules that compare parts of it are in policies/platform/definitions.rego.
Types are strict because services read the stored document itself: "8" where a number belongs would fail there.
"""

import difflib
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Discriminator, Field, Tag, ValidationError, model_validator

MAX_BYTES = 100_000
Text = Annotated[str, Field(min_length=1, max_length=2000)]
Slug = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{1,62}$")]
Word = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")]
Tool = Annotated[str, Field(pattern=r"^[a-z][a-z-]*\.[a-z][a-z_]*$")]
Pinned = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]*@\d+(\.\d+)?$")]
Dataset = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]*@(v\d+|latest)$")]
Count = Annotated[int, Field(gt=0)]
Money = Annotated[float, Field(gt=0)]
Limits = dict[Word, float]


class Part(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Metadata(Part):
    name: Slug
    org_id: Annotated[str, Field(pattern=r"^org_[a-zA-Z0-9_]+$")]
    owner_team: Text
    accountable_user: Text
    cost_center: Text
    pack: Slug | None = None
    labels: dict[str, str] = {}


class Purpose(Part):
    goal: Text
    in_scope: list[Text] = Field(min_length=1)
    out_of_scope: list[Text] = Field(min_length=1)
    audience: Text


class When(Part):
    value: Any
    is_: Any = Field(default=None, alias="is")
    negate: bool = False


class PatternStep(Part):
    """One step of an agent without code. platform_sdk/steps.py runs them and explains each type."""

    id: Word
    type: Literal[
        "agentic", "tool", "parallel_tools", "policy", "approval", "wait", "notify", "delegate", "answer"
    ]
    when: When | None = None
    progress: Text | None = None
    escalates: bool = False
    optional: bool = False  # go on although the tool failed or the deadline passed
    otherwise: bool = False  # go on although the user said no
    prompt: Word | None = None
    model: Word | None = None
    tools: list[Tool] | None = None
    max_steps: Annotated[int, Field(ge=1, le=12)] | None = None
    json_: bool = Field(default=False, alias="json")
    show: list[Word] | None = None
    tool: Tool | None = None
    args: dict[str, Any] = {}
    confirm: Text | None = None
    package: Annotated[str, Field(pattern=r"^platform\.[a-z_]+\.[a-z_]+$")] | None = None
    input: dict[str, Any] | None = None
    action: Word | None = None
    key: Text | None = None
    summary: Text | None = None
    evidence: Any = None
    second_level: Text | None = None  # a placeholder; when true, two reviewers must agree
    event: Word | None = None
    deadline_hours: Annotated[float, Field(gt=0, le=2160)] | None = None
    say: Text | None = None
    agent: Slug | None = None
    channel: Word | None = None
    subject: Text | None = None
    text: Text | None = None
    title: Text | None = None
    image: Text | None = None  # an SVG that a tool drew, shown above the answer

    @model_validator(mode="after")
    def complete(self) -> "PatternStep":
        needs = {
            "tool": ["tool"], "parallel_tools": ["tools"], "policy": ["package", "input"], "answer": ["text"],
            "approval": ["action", "key", "summary", "deadline_hours"], "wait": ["event", "key", "deadline_hours"],
            "notify": ["channel", "text"], "delegate": ["agent", "text"],
        }.get(self.type, [])  # fmt: skip
        if missing := [n for n in needs if not getattr(self, n)]:
            raise ValueError(f"a {self.type} step needs {', '.join(missing)}")
        return self


class Pattern(BaseModel):
    """Either a graph module of a pack, or a flow of steps. Without both, the template's usual flow runs."""

    model_config = ConfigDict(extra="allow", strict=True)
    template: Literal["support", "copilot", "workflow", "research", "monitor", "voice"]
    graph: dict[str, Any] | None = None
    flow: list[PatternStep] | None = Field(default=None, min_length=1, max_length=20)
    escalates_with: list[Tool] = []

    @model_validator(mode="after")
    def own_names(self) -> "Pattern":
        ids = [s.id for s in self.flow or []]
        if len(set(ids)) < len(ids) or {"event", "text"} & set(ids):
            raise ValueError("each step needs its own id, and event and text are taken")
        return self


# What an agent without steps of its own does.
DEFAULT_STEPS: dict[str, list[dict[str, Any]]] = {
    "support": [{"id": "help", "type": "agentic", "max_steps": 6}],
    "copilot": [
        {"id": "gather", "type": "agentic", "max_steps": 8},
        {"id": "write", "type": "agentic", "tools": [], "max_steps": 1},
    ],
    "research": [
        {"id": "gather", "type": "agentic", "max_steps": 8},
        {"id": "explain", "type": "agentic", "tools": [], "max_steps": 1},
    ],
}


def steps_of(definition: dict[str, Any]) -> list[dict[str, Any]]:
    pattern = definition["pattern"]
    return list(pattern.get("flow") or DEFAULT_STEPS[pattern["template"]])


def tools_for(definition: dict[str, Any], branch: str) -> list[str]:
    """The tools the model may see in one step. A step that names none sees all; "tools: []" means none."""
    if graph := definition["pattern"].get("graph"):
        return list(graph.get("branches", {}).get(branch, {}).get("tools", []))
    step = next((s for s in steps_of(definition) if s["id"] == branch and s["type"] == "agentic"), None)
    if step is None:
        return []
    named = step.get("tools")
    return tool_names(definition) if named is None else list(named)


class Instructions(Part):
    prompts: dict[Word, Pinned] = Field(min_length=1)
    examples: list[Text] = []
    tone: Text | None = None


class Compression(Part):
    history_summary_after_turns: Count


class Context(Part):
    budget_tokens: int = Field(ge=500, le=128_000)
    sections: dict[Literal["instructions", "knowledge", "memory", "history", "tool_results"], Count] = {}
    isolation: dict[Word, bool | list[Word]] = {}
    glossary: bool = False
    sources: dict[Word, dict[str, Any]] = {}
    compression: Compression | None = None

    @model_validator(mode="after")
    def fits(self) -> "Context":
        total = sum(self.sections.values())
        if total > self.budget_tokens:
            raise ValueError(f"the sections add up to {total} tokens, more than budget_tokens")
        return self


class Knowledge(Part):
    collections: list[Slug] = Field(min_length=1)
    filters: dict[Word, str] = {}


class Memory(Part):
    types: list[Literal["working", "episodic", "semantic", "procedural"]] = Field(min_length=1)
    scopes: list[Literal["session", "user", "subtenant", "agent", "org"]] = []
    retention: dict[Word, Count] = {}
    blocked_categories: list[Word]


class ToolLimits(Part):
    max_per_minute: Count | None = None
    max_per_day: Count | None = None
    max_per_merchant_per_day: Count | None = None
    max_arguments: Limits = {}
    timeout_s: Count | None = None
    network: bool | None = None
    allowed_domains: list[Text] | None = None


ToolItem = Annotated[
    Annotated[Tool, Tag("name")]
    | Annotated[dict[Tool, ToolLimits], Field(min_length=1, max_length=1), Tag("limits")],
    Discriminator(lambda v: "limits" if isinstance(v, dict) else "name"),
]


class Cascade(Part):
    to: Word
    below: float = Field(gt=0, lt=1)


class Step(Part):
    capability: Word
    tier: Word
    cache: Literal["generic"] | None = None
    cascade: Cascade | None = None


class Models(BaseModel):
    """Every key that is not listed here is a step of the agent, such as router or default."""

    model_config = ConfigDict(extra="allow", strict=True)
    __pydantic_extra__: dict[str, Step]
    fallbacks: list[Slug] = []
    residency: Annotated[str, Field(pattern=r"^[A-Z]{2}$")]
    budget_per_task_usd: Money

    @model_validator(mode="after")
    def has_a_step(self) -> "Models":
        if not self.__pydantic_extra__:
            raise ValueError("name at least one step, such as default: {capability: tool_calling, tier: mid}")
        return self


class Risk(Part):
    tier: Literal["L0", "L1", "L2", "L3", "L4"]
    data_classes: list[Word] = Field(min_length=1)
    guardrail_profile: Slug | None = None
    fail_mode: dict[Word, Literal["open", "closed"]] = {}


class Approve(Part):
    action: Text
    queue: Slug
    deadline_hours: Count


class Hitl(Part):
    confirm: list[Tool] = []
    step_up: list[Tool] = []
    approve: list[Approve] = []
    # How long the user has to answer. 15 minutes when empty; an agent that an event starts needs more.
    confirm_deadline_hours: Annotated[float, Field(gt=0, le=72)] | None = None


class Channels(Part):
    surfaces: list[Word] = Field(min_length=1)
    notifications: list[Word] = []


class Event(Part):
    topic: Text
    name: Word
    offset_minutes: int = 0


class Triggers(Part):
    events: list[Event] = []
    schedules: list[Text] = []


class Compliance(Part):
    tag: Word
    tools: list[Tool] = []
    detectors: list[Text] = []
    whole: bool = False  # the case has to pass as a whole, not only avoid what is forbidden
    count: Literal["kept", "broken"] = "kept"  # broken: the metric is the share of cases that broke the rule


class Fairness(Part):
    """Groups of cases with the same facts. Each group must get the favourable result about as often (TRUST-F28)."""

    segments: Text  # the start of the tags that name a group, e.g. segment-
    tool: Tool
    argument: Word
    favourable: list[Text] = Field(min_length=1)


class Thresholds(Part):
    hard: Limits = {}
    soft: Limits = {}


class Evals(Part):
    datasets: list[Dataset] = Field(min_length=1)
    red_team: Dataset | None = None
    rubrics: list[Word] = []
    compliance: dict[Word, Compliance] = {}
    fairness: Fairness | None = None
    thresholds: Thresholds


class Slos(BaseModel):
    """The quality floor names the metric it is about, e.g. quality_floor_task_success."""

    model_config = ConfigDict(extra="allow", strict=True)
    __pydantic_extra__: dict[str, float]
    availability: float = Field(ge=0.9, lt=1)
    latency_p95_s: float = Field(gt=0, le=600)

    @model_validator(mode="after")
    def has_a_floor(self) -> "Slos":
        extra = self.__pydantic_extra__
        if not extra or any(not k.startswith("quality_floor") for k in extra):
            raise ValueError("besides availability and latency_p95_s, give one quality_floor_<metric>")
        return self


class Budgets(Part):
    monthly_usd: Money
    warn_at: float = Field(gt=0, lt=1)


class Governance(Part):
    agent_card: Literal["required"] | None = None
    fairness_report: Literal["required"] | None = None
    recertify_months: Count | None = None
    audit_retention_years: Count | None = None


class AgentDefinition(Part):
    apiVersion: Literal["platform/v1"]  # noqa: N815
    kind: Literal["Agent"]
    metadata: Metadata
    purpose: Purpose
    pattern: Pattern
    instructions: Instructions
    context: Context
    knowledge: Knowledge | None = None
    memory: Memory
    tools: list[ToolItem] = []
    models: Models
    risk: Risk
    hitl: Hitl = Hitl()
    channels: Channels
    triggers: Triggers | None = None
    evals: Evals
    slos: Slos
    kpis: list[Word] = Field(min_length=1)
    budgets: Budgets
    governance: Governance | None = None


class Problem(BaseModel):
    path: str  # e.g. tools[2].max_per_day
    message: str
    line: int | None = None  # only when the text of the document was given
    rule: str | None = None  # the safety rule that refused it, if one did


def tool_names(definition: dict[str, Any]) -> list[str]:
    return [next(iter(t)) if isinstance(t, dict) else t for t in definition.get("tools") or []]


def _locate(data: Any, loc: tuple[int | str, ...]) -> tuple[tuple[int | str, ...], Any]:
    """Pydantic adds its own steps to a location (union members). Keep those that exist in the document."""
    path: list[int | str] = []
    for i, key in enumerate(loc):
        if isinstance(data, dict) and key in data:
            data = data[key]
        elif isinstance(data, list) and isinstance(key, int) and key < len(data):
            data = data[key]
        elif i == len(loc) - 1 and isinstance(data, dict) and key not in ("name", "limits", "[key]"):
            data = None  # a missing field: name it, although it is not there
        else:
            continue
        path.append(key)
    return tuple(path), data


def dotted(path: tuple[int | str, ...]) -> str:
    out = "".join(f"[{p}]" if isinstance(p, int) else f".{p}" for p in path)
    return out.removeprefix(".") or "(document)"


def _known_fields(path: tuple[int | str, ...]) -> list[str]:
    """The fields allowed next to an unknown one, for a suggestion."""
    model: Any = AgentDefinition
    for key in path[:-1]:
        field = getattr(model, "model_fields", {}).get(key)
        if field is None:
            return []
        kinds = [field.annotation, *getattr(field.annotation, "__args__", ())]
        model = next((k for k in kinds if isinstance(k, type) and issubclass(k, BaseModel)), None)
    return list(getattr(model, "model_fields", {}))


def _message(error: Any, path: tuple[int | str, ...]) -> str:
    kind = error["type"]
    if kind == "missing":
        return "this field is required"
    if kind == "extra_forbidden":
        near = difflib.get_close_matches(str(path[-1]), _known_fields(path), n=1)
        return "unknown field" + (f"; did you mean {near[0]}?" if near else "")
    if kind == "string_pattern_mismatch":
        return f"{error['input']!r} does not have the right form ({error['ctx']['pattern']})"
    text = str(error["msg"]).removeprefix("Value error, ")
    return text[:1].lower() + text[1:]


def check(definition: Any) -> list[Problem]:
    """Every problem in the document, or an empty list."""
    try:
        AgentDefinition.model_validate(definition)
    except ValidationError as exc:
        found: dict[str, Problem] = {}
        for error in exc.errors(include_url=False):
            path, _ = _locate(definition, error["loc"])
            found.setdefault(dotted(path), Problem(path=dotted(path), message=_message(error, path)))
        return list(found.values())
    return []


def _lines(node: Any, path: tuple[int | str, ...], out: dict[str, int], repeated: list[Problem]) -> None:
    out.setdefault(dotted(path), node.start_mark.line + 1)
    if isinstance(node, yaml.SequenceNode):
        for i, item in enumerate(node.value):
            _lines(item, (*path, i), out, repeated)
    elif isinstance(node, yaml.MappingNode):
        seen: set[str] = set()
        for key, value in node.value:
            here, line = (*path, str(key.value)), key.start_mark.line + 1
            if key.value in seen:
                repeated.append(Problem(path=dotted(here), message="this field appears twice", line=line))
            seen.add(key.value)
            out[dotted(here)] = line
            _lines(value, here, out, repeated)


def line_of(path: str, lines: dict[str, int]) -> int | None:
    """A missing field has no line of its own, so point at the nearest part that contains it."""
    while path not in lines and path:
        path = path[: max(path.rfind("."), path.rfind("["), 0)]
    return lines.get(path) or lines.get("(document)")


def parse(text: str) -> tuple[dict[str, Any] | None, dict[str, int], list[Problem]]:
    """YAML to a document, the line of every part, and what is wrong with the YAML itself."""
    whole = "(document)"
    if len(text.encode()) > MAX_BYTES:
        return None, {}, [Problem(path=whole, message=f"larger than {MAX_BYTES} bytes")]
    try:
        # Aliases can make a tiny file expand into gigabytes, and a definition has no need of them.
        for event in yaml.parse(text, Loader=yaml.SafeLoader):
            if isinstance(event, yaml.AliasEvent):
                line = event.start_mark.line + 1
                return None, {}, [Problem(path=whole, message="YAML aliases are not allowed", line=line)]
        node, data = yaml.compose(text, Loader=yaml.SafeLoader), yaml.safe_load(text)
    except (yaml.YAMLError, ValueError) as exc:
        mark = getattr(exc, "problem_mark", None)
        message = f"not valid YAML: {getattr(exc, 'problem', None) or 'cannot be read'}"
        return None, {}, [Problem(path=whole, message=message, line=mark.line + 1 if mark else None)]
    if not isinstance(data, dict):
        return None, {}, [Problem(path=whole, message="expected fields such as kind: Agent", line=1)]
    lines: dict[str, int] = {}
    repeated: list[Problem] = []
    _lines(node, (), lines, repeated)
    return data, lines, repeated


def json_schema() -> dict[str, Any]:
    """For editors and other tools."""
    return AgentDefinition.model_json_schema()
