"""Puts one interaction back together from what each service recorded (TRUST-F26)."""

import hashlib
import json
from typing import Any

from common.errors import PlatformError
from common.vault import unseal


def describe(kind: str, p: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """One line for a person, and the facts behind it."""
    if kind == "guardrail_events":
        found = sorted({f["detector"] for f in p["findings"]})
        did = {"allow": "passed", "mask": "hid private data", "rewrite": "changed the text", "block": "blocked it", "escalate": "sent it to a person"}  # fmt: skip
        return f"Safety check ({p['checkpoint'].replace('_', ' ')}): {did.get(p['action'], p['action'])}", {
            "found": found
        }
    if kind == "policy_decisions":
        what = p["action"].get("tool") or p["action"].get("type")
        return f"Policy: {p['outcome']} {what}", {
            "reasons": p["reasons"],
            "policy_version": p["policy_version"],
        }
    if kind == "tool_call_records":
        return f"Tool {p['tool']}: {p['result_status']}", {
            "inputs": p["redacted_inputs"],
            "latency_ms": p["latency_ms"],
        }
    if kind == "approval_requests":
        who = "Reviewer" if p["type"] == "approve" else "User"
        state = "asked" if p["status"] == "pending" else p["status"]
        return f"{who} decision, {p['tool']}: {state}", {
            "summary": p["summary"],
            "decided_by": p["decided_by"],
        }
    if kind == "audit_events":
        return p["kind"].replace(".", " ").replace("_", " ").capitalize(), p["detail"]
    return kind, {}


async def readable(conn: Any, text: str | None) -> str | None:
    if text is None:
        return None
    try:
        return (await unseal(conn, [text]))[0]
    except PlatformError:  # the customer asked to be forgotten and the key is gone
        return "[deleted]"


async def reconstruct(conn: Any, trace_id: str) -> dict[str, Any]:
    run = await conn.fetchrow(
        "SELECT r.run_id, r.session_id, r.subtenant_id, r.user_id, r.status, r.outcome, r.error, r.dry_run, r.created_at,"
        " r.answered_at, r.version_id, v.semver, v.definition, a.name FROM runs r JOIN agent_versions v USING (org_id, version_id)"
        " JOIN agents a ON (a.org_id, a.agent_id) = (v.org_id, v.agent_id) WHERE r.trace_id=$1 ORDER BY r.created_at LIMIT 1",
        trace_id,
    )
    log = await conn.fetch(
        "SELECT seq, kind, record_id, payload::text AS body, prev_hash, hash, created_at FROM audit_log WHERE trace_id=$1 ORDER BY seq",
        trace_id,
    )
    if run is None and not log:
        raise PlatformError("NOT_FOUND", "nothing is recorded for this trace")
    events: list[dict[str, Any]] = []
    records = []
    for r in log:
        entry = "|".join([r["prev_hash"], str(r["seq"]), r["kind"], r["record_id"], r["body"]])
        intact = hashlib.sha256(entry.encode()).hexdigest() == r["hash"]
        payload = json.loads(r["body"])
        title, facts = describe(r["kind"], payload)
        events.append({"at": r["created_at"], "kind": r["kind"], "title": title, "facts": facts, "seq": r["seq"], "intact": intact})  # fmt: skip
        # The exact text that was hashed, so the pack can be checked without this system.
        records.append({k: r[k] for k in ("seq", "kind", "record_id", "body", "prev_hash", "hash")})
    for m in await conn.fetch("SELECT role, content, created_at FROM messages WHERE trace_id=$1", trace_id):
        who = "Customer wrote" if m["role"] == "user" else "Assistant answered"
        events.append({"at": m["created_at"], "kind": "message", "title": who, "facts": {"text": await readable(conn, m["content"])}})  # fmt: skip
    models = await conn.fetch(
        "SELECT model, tokens_in, tokens_out, cost_usd::float AS cost_usd, latency_ms, created_at FROM cost_records WHERE trace_id=$1",
        trace_id,
    )
    for c in models:
        events.append({"at": c["created_at"], "kind": "model_call", "title": f"Model {c['model']}", "facts": {k: v for k, v in dict(c).items() if k not in ("model", "created_at")}})  # fmt: skip
    for s in await conn.fetch(
        "SELECT snapshot_id, step, sections, created_at FROM context_snapshots WHERE trace_id=$1", trace_id
    ):
        parts = json.loads(s["sections"])
        events.append({"at": s["created_at"], "kind": "context", "title": f"Context put together for {s['step'].replace('_', ' ')}", "facts": {"snapshot_id": s["snapshot_id"], "tokens": sum(x["tokens"] for x in parts), "sources": sorted({y for x in parts for y in x["sources"]})}})  # fmt: skip
    events.sort(key=lambda e: (e["at"], e.get("seq", 0)))
    out: dict[str, Any] = {"trace_id": trace_id, "events": events, "records": records, "records_intact": all(e.get("intact", True) for e in events)}  # fmt: skip
    if run:
        definition = json.loads(run["definition"])
        out["interaction"] = {k: v for k, v in dict(run).items() if k not in ("definition", "semver", "name")}
        out["versions"] = {
            "agent": f"{run['name']} {run['semver']}",
            "prompts": definition.get("instructions", {}).get("prompts", {}),
            "models": sorted({c["model"] for c in models}),
            "policies": sorted({json.loads(r["body"])["policy_version"] for r in log if r["kind"] == "policy_decisions"}),
        }  # fmt: skip
    return out
