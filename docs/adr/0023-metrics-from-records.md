# ADR-0023: Metrics are counted from the platform's own records

Status: accepted, 2026-12-25

## Decision

- finops-service answers Prometheus by counting rows: runs, cost records, guardrail events, tool calls. Services keep no
  counters of their own. A number on a dashboard can always be traced to rows, and a restart loses nothing.
- Evals are counted apart. They have the same monthly cap as live use, but cannot use up its budget or raise its alarms.
- The monthly budget belongs to the agent, not the version, so a release does not start with a fresh one.
- Alertmanager reports to finops-service, which keeps an incident list per organization. An alert that is still true after
  a restart stays the same incident. Every minute, an incident that Alertmanager no longer knows is ended with the time it
  was last reported, but not in Alertmanager's own first five minutes, and never while it does not answer.
- The injection alarm counts caught attacks, not blocked messages: most attacks are cut out and the rest is answered.
- Metrics carry agent, team, model and tool names. They never carry a customer, message or trace.

## Consequence

Counting costs a few database queries every 15 seconds. That is fine at this size. With millions of runs a day the
queries would move to a summary table.
