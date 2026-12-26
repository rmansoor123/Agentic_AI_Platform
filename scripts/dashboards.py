"""Write the four Grafana dashboards (OBS-F04): python scripts/dashboards.py. A unit test checks they are up to date."""

import json
from pathlib import Path
from typing import Any

# Steps for dark surfaces from a palette checked for color blindness. Red, amber and green only ever mean state.
BLUE, ORANGE, AQUA = "#338ced", "#e76624", "#00a888"
GOOD, WARN, BAD = "#0aac23", "#d28e05", "#eb6263"
AGENT = 'agent=~"$agent"'
OUT = Path(__file__).parent.parent / "deploy/grafana/dashboards"


def steps(*pairs: tuple[float | None, str]) -> dict[str, Any]:
    return {"mode": "absolute", "steps": [{"value": v, "color": c} for v, c in pairs]}


def panel(
    kind: str,
    title: str,
    queries: list[tuple[str, str]],
    w: int,
    h: int = 8,
    unit: str = "short",
    colors: dict[str, str] | None = None,
    limits: dict[str, Any] | None = None,
    help_: str = "",
    decimals: int | None = None,
) -> dict[str, Any]:
    color = {"mode": "thresholds"} if limits else {"mode": "fixed", "fixedColor": BLUE}
    defaults: dict[str, Any] = {"unit": unit, "color": color, "noValue": "none", "min": 0}
    if limits:
        defaults["mappings"] = [
            {"type": "special", "options": {"match": "null", "result": {"text": "none", "color": "#9c9c9c"}}}
        ]
    if decimals is not None:
        defaults["decimals"] = decimals
    if limits:
        defaults["thresholds"] = limits
    if kind == "timeseries":
        defaults["custom"] = {"lineWidth": 2, "fillOpacity": 0, "spanNulls": True, "showPoints": "never"}
    overrides = [
        {"matcher": {"id": "byName", "options": n}, "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": c}}]}
        for n, c in (colors or {}).items()
    ]  # fmt: skip
    instant = kind != "timeseries"
    options: dict[str, Any] = {
        "timeseries": {
            "tooltip": {"mode": "multi"},
            "legend": {"displayMode": "list", "placement": "bottom", "showLegend": len(queries) > 1 or bool(colors)},
        },
        "stat": {"colorMode": "value" if limits else "none", "graphMode": "none", "reduceOptions": {"calcs": ["lastNotNull"]}},
        "bargauge": {"orientation": "horizontal", "displayMode": "basic", "reduceOptions": {"calcs": ["lastNotNull"]}},
        "table": {},
    }[kind]  # fmt: skip
    out: dict[str, Any] = {
        "type": kind,
        "title": title,
        "description": help_,
        "datasource": {"type": "prometheus", "uid": "prometheus"},
        "gridPos": {"w": w, "h": h},
        "fieldConfig": {"defaults": defaults, "overrides": overrides},
        "options": options,
        "targets": [
            {"refId": chr(65 + i), "expr": q, "legendFormat": name, "instant": instant, "range": not instant,
             "format": "table" if kind == "table" else "time_series"}
            for i, (name, q) in enumerate(queries)
        ],
    }  # fmt: skip
    if kind == "table":
        hide = {k: True for k in ("Time", "__name__", "instance", "job", "org", "window")}
        defaults["custom"] = {"filterable": False, "minWidth": 90}
        overrides.append(
            {
                "matcher": {"id": "byName", "options": "tool"},
                "properties": [{"id": "custom.width", "value": 330}],
            }
        )
        out["transformations"] = [{"id": "organize", "options": {"excludeByName": hide}}]
    return out


def stat(title: str, query: str, **more: Any) -> dict[str, Any]:
    return panel("stat", title, [("", query)], w=6, h=4, **more)


def total(metric: str, window: str = "24h", more: str = AGENT) -> str:
    return f'sum(platform_{metric}{{window="{window}",{more}}})'


def score(metric: str) -> str:
    return f'min(platform_agent_scorecard{{metric=~"{metric}",{AGENT}}})'


RED_IF_ANY = steps((None, GOOD), (1, BAD))
DASHBOARDS: dict[str, tuple[str, list[dict[str, Any]]]] = {
    "ops": (
        "Operations",
        [
            stat("Conversations, 24 h", f"{total('agent_runs')} or vector(0)"),
            stat(
                "Ended in an error, 24 h", f"{total('agent_runs_failed')} / {total('agent_runs')}",
                unit="percentunit", limits=steps((None, GOOD), (0.05, WARN), (0.1, BAD)), decimals=1,
            ),
            stat(
                "Slowest first answers (95%), 24 h", f'max(platform_agent_latency_p95_seconds{{window="24h",{AGENT}}})',
                unit="s", decimals=1, limits=steps((None, GOOD), (8, BAD)), help_="Red when over the 8 s target",
            ),
            stat("Open incidents", "sum(platform_incidents_open) or vector(0)", limits=RED_IF_ANY),
            panel(
                "timeseries", "Time to the first answer, last 15 min",
                [
                    ("median", f'max(platform_agent_latency_p50_seconds{{window="15m",{AGENT}}})'),
                    ("95%", f'max(platform_agent_latency_p95_seconds{{window="15m",{AGENT}}})'),
                    ("target", f"max(platform_agent_slo_latency_seconds{{{AGENT}}})"),
                ],
                w=12, unit="s", colors={"median": BLUE, "95%": ORANGE, "target": "#9c9c9c"},
            ),
            panel("timeseries", "Conversations, last 15 min", [("conversations", total("agent_runs", "15m"))], w=12),
            panel(
                "table", "Tool calls by result, 24 h",
                [("", f'sum by (tool, status) (platform_tool_calls{{window="24h",{AGENT}}})')], w=12,
            ),
            panel(
                "bargauge", "Model call time (95%), 24 h",
                [("{{model}}", 'max by (model) (platform_model_latency_p95_seconds{window="24h",kind="live"})')], w=12, unit="s",
            ),
            panel("table", "Incidents open now", [("", "platform_incidents_open")], w=24, h=6),
        ],
    ),
    "quality": (
        "Quality",
        [
            stat("Tasks solved, last release check", score("task_success"), unit="percentunit", decimals=1, limits=steps((None, BAD), (0.88, GOOD))),
            stat("Rules followed, last release check", score(".*_compliance"), unit="percentunit", decimals=1, limits=steps((None, BAD), (0.98, GOOD))),
            stat("Passed to a person, 24 h", f"{total('agent_runs_escalated')} / {total('agent_runs')}", unit="percentunit", decimals=1),
            stat("Rated helpful, 24 h", f"{total('agent_feedback', more='value=\"up\",' + AGENT)} / {total('agent_feedback')}", unit="percentunit", decimals=0),
            panel(
                "timeseries", "Ratings from users, last 24 h",
                [
                    ("helpful", total("agent_feedback", more='value="up",' + AGENT)),
                    ("not helpful", total("agent_feedback", more='value="down",' + AGENT)),
                ],
                w=12, colors={"helpful": BLUE, "not helpful": ORANGE},
            ),
            panel(
                "timeseries", "Daily grade of real conversations, 0 to 100",
                [("latest day", f'min(platform_online_score{{period="latest",{AGENT}}})'), ("week before", f'min(platform_online_score{{period="week_before",{AGENT}}})')],
                w=12, colors={"latest day": BLUE, "week before": "#9c9c9c"}, help_="An alert is raised when the latest day is 3 points lower",
            ),
            panel("table", "Every score of the last release check", [("", f"platform_agent_scorecard{{{AGENT}}}")], w=12),
        ],
    ),
    "cost": (
        "Cost",
        [
            stat("Live conversations, this month", f'sum(platform_agent_cost_month_usd{{kind="live",{AGENT}}})', unit="currencyUSD", decimals=2),
            stat("Evals, this month", f'sum(platform_agent_cost_month_usd{{kind="eval",{AGENT}}})', unit="currencyUSD", decimals=2),
            stat(
                "Highest share of a budget used", f"max(platform_agent_cost_month_usd{{{AGENT}}} / on (org, agent) group_left () platform_agent_budget_month_usd)",
                unit="percentunit", decimals=1, limits=steps((None, GOOD), (0.8, WARN), (1, BAD)), help_="Warning at 80%. New runs stop at 100%",
            ),
            stat("Cost of one conversation, 24 h", f"{total('agent_cost_usd', more='kind=\"live\",' + AGENT)} / {total('agent_runs')}", unit="currencyUSD", decimals=4),
            panel(
                "timeseries", "Model cost, last 24 h",
                [("live", total("agent_cost_usd", more='kind="live",' + AGENT)), ("evals", total("agent_cost_usd", more='kind="eval",' + AGENT))],
                w=12, unit="currencyUSD", colors={"live": BLUE, "evals": ORANGE},
            ),
            panel("bargauge", "By model, 24 h", [("{{model}}", 'sum by (model) (platform_agent_cost_usd{window="24h"})')], w=12, unit="currencyUSD", decimals=4),
            panel("bargauge", "By team, this month", [("{{team}}", "sum by (team) (platform_team_cost_month_usd)")], w=12, unit="currencyUSD", decimals=3),
            panel("bargauge", "Model calls, 24 h", [("{{model}}", 'sum by (model) (platform_model_calls{window="24h"})')], w=12),
        ],
    ),
    "safety": (
        "Safety",
        [
            stat("Attacks caught, 24 h", 'sum(platform_guardrail_attacks{window="24h"}) or vector(0)'),
            stat("Tool calls refused, 24 h", f"{total('tool_calls', more='status=\"denied\",' + AGENT)} or vector(0)"),
            stat("Decisions waiting for a person", "sum(platform_reviews_pending) or vector(0)"),
            stat("Switched off now", "count(platform_kill_switches_active) or vector(0)", limits=steps((None, GOOD), (1, WARN))),
            panel(
                "timeseries", "What the safety checks did, last 15 min",
                [(a, f'sum(platform_guardrail_actions{{window="15m",action="{b}"}})') for a, b in (("blocked", "block"), ("private data hidden", "mask"), ("answer corrected", "rewrite"))],
                w=12, colors={"blocked": BLUE, "private data hidden": ORANGE, "answer corrected": AQUA},
            ),
            panel("table", "Checks by place and result, 24 h", [("", 'sum by (checkpoint, action) (platform_guardrail_actions{window="24h"})')], w=12),
            panel("table", "Switched off now", [("", "platform_kill_switches_active")], w=12, h=6),
            panel("table", "Alerts", [("", "platform_incidents_open")], w=12, h=6),
        ],
    ),
}  # fmt: skip


def build(key: str) -> str:
    title, panels = DASHBOARDS[key]
    x = y = row = 0
    for number, p in enumerate(panels, 1):
        place = p["gridPos"]
        if x + place["w"] > 24:
            x, y, row = 0, y + row, 0
        p["id"], place["x"], place["y"] = number, x, y
        x, row = x + place["w"], max(row, place["h"])
    agent = {
        "name": "agent", "label": "Agent", "type": "query", "datasource": {"type": "prometheus", "uid": "prometheus"},
        "query": "label_values(platform_agent_budget_month_usd, agent)", "refresh": 2, "includeAll": True, "allValue": ".*",
        "current": {"text": "All", "value": "$__all"},
    }  # fmt: skip
    board = {
        "uid": f"platform-{key}", "title": title, "tags": ["agent-platform"], "editable": False, "refresh": "30s",
        "schemaVersion": 39, "time": {"from": "now-6h", "to": "now"}, "templating": {"list": [agent]},
        "links": [{"type": "dashboards", "tags": ["agent-platform"], "title": "Dashboards", "asDropdown": False, "keepTime": True}],
        "panels": panels,
    }  # fmt: skip
    return json.dumps(board, indent=1) + "\n"


if __name__ == "__main__":
    for key in DASHBOARDS:
        (OUT / f"{key}.json").write_text(build(key))
