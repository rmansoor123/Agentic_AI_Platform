"""Prometheus metrics, counted from the platform's own records (OBS-F04, ADR-0023).

Counting at scrape time means a number on a dashboard can always be traced to rows, and no service has to keep counters.
"""

from collections.abc import Iterable
from typing import Any

WINDOWS = "(VALUES ('15m', interval '15 minutes'), ('24h', interval '24 hours')) w(win, len)"
AGENT = "JOIN agent_versions v USING (org_id, version_id) JOIN agents a ON (a.org_id, a.agent_id) = (v.org_id, v.agent_id)"
HELP = {
    "agent_runs": "Conversations started",
    "agent_runs_failed": "Conversations that ended in an error",
    "agent_runs_escalated": "Conversations passed to a person",
    "agent_latency_p50_seconds": "Median time to the first answer",
    "agent_latency_p95_seconds": "95th percentile time to the first answer",
    "agent_slo_latency_seconds": "Promised 95th percentile time to the first answer",
    "agent_cost_usd": "Model cost",
    "agent_cost_month_usd": "Model cost this calendar month",
    "agent_budget_month_usd": "Monthly budget",
    "agent_budget_warn_ratio": "Share of the budget at which to warn",
    "team_cost_month_usd": "Model cost this calendar month by team",
    "model_calls": "Model calls",
    "model_latency_p95_seconds": "95th percentile time of a model call",
    "guardrail_actions": "Guardrail checks by result",
    "guardrail_attacks": "Checks that found an attempt to manipulate the agent, or blocked the text",
    "tool_calls": "Tool calls by result",
    "agent_feedback": "Thumbs up and down",
    "agent_scorecard": "Latest release scorecard of the version in service or last tested",
    "online_score": "Average grade of real conversations, 0 to 100",
    "online_samples": "Real conversations graded",
    "reviews_pending": "Decisions waiting for a reviewer",
    "kill_switches_active": "Things switched off right now",
    "incidents_open": "Incidents that have not ended",
}
QUERIES: list[tuple[tuple[str, ...], tuple[str, ...], str]] = [  # metric names, label names, query
    (
        (
            "agent_runs",
            "agent_runs_failed",
            "agent_runs_escalated",
            "agent_latency_p50_seconds",
            "agent_latency_p95_seconds",
        ),
        ("agent", "version", "window"),
        "SELECT a.name AS agent, v.semver AS version, w.win AS window, count(*) AS agent_runs,"
        " count(*) FILTER (WHERE r.status='failed' OR r.error <> 'tool_switched_off') AS agent_runs_failed,"
        " count(*) FILTER (WHERE r.outcome='escalated') AS agent_runs_escalated,"
        " percentile_cont(0.5) WITHIN GROUP (ORDER BY extract(epoch FROM r.answered_at - r.created_at)) AS agent_latency_p50_seconds,"
        " percentile_cont(0.95) WITHIN GROUP (ORDER BY extract(epoch FROM r.answered_at - r.created_at)) AS agent_latency_p95_seconds"
        f" FROM runs r {AGENT} JOIN {WINDOWS} ON r.created_at > now() - w.len WHERE NOT r.dry_run GROUP BY 1,2,3",
    ),
    (
        ("agent_cost_usd", "model_calls", "model_latency_p95_seconds"),
        ("agent", "model", "kind", "window"),
        "SELECT coalesce(a.name, 'platform') AS agent, c.model, CASE WHEN c.dry_run THEN 'eval' ELSE 'live' END AS kind, w.win AS window,"
        " sum(c.cost_usd) AS agent_cost_usd, count(*) AS model_calls,"
        " percentile_cont(0.95) WITHIN GROUP (ORDER BY c.latency_ms) / 1000 AS model_latency_p95_seconds"
        f" FROM cost_records c LEFT JOIN agents a USING (org_id, agent_id) JOIN {WINDOWS} ON c.created_at > now() - w.len GROUP BY 1,2,3,4",
    ),
    (
        ("agent_cost_month_usd",),
        ("agent", "kind"),
        "SELECT a.name AS agent, k.kind, coalesce(sum(c.cost_usd), 0) AS agent_cost_month_usd FROM agents a"
        " CROSS JOIN (VALUES ('live', false), ('eval', true)) k(kind, dry) LEFT JOIN cost_records c"
        " ON (c.org_id, c.agent_id, c.dry_run) = (a.org_id, a.agent_id, k.dry) AND c.created_at >= date_trunc('month', now()) GROUP BY 1,2",
    ),
    (
        ("agent_budget_month_usd", "agent_budget_warn_ratio", "agent_slo_latency_seconds"),
        ("agent",),
        "SELECT DISTINCT ON (a.name) a.name AS agent, (v.definition#>>'{budgets,monthly_usd}')::float AS agent_budget_month_usd,"
        " coalesce((v.definition#>>'{budgets,warn_at}')::float, 0.8) AS agent_budget_warn_ratio,"
        " (v.definition#>>'{slos,latency_p95_s}')::float AS agent_slo_latency_seconds"
        " FROM agents a JOIN agent_versions v USING (org_id, agent_id) WHERE v.stage='live' ORDER BY a.name, v.live_at DESC",
    ),
    (
        ("team_cost_month_usd",),
        ("team", "kind"),
        "SELECT team, CASE WHEN dry_run THEN 'eval' ELSE 'live' END AS kind, sum(cost_usd) AS team_cost_month_usd"
        " FROM cost_records WHERE created_at >= date_trunc('month', now()) GROUP BY 1,2",
    ),
    (
        ("guardrail_actions",),
        ("checkpoint", "action", "window"),
        "SELECT g.checkpoint, g.action, w.win AS window, count(*) AS guardrail_actions FROM guardrail_events g"
        f" JOIN {WINDOWS} ON g.created_at > now() - w.len WHERE NOT g.dry_run GROUP BY 1,2,3",
    ),
    # The classifier called injection.model only takes notes, and ordinary messages trip it too often (ADR-0018).
    (
        ("guardrail_attacks",),
        ("checkpoint", "window"),
        "SELECT g.checkpoint, w.win AS window, count(*) AS guardrail_attacks FROM guardrail_events g"
        f" JOIN {WINDOWS} ON g.created_at > now() - w.len WHERE NOT g.dry_run AND (g.action='block' OR EXISTS"
        " (SELECT 1 FROM jsonb_array_elements(g.findings) f WHERE f->>'detector' LIKE 'injection%' AND f->>'detector' <> 'injection.model')) GROUP BY 1,2",
    ),
    (
        ("tool_calls",),
        ("agent", "tool", "status", "window"),
        "SELECT a.name AS agent, t.tool, t.result_status AS status, w.win AS window, count(*) AS tool_calls"
        f" FROM tool_call_records t {AGENT} JOIN {WINDOWS} ON t.created_at > now() - w.len"
        " WHERE NOT EXISTS (SELECT 1 FROM runs r WHERE (r.org_id, r.trace_id) = (t.org_id, t.trace_id) AND r.dry_run) GROUP BY 1,2,3,4",
    ),
    (
        ("agent_feedback",),
        ("agent", "value", "window"),
        "SELECT a.name AS agent, f.thumb AS value, w.win AS window, count(*) AS agent_feedback FROM feedback_events f"
        f" JOIN runs r USING (org_id, trace_id) {AGENT.replace('USING (org_id, version_id)', 'ON (v.org_id, v.version_id) = (r.org_id, r.version_id)')}"
        f" JOIN {WINDOWS} ON f.created_at > now() - w.len WHERE f.thumb IS NOT NULL AND NOT r.dry_run GROUP BY 1,2,3",
    ),
    (
        ("agent_scorecard",),
        ("agent", "version", "metric"),
        "SELECT s.name AS agent, s.semver AS version, m.key AS metric, m.value::text::float AS agent_scorecard FROM ("
        " SELECT DISTINCT ON (a.name) a.name, v.semver, c.report FROM scorecards c"
        f" {AGENT} ORDER BY a.name, c.created_at DESC) s, jsonb_each(s.report->'metrics') m WHERE jsonb_typeof(m.value)='number'",
    ),
    (
        ("online_score", "online_samples"),
        ("agent", "period"),
        "WITH last AS (SELECT agent, max(day) AS day FROM online_scores GROUP BY agent)"
        " SELECT s.agent, CASE WHEN s.day = l.day THEN 'latest' ELSE 'week_before' END AS period,"
        " avg(s.points) AS online_score, count(*) AS online_samples FROM online_scores s JOIN last l USING (agent)"
        " WHERE s.day > l.day - 8 GROUP BY 1,2",
    ),
    (
        ("reviews_pending",),
        ("queue",),
        "SELECT queue, count(*) AS reviews_pending FROM approval_requests WHERE type='approve' AND status='pending'"
        " AND deadline > now() AND queue NOT LIKE 'sandbox:%' GROUP BY 1",
    ),
    (
        ("kill_switches_active",),
        ("level", "target"),
        "SELECT level, target, 1 AS kill_switches_active FROM kill_switches WHERE reversed_at IS NULL",
    ),
    (
        ("incidents_open",),
        ("alert", "severity"),
        "SELECT alert, severity, count(*) AS incidents_open FROM incidents WHERE ended_at IS NULL GROUP BY 1,2",
    ),
]


def quote(value: Any) -> str:
    return str(value).replace("\\", r"\\").replace('"', r"\"").replace("\n", r"\n")


def render(samples: Iterable[tuple[str, dict[str, Any], float]]) -> str:
    """The Prometheus text format. Every sample of one metric has to stand together."""
    lines: dict[str, list[str]] = {}
    for name, labels, value in samples:
        shown = ",".join(f'{k}="{quote(v)}"' for k, v in labels.items())
        lines.setdefault(name, []).append(f"platform_{name}{{{shown}}} {value}")
    out = []
    for name, rows in lines.items():
        out += [f"# HELP platform_{name} {HELP[name]}", f"# TYPE platform_{name} gauge", *rows]
    return "\n".join(out) + "\n"


async def collect(conn: Any, org: str) -> list[tuple[str, dict[str, Any], float]]:
    out: list[tuple[str, dict[str, Any], float]] = []
    for names, labels, query in QUERIES:
        for row in await conn.fetch(query):
            of = {"org": org} | {k: row[k] for k in labels}
            out += [(n, of, float(row[n])) for n in names if row[n] is not None]
    return out
