package platform.tools

import rego.v1

# Strictest outcome wins: deny, approve, confirm, allow. Anything not matched is denied.
default outcome := "deny"

version := "platform@0.3.0"

decision := {"outcome": outcome, "reasons": sort(reasons), "policy_version": version}

outcome := "approve" if {
	count(deny_reasons) == 0
	count(approve_reasons) > 0
}

outcome := "confirm" if {
	count(deny_reasons) == 0
	count(approve_reasons) == 0
	count(confirm_reasons) > 0
}

outcome := "allow" if {
	count(deny_reasons) == 0
	count(approve_reasons) == 0
	count(confirm_reasons) == 0
}

reasons := deny_reasons if count(deny_reasons) > 0

else := approve_reasons if count(approve_reasons) > 0

else := confirm_reasons if count(confirm_reasons) > 0

else := {"granted"}

# Each check negates a helper rule, not an expression: a missing field makes the helper undefined,
# so the negation is true and the call is denied. Negating the expression directly would fail open.
deny_reasons contains "not_granted" if not granted

granted if input.action.tool in input.context.grants

# An organization can be stricter than the platform and its packs, never looser (XC-TEN-03).
deny_reasons contains "organization_policy" if input.action.tool in input.context.organization.denied_tools

confirm_reasons contains "organization_requires_confirmation" if {
	input.action.tool in input.context.organization.confirm_tools
	not confirmed
}

deny_reasons contains "unknown_tier" if not known_tier

known_tier if input.action.tool_tier in {"T0", "T1", "T2", "T3", "T4"}

deny_reasons contains "malformed_request" if not confirm_list_present

confirm_list_present if is_array(input.context.require_confirm)

# T4 belongs to people. The one exception: the definition names a reviewer queue for this exact tool.
deny_reasons contains "tier_T4_humans_only" if {
	input.action.tool_tier == "T4"
	not has_reviewers
}

has_reviewers if input.action.tool in input.context.require_approval

approve_reasons contains "reviewer_approval_required" if {
	has_reviewers
	not approved
}

approved if input.context.approved == true

# Limits on argument values, such as the largest refund, also carried by the grant.
deny_reasons contains "argument_over_limit" if {
	some name, most in input.context.max_arguments
	not within(name, most)
}

within(name, most) if {
	is_number(input.action.arguments[name])
	input.action.arguments[name] <= most
}

confirm_reasons contains "step_up_required" if {
	input.action.tool in input.context.require_step_up
	not confirmed
}

# Generic daily limit, so no industry rule lives in core: the grant carries the number.
deny_reasons contains "daily_limit" if {
	input.context.max_per_day
	not under_limit
}

under_limit if input.context.calls_today < input.context.max_per_day

confirm_reasons contains "tier_T3_requires_confirmation" if {
	input.action.tool_tier == "T3"
	not confirmed
}

confirm_reasons contains "agent_definition_requires_confirmation" if {
	input.action.tool in input.context.require_confirm
	not confirmed
}

confirmed if input.context.confirmed == true
