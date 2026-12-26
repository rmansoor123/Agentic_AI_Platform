package platform.definitions

import rego.v1

# Safety rules for an agent definition (DEV-F02). Its shape was checked before; these compare its parts.
# input.definition is the document, input.tool_tiers maps every registered tool to its risk tier.
# "deny" is the name conftest looks for, so the same file also works there: --namespace platform.definitions
version := "definitions@0.1.0"

decision := {"allowed": count(deny) == 0, "violations": sort([v | some v in deny]), "policy_version": version}

d := input.definition

# As in tools.rego, each check negates a helper, so a missing field refuses instead of passing.
deny contains finding("document", "", "no definition with a risk tier and tools was given") if not readable

readable if {
	d.risk.tier in {"L0", "L1", "L2", "L3", "L4"}
	is_object(input.tool_tiers)
}

tools contains name if {
	some t in d.tools
	is_string(t)
	name := t
}

tools contains name if {
	some t in d.tools
	is_object(t)
	some name, _ in t
}

confirmed := {t | some t in d.hitl.confirm}

reviewed := {a.action | some a in d.hitl.approve}

deny contains finding("tool_registered", "tools", sprintf("%s is not a registered tool", [t])) if {
	some t in tools
	not input.tool_tiers[t]
}

deny contains finding("t3_confirm", "hitl.confirm", sprintf("%s is tier T3, so the user must confirm it: add it here", [t])) if {
	some t in tools
	input.tool_tiers[t] == "T3"
	not t in confirmed
}

deny contains finding("t4_people_only", "tools", sprintf("%s is tier T4, which belongs to people: remove it, or name its reviewers in hitl.approve", [t])) if {
	some t in tools
	input.tool_tiers[t] == "T4"
	not t in reviewed
}

# A rule about a tool the agent does not have is a typo, and the tool that was meant stays unprotected.
deny contains finding("hitl_known_tool", sprintf("hitl.%s", [part]), sprintf("%s is not in this agent's tools", [t])) if {
	some part in ["confirm", "step_up"]
	some t in d.hitl[part]
	not t in tools
}

# Otherwise an agent that can act on its own would be approved without anyone looking at it.
deny contains finding("tier_fits_tools", "risk.tier", sprintf("%s is tier %s, so the agent is at least L2", [t, input.tool_tiers[t]])) if {
	some t in tools
	input.tool_tiers[t] in {"T3", "T4"}
	not above_low
}

high_risk if d.risk.tier in {"L3", "L4"}

above_low if d.risk.tier in {"L2", "L3", "L4"}

deny contains finding("guardrail_profile", "risk.guardrail_profile", sprintf("required from tier L2; this agent is %s", [d.risk.tier])) if {
	above_low
	not has_profile
}

has_profile if count(d.risk.guardrail_profile) > 0

deny contains finding("golden_dataset", "evals.datasets", "add at least one golden dataset, such as support-golden@v3") if not dataset("golden")

deny contains finding("adversarial_dataset", "evals.datasets", sprintf("an adversarial dataset is required from tier L3; this agent is %s", [d.risk.tier])) if {
	high_risk
	not dataset("adversarial")
}

dataset(kind) if {
	some name in d.evals.datasets
	contains(name, sprintf("-%s@", [kind]))
}

deny contains finding("hard_thresholds", "evals.thresholds.hard", "from tier L3 at least one hard threshold must be able to block a release") if {
	high_risk
	not has_hard
}

has_hard if count(d.evals.thresholds.hard) > 0

never_remembered := {"pan", "bank_account", "ssn", "health"}

deny contains finding("blocked_categories", "memory.blocked_categories", sprintf("%s must always be blocked: add it", [c])) if {
	some c in never_remembered
	not blocked(c)
}

blocked(c) if c in d.memory.blocked_categories

deny contains finding("agent_card", "governance.agent_card", "agents that take part in decisions (L4) need agent_card: required") if {
	d.risk.tier == "L4"
	not has_card
}

has_card if d.governance.agent_card == "required"

# conftest wants the text in "msg", and keeps the names deny, violation and warn for itself.
finding(rule, path, message) := {"rule": rule, "path": path, "msg": message}
