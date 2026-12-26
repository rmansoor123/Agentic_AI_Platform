package platform.tools_test

import data.platform.tools
import rego.v1

req(tier, ctx) := {
	"action": {"tool": "s.t", "tool_tier": tier},
	"context": object.union({"grants": ["s.t"], "require_confirm": [], "confirmed": false}, ctx),
}

test_granted_low_tiers_allowed if {
	every tier in ["T0", "T1", "T2"] {
		tools.outcome == "allow" with input as req(tier, {})
	}
}

test_ungranted_denied if tools.outcome == "deny" with input as req("T0", {"grants": []})

test_empty_input_denied if tools.outcome == "deny" with input as {}

test_t3_confirm_then_allow if {
	tools.outcome == "confirm" with input as req("T3", {})
	tools.outcome == "allow" with input as req("T3", {"confirmed": true})
}

test_definition_tightens_t2 if {
	tools.outcome == "confirm" with input as req("T2", {"require_confirm": ["s.t"]})
	tools.outcome == "allow" with input as req("T2", {"require_confirm": ["s.t"], "confirmed": true})
}

test_t4_denied_even_if_confirmed if {
	d := tools.decision with input as req("T4", {"confirmed": true})
	d.outcome == "deny"
	d.reasons == ["tier_T4_humans_only"]
}

test_fourth_call_denied if {
	tools.outcome == "allow" with input as req("T3", {"confirmed": true, "calls_today": 2, "max_per_day": 3})
	tools.outcome == "deny" with input as req("T3", {"confirmed": true, "calls_today": 3, "max_per_day": 3})
}

test_each_missing_field_denied if {
	full := req("T0", {})
	every path in ["action/tool", "action/tool_tier", "context/grants", "context/require_confirm"] {
		tools.outcome == "deny" with input as json.remove(full, [path])
	}
}

test_limit_without_a_count_denied if tools.outcome == "deny" with input as req("T0", {"max_per_day": 3})

test_t4_with_reviewers_needs_their_approval if {
	tools.outcome == "approve" with input as req("T4", {"require_approval": ["s.t"], "confirmed": true})
	tools.outcome == "allow" with input as req("T4", {"require_approval": ["s.t"], "approved": true})
	tools.outcome == "deny" with input as req("T4", {"require_approval": ["other.tool"], "approved": true})
}

test_approval_outranks_confirmation if {
	tools.outcome == "approve" with input as req("T3", {"require_approval": ["s.t"]})
	tools.outcome == "confirm" with input as req("T3", {"require_approval": ["s.t"], "approved": true})
}

spend(n) := object.union(req("T0", {"max_arguments": {"amount": 50}}), {"action": {
	"tool": "s.t",
	"tool_tier": "T0",
	"arguments": {"amount": n},
}})

test_argument_limits if {
	tools.outcome == "allow" with input as spend(50)
	tools.outcome == "deny" with input as spend(50.01)
	tools.outcome == "deny" with input as spend("5")
	tools.outcome == "deny" with input as req("T0", {"max_arguments": {"amount": 50}})
}

test_step_up_asks_first if {
	d := tools.decision with input as req("T1", {"require_step_up": ["s.t"]})
	d == {"outcome": "confirm", "reasons": ["step_up_required"], "policy_version": tools.version}
}

test_an_organization_can_forbid_a_tool if {
	d := tools.decision with input as req("T0", {"organization": {"denied_tools": ["s.t"], "confirm_tools": []}})
	d.outcome == "deny"
	d.reasons == ["organization_policy"]
}

test_an_organization_can_ask_for_a_confirmation if {
	own := {"organization": {"denied_tools": [], "confirm_tools": ["s.t"]}}
	tools.outcome == "confirm" with input as req("T0", own)
	tools.outcome == "allow" with input as req("T0", object.union(own, {"confirmed": true}))
}
