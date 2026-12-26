# ADR-0031: Provisioning keeps two things equal to the definition, and checks the rest

Status: accepted, 2026-12-26

## Context

DEV-F03 lists nine layers to set up. Here most of them read the registered definition on every call: budget, guardrail
profile, memory and knowledge policy, channels, dashboards and targets. Copies of those would be something new that can
drift, and there is no gateway key per agent because agents use their own short-lived tokens (ADR-0014).

## Decision

- `definitions:apply` checks the definition, registers the version, and makes its identity and tool grants. Then it stops
  if reviewers or evals are still needed. Applying the same file again continues; steps already done change nothing.
- Skipping evals needs a second factor and a reason. Nothing skips a review.
- Every minute, and on `POST /v1/reconcile`, the stored grants and identities of all versions in service are compared
  with their definitions. A missing grant is restored, changed limits are corrected, an extra grant is revoked. Each
  repair is written to the audit log and to `provisioning_runs`.
- A grant or identity that was revoked stays revoked. To take a tool away for a while, use the kill switch: deleting its
  grant lasts at most a minute.

## Limits

- The check signs in as the organization's administrator through the development sign-in, like the grading job. It needs
  its own service identity when real sign-in arrives (M9).
- It covers what this platform stores, not the agent's code, which comes with the image.
