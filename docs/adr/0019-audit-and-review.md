# ADR-0019: The database writes the audit trail; reviewers decide, core systems act

Status: accepted, 2026-12-25

## Decision

- Triggers append every policy decision, tool call, approval, guardrail event, kill switch and identity change to
  `audit_log`, in the same transaction. Each entry holds the hash of the one before it, per organization. Services can
  read the log but not write it, and can no longer change the records it covers.
- `GET /v1/verify` recomputes the chain and compares each record with its latest entry. It finds a changed, removed or
  inserted entry, and a changed or deleted record.
- A reviewer's decision is published on `approvals.decided`. The core system carries it out and announces the result,
  and the waiting run then reads the live record. The agent has no way to release a deposit.
- A trial policy runs beside the live one under its own package name and may not use the network or other data.

## Known limit

Someone with full database access could cut entries off the end of the log. Detecting that needs the newest hash stored
outside this database; `verify` returns it as `head`, and storing it elsewhere is planned with M9 hardening.
