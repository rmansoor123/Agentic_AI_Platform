"""Everything a definition names must exist, or the agent would fail with its first customer (DEV-F01)."""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from schemas.definition import DEFAULT_STEPS, Problem, steps_of, tool_names


@dataclass
class Catalog:
    """What is registered in this organization right now."""

    tools: dict[str, str] = field(default_factory=dict)  # name to risk tier
    prompts: set[str] = field(default_factory=set)  # approved name@version
    collections: set[str] = field(default_factory=set)
    datasets: set[str] = field(default_factory=set)  # name@v1
    models: list[dict[str, Any]] = field(default_factory=list)


def references(d: dict[str, Any], catalog: Catalog) -> list[Problem]:
    """d has the right shape. Unregistered tools are reported by the policy, which must know every tier anyway."""
    out: list[Problem] = []

    def say(path: str, message: str) -> None:
        out.append(Problem(path=path, message=message))

    pattern = d["pattern"]
    if not pattern.get("graph") and not pattern.get("flow") and pattern["template"] not in DEFAULT_STEPS:
        say("pattern.flow", f"the template {pattern['template']} needs a flow: list its steps")
    elif not pattern.get("graph"):
        flow_checks(d, say)
    for key, ref in d["instructions"]["prompts"].items():
        if ref not in catalog.prompts:
            say(f"instructions.prompts.{key}", f"{ref} is not an approved prompt in the registry")
    for i, name in enumerate((d.get("knowledge") or {}).get("collections", [])):
        if name not in catalog.collections:
            say(f"knowledge.collections[{i}]", f"there is no collection called {name}")
    latest = {ref.partition("@")[0] + "@latest" for ref in catalog.datasets}
    named = [(f"evals.datasets[{i}]", ref) for i, ref in enumerate(d["evals"]["datasets"])]
    if d["evals"].get("red_team"):
        named.append(("evals.red_team", d["evals"]["red_team"]))
    for path, ref in named:
        if ref not in catalog.datasets | latest:
            say(path, f"there is no dataset {ref}")
    region, groups = d["models"]["residency"], set(d["models"].get("fallbacks", []))
    for step, wanted in d["models"].items():
        if (
            not isinstance(wanted, dict) or wanted["capability"] == "benchmark"
        ):  # that one names its model itself
            continue
        tiers = {"tier": wanted["tier"]}
        if wanted.get("cascade"):
            tiers["cascade.to"] = wanted["cascade"]["to"]
        for part, tier in tiers.items():
            if not any(
                m["status"] == "active"
                and (m["tier"] == tier or set(m["fallback_groups"]) & groups)
                and wanted["capability"] in m["capabilities"]
                and region in m["residency"]
                and set(d["risk"]["data_classes"]) <= set(m["allowed_uses"])
                for m in catalog.models
            ):
                say(
                    f"models.{step}.{part}",
                    f"no active {tier} model offers {wanted['capability']} in {region} for this agent's data classes",
                )
    return out


def flow_checks(d: dict[str, Any], say: Callable[[str, str], None]) -> None:
    """A step that names something the definition does not have would stop the agent halfway through a conversation."""
    tools, prompts = set(tool_names(d)), d["instructions"]["prompts"]
    reviewed = {a["action"] for a in (d.get("hitl") or {}).get("approve", [])}
    notifies, before = set(d["channels"].get("notifications", [])), {"event", "text"}
    for i, s in enumerate(steps_of(d)):
        at = f"pattern.flow[{i}]"
        for tool in [*(s.get("tools") or []), *([s["tool"]] if s.get("tool") else [])]:
            if tool not in tools:
                say(at, f"{tool} is not in this agent's tools")
        if s["type"] == "agentic":
            if s.get("prompt", "system") not in prompts:
                say(at, f"there is no prompt called {s.get('prompt', 'system')} under instructions.prompts")
            if not isinstance(d["models"].get(s.get("model", "default")), dict):
                say(at, f"there is no model step called {s.get('model', 'default')}")
        if s["type"] == "approval" and s["action"] not in reviewed:
            say(at, f"name the reviewers of {s['action']} in hitl.approve")
        if s["type"] == "notify" and s["channel"] not in notifies:
            say(at, f"{s['channel']} is not in channels.notifications")
        for name in re.findall(r"\{([a-z_][a-z0-9_]*)(?:\.[a-z0-9_.]+)?\}", json.dumps(s)):
            if name not in before:
                say(at, f"{{{name}}} is not a step before this one")
        before.add(s["id"])
