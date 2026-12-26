"""Is an agent worth what it costs, and does it keep its promises? (REG-F04, REG-F06, OPS-F03)"""

import json
from datetime import date
from pathlib import Path
from typing import Any

import yaml

ENOUGH = 20  # conversations in the month, before a recommendation means anything
SCALE_AT = 3.0  # value per dollar
WORTH: dict[str, Any] = {
    name: worth
    for path in sorted(Path("packs").glob("*/portfolio.yaml"))
    for name, worth in yaml.safe_load(path.read_text()).items()
}

MONTH = "r.created_at >= $1::date AND r.created_at < $1::date + interval '1 month'"
FACTS = f"""
WITH mine AS (
  SELECT r.*, v.agent_id FROM runs r JOIN agent_versions v USING (org_id, version_id)
  WHERE NOT r.dry_run AND r.outcome IS NOT NULL AND {MONTH}
), later AS (  -- one sorted pass, not a join of runs with runs: under row-level security the planner expects a single row
  SELECT r.run_id, r.session_id, min(r.session_id) OVER week AS lowest, max(r.session_id) OVER week AS highest
  FROM runs r JOIN agent_versions v USING (org_id, version_id)
  WHERE NOT r.dry_run AND r.created_at >= $1::date AND r.created_at < $1::date + interval '1 month 7 days'
  WINDOW week AS (PARTITION BY v.agent_id, r.user_id, r.subtenant_id ORDER BY r.created_at
    RANGE BETWEEN CURRENT ROW AND interval '7 days' FOLLOWING)
), again AS (  -- the same person coming back about anything within a week
  SELECT run_id FROM later WHERE lowest <> session_id OR highest <> session_id
), counted AS (
  SELECT m.agent_id, count(*) AS conversations, count(*) FILTER (WHERE m.outcome='resolved') AS resolved,
    count(*) FILTER (WHERE m.outcome='escalated') AS escalated,
    count(*) FILTER (WHERE m.status='failed' OR m.error <> 'tool_switched_off') AS failed,
    count(a.run_id) FILTER (WHERE m.outcome='resolved') AS came_back,
    percentile_cont(0.95) WITHIN GROUP (ORDER BY extract(epoch FROM m.answered_at - m.created_at)) AS p95_s
  FROM mine m LEFT JOIN again a USING (run_id) GROUP BY 1
), thumbs AS (
  SELECT m.agent_id, count(*) AS rated, count(*) FILTER (WHERE f.thumb='up') AS helpful
  FROM feedback_events f JOIN mine m USING (org_id, trace_id) WHERE f.thumb IS NOT NULL GROUP BY 1
), spent AS (
  SELECT agent_id, sum(cost_usd) FILTER (WHERE NOT dry_run) AS live_usd, sum(cost_usd) FILTER (WHERE dry_run) AS evals_usd
  FROM cost_records r WHERE {MONTH} GROUP BY 1
), grades AS (
  SELECT agent, avg(points) AS grade FROM online_scores WHERE day >= $1::date AND day < $1::date + interval '1 month' GROUP BY 1
)
SELECT a.name AS agent, a.owner_team AS team, a.accountable_user AS owner, a.risk_tier, v.semver AS version, v.definition,
  coalesce(c.conversations,0) AS conversations, coalesce(c.resolved,0) AS resolved, coalesce(c.escalated,0) AS escalated,
  coalesce(c.failed,0) AS failed, coalesce(c.came_back,0) AS came_back, c.p95_s, coalesce(t.rated,0) AS rated, coalesce(t.helpful,0) AS helpful,
  coalesce(s.live_usd,0)::float AS live_usd, coalesce(s.evals_usd,0)::float AS evals_usd, g.grade::float AS grade
FROM agents a
JOIN LATERAL (SELECT semver, definition FROM agent_versions v WHERE v.org_id=a.org_id AND v.agent_id=a.agent_id AND v.stage='live'
  ORDER BY v.live_at DESC LIMIT 1) v ON true
LEFT JOIN counted c USING (agent_id) LEFT JOIN thumbs t USING (agent_id) LEFT JOIN spent s USING (agent_id)
LEFT JOIN grades g ON g.agent=a.name
ORDER BY conversations DESC, a.name
"""


def share(part: float, whole: float) -> float | None:
    return round(part / whole, 3) if whole else None


def recommend(row: dict[str, Any]) -> tuple[str, str]:
    """scale, fix, retire or wait, with the reason. Rules, so that two people looking at the same numbers agree."""
    if row["value_usd"] is None:
        return "wait", "nobody has said what a solved case is worth"
    if row["conversations"] < ENOUGH:
        return "wait", f"only {row['conversations']} conversations this month, {ENOUGH} are needed to judge"
    problems = [
        text
        for bad, text in (
            (row["error_rate"] > 0.05, f"{row['error_rate']:.0%} of conversations end in an error"),
            (row["latency_ok"] is False, f"95% of first answers take up to {row['p95_s']} s"),
            ((row["csat"] if row["csat"] is not None else 1) < 0.7, "too few users find it helpful"),
            ((row["containment_rate"] or 0) < 0.4, "most conversations end with a person"),
        )
        if bad
    ]
    ratio = row["value_usd"] / row["cost_usd"] if row["cost_usd"] else float("inf")
    if ratio < 1:
        return "retire", f"it costs more than it returns ({ratio:.1f} USD back per dollar)"
    if problems:
        return "fix", "; ".join(problems)
    if ratio >= SCALE_AT:
        return "scale", "it pays for itself many times over and keeps its targets"
    return "fix", f"it returns only {ratio:.1f} USD per dollar"


async def portfolio(conn: Any, month: date) -> list[dict[str, Any]]:
    # Under row-level security the planner expects one row per table and picks nested loops, which take minutes here.
    # Ruling them out inflates the estimated cost, which would also switch on compilation, slower than the query itself.
    await conn.execute("SET LOCAL enable_nestloop = off; SET LOCAL jit = off")
    out = []
    for r in await conn.fetch(FACTS, month):
        definition, n = json.loads(r["definition"]), r["conversations"]
        slos, budget = definition.get("slos", {}), definition.get("budgets", {})
        worth, cost = WORTH.get(r["agent"]), r["live_usd"] + r["evals_usd"]
        p95 = None if r["p95_s"] is None else round(float(r["p95_s"]), 1)
        target = slos.get("latency_p95_s")
        row = {
            "agent": r["agent"], "version": r["version"], "team": r["team"], "owner": r["owner"], "risk_tier": r["risk_tier"],
            "conversations": n, "containment_rate": share(r["resolved"], n), "escalated": r["escalated"],
            "error_rate": share(r["failed"], n) or 0.0, "repeat_contact_7d": share(r["came_back"], r["resolved"]),
            "csat": share(r["helpful"], r["rated"]), "ratings": r["rated"],
            "grade": None if r["grade"] is None else round(r["grade"], 1),
            "p95_s": p95, "latency_target_s": target, "latency_ok": None if p95 is None or not target else p95 <= target,
            "cost_usd": round(cost, 4), "live_usd": round(r["live_usd"], 4), "evals_usd": round(r["evals_usd"], 4),
            "cost_per_resolved_case": round(r["live_usd"] / r["resolved"], 5) if r["resolved"] else None,
            "budget_usd": budget.get("monthly_usd"), "budget_used": share(r["live_usd"], budget.get("monthly_usd") or 0),
            "value_usd": round(r["resolved"] * worth["usd_per_resolved_case"], 2) if worth else None,
            "value_basis": worth["basis"] if worth else None,
        }  # fmt: skip
        row["recommendation"], row["why"] = recommend(row)
        out.append(row | {"slos": slos, "kpis": definition.get("kpis", []), "budgets": budget})
    return out
