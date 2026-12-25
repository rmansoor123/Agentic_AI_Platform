"""Which fields of a tool result an agent may see (TOOL-F06)."""

from typing import Any


def visible(result: Any, classes: dict[str, str], cleared: set[str]) -> Any:
    """Drops every field, at any depth, whose data class the agent is not cleared for. No class means restricted."""
    if isinstance(result, list):
        return [visible(v, classes, cleared) for v in result]
    if not isinstance(result, dict):
        return result
    return {
        k: visible(v, classes, cleared) for k, v in result.items() if classes.get(k, "restricted") in cleared
    }
