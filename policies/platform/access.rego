package platform.access

import rego.v1

# Reading memories and knowledge, and choosing a model (TRUST-F08). Anything not matched is denied.
default outcome := "deny"

version := "platform@0.2.0"

decision := {"outcome": outcome, "reasons": sort(reasons), "policy_version": version}

outcome := "allow" if count(deny_reasons) == 0

reasons := deny_reasons if count(deny_reasons) > 0

else := {"granted"}

deny_reasons contains "unknown_action" if not known

known if input.action.type in {"memory_read", "knowledge_read", "model_call"}

deny_reasons contains "no_agent" if not agent

agent if startswith(input.subject.agent_version_id, "ver_")

# "items" are what the agent asks for; "permitted" comes from its registered definition.
deny_reasons contains "not_in_definition" if not all_permitted

all_permitted if {
	count(input.action.items) > 0
	every item in input.action.items {
		item in input.context.permitted
	}
}
