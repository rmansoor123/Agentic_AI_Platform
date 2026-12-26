"""Everything a definition names must exist, or the agent would fail with its first customer (DEV-F01)."""

from dataclasses import dataclass, field
from typing import Any

from schemas.definition import Problem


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
    region = d["models"]["residency"]
    for step, wanted in d["models"].items():
        if not isinstance(wanted, dict):
            continue
        tiers = {"tier": wanted["tier"]}
        if wanted.get("cascade"):
            tiers["cascade.to"] = wanted["cascade"]["to"]
        for part, tier in tiers.items():
            if not any(
                m["status"] == "active"
                and m["tier"] == tier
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
