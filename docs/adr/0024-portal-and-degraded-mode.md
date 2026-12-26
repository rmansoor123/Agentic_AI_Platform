# ADR-0024: Portal pages, evidence and degraded mode

Status: accepted, 2026-12-25

## Decision

- Portal pages are plain files served by channel-gateway. It forwards a short list of paths with the person's own token,
  and the service behind each path decides what that person may do. The full portal is a later milestone.
- The audit view joins the tamper-evident log with the conversation, model calls and context sources. audit-service can
  therefore read customer text. Every time someone opens an interaction, that is itself recorded.
- The evidence pack holds the exact text of each audit entry with its hash, so it can be checked without the platform.
  A forgotten customer's text shows as deleted.
- When an operator switches a tool off, a run that wanted it ends with a person, whatever the model says.
- Help for when the assistant is down is read from the pack at start and kept by the page, so it needs no service.
- The page also shows that help after 40 seconds of silence. If the run recovers, its answer still appears.

## Consequence

Owners see switches and alerts in the portal and in Grafana. Nothing is sent by email or pager yet.
