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
