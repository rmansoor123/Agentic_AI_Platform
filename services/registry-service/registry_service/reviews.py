"""Who must approve which agent, how its status may change, and what a reviewer gets to see (ADR-0028)."""

from typing import Any

TIERS = ("L0", "L1", "L2", "L3", "L4")
NEEDED = {
    "L0": (),
    "L1": (),
    "L2": ("agent-security",),
    "L3": ("agent-security", "agent-privacy"),
    "L4": ("agent-security", "agent-privacy", "agent-risk"),
}
AUTOMATIC, EXISTING = "policy", "existing"
MOVES = {
    "draft": {"pilot", "retired"},
    "pilot": {"production", "retired"},
    "production": {"retired"},
    "retired": set(),
}


def review_tier(declared: str, in_service: str, tool_tiers: list[str]) -> str:
    """The tier that decides who reviews. A version cannot escape review by declaring less than its agent has, or
    less than its tools need."""
    floor = "L2" if {"T3", "T4"} & set(tool_tiers) else "L0"
    return max(declared, in_service, floor, key=TIERS.index)


def missing(tier: str, decisions: list[dict[str, Any]]) -> list[str]:
    """Roles that have not approved. decisions: oldest first; the last word of each role counts."""
    last = {d["reviewer_role"]: d["decision"] for d in decisions}
    if last.get(EXISTING):
        return []
    return [role for role in NEEDED[tier] if last.get(role, "rejected") == "rejected"]


def _flat(value: Any, path: str = "") -> dict[str, Any]:
    if isinstance(value, dict) and value:
        return {
            k: v for key, x in value.items() for k, v in _flat(x, f"{path}.{key}" if path else key).items()
        }
    return {path: value}


def changes(old: dict[str, Any] | None, new: dict[str, Any]) -> list[dict[str, Any]]:
    """What a new version changes, field by field."""
    if old is None:
        return []
    was, now = _flat(old), _flat(new)
    return [
        {"path": p, "was": was.get(p), "now": now.get(p)}
        for p in sorted(was.keys() | now.keys())
        if was.get(p) != now.get(p)
    ]


def card(d: dict[str, Any], tools: list[dict[str, Any]]) -> dict[str, Any]:
    """The agent on one page, taken from its definition so it cannot go out of date (TRUST-F27)."""
    purpose, risk, hitl = d.get("purpose", {}), d["risk"], d.get("hitl", {})
    return {
        "goal": purpose.get("goal"),
        "for": purpose.get("audience"),
        "must_not": purpose.get("out_of_scope", []),
        "accountable": d["metadata"]["accountable_user"],
        "tier": risk["tier"],
        "data_classes": risk.get("data_classes", []),
        "guardrail_profile": risk.get("guardrail_profile"),
        "tools": [{"name": t["name"], "tier": t["risk_tier"]} for t in tools],
        "user_confirms": hitl.get("confirm", []),
        "people_decide": [a["action"] for a in hitl.get("approve", [])],
        "remembers": d.get("memory", {}).get("types", []),
        "tested_on": d.get("evals", {}).get("datasets", []),
        "monthly_budget_usd": d.get("budgets", {}).get("monthly_usd"),
        "fairness_report": d.get("governance", {}).get("fairness_report", "not required"),
    }
