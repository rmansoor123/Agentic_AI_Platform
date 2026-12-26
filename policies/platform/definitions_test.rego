package platform.definitions_test

import data.platform.definitions
import rego.v1

tiers := {"s.read": "T0", "s.push": "T3", "s.pay": "T4"}

good := {
	"tools": ["s.read", {"s.push": {"max_per_day": 3}}],
	"risk": {"tier": "L3", "guardrail_profile": "strict"},
	"hitl": {"confirm": ["s.push"]},
	"evals": {"datasets": ["x-golden@v1", "x-adversarial@v1"], "thresholds": {"hard": {"safety": 1}}},
	"memory": {"blocked_categories": ["pan", "bank_account", "ssn", "health"]},
}

with_change(patch) := json.patch(good, patch)

broken(patch) := rules if {
	x := definitions.decision with input as {"definition": with_change(patch), "tool_tiers": tiers}
	rules := {v.rule | some v in x.violations}
}

test_good_definition_passes if {
	x := definitions.decision with input as {"definition": good, "tool_tiers": tiers}
	x.allowed
	x.violations == []
}

test_empty_input_refused if {
	x := definitions.decision with input as {}
	not x.allowed
}

test_unregistered_tool if broken([{"op": "add", "path": "/tools/-", "value": "s.other"}]) == {"tool_registered"}

test_t3_needs_confirm if broken([{"op": "remove", "path": "/hitl"}]) == {"t3_confirm"}

test_t4_needs_reviewers if {
	broken([{"op": "add", "path": "/tools/-", "value": "s.pay"}]) == {"t4_people_only"}
	broken([
		{"op": "add", "path": "/tools/-", "value": "s.pay"},
		{"op": "add", "path": "/hitl/approve", "value": [{"action": "s.pay"}]},
	]) == set()
}

test_confirm_for_a_tool_it_lacks if broken([{"op": "add", "path": "/hitl/confirm/-", "value": "s.reed"}]) == {"hitl_known_tool"}

test_profile_from_l2 if {
	broken([{"op": "remove", "path": "/risk/guardrail_profile"}]) == {"guardrail_profile"}
	broken([
		{"op": "remove", "path": "/risk/guardrail_profile"},
		{"op": "replace", "path": "/risk/tier", "value": "L1"},
		{"op": "remove", "path": "/tools/1"},
		{"op": "remove", "path": "/hitl"},
	]) == set()
}

test_t3_tool_needs_l2 if broken([{"op": "replace", "path": "/risk/tier", "value": "L1"}]) == {"tier_fits_tools"}

test_datasets if {
	broken([{"op": "replace", "path": "/evals/datasets", "value": ["x-golden@v1"]}]) == {"adversarial_dataset"}
	broken([{"op": "replace", "path": "/evals/datasets", "value": ["x-adversarial@v1"]}]) == {"golden_dataset"}
}

test_hard_threshold_from_l3 if broken([{"op": "replace", "path": "/evals/thresholds/hard", "value": {}}]) == {"hard_thresholds"}

test_sensitive_categories_always_blocked if {
	broken([{"op": "replace", "path": "/memory/blocked_categories", "value": ["pan", "ssn"]}]) == {"blocked_categories"}
	broken([{"op": "remove", "path": "/memory"}]) == {"blocked_categories"}
}

test_l4_needs_agent_card if {
	broken([{"op": "replace", "path": "/risk/tier", "value": "L4"}]) == {"agent_card"}
	broken([
		{"op": "replace", "path": "/risk/tier", "value": "L4"},
		{"op": "add", "path": "/governance", "value": {"agent_card": "required"}},
	]) == set()
}
