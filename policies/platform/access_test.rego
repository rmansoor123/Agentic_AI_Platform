package platform.access_test

import data.platform.access
import rego.v1

req(type, items, permitted) := {
	"subject": {"agent_version_id": "ver_1"},
	"action": {"type": type, "items": items},
	"context": {"permitted": permitted},
}

test_permitted_reads_allowed if {
	every type in ["memory_read", "knowledge_read", "model_call"] {
		access.outcome == "allow" with input as req(type, ["a"], ["a", "b"])
	}
}

test_anything_else_denied if {
	access.outcome == "deny" with input as req("memory_read", ["a", "c"], ["a"])
	access.outcome == "deny" with input as req("memory_read", [], ["a"])
	access.outcome == "deny" with input as req("memory_write", ["a"], ["a"])
	access.outcome == "deny" with input as {}
}

test_each_missing_field_denied if {
	full := req("knowledge_read", ["a"], ["a"])
	every path in ["subject/agent_version_id", "action/type", "action/items", "context/permitted"] {
		access.outcome == "deny" with input as json.remove(full, [path])
	}
}
