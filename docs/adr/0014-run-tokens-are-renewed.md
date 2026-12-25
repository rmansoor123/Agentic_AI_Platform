# ADR-0014: A service can renew the token of an unfinished run

Status: accepted, 2026-12-25

## Context

A run acts with a 15-minute token held only in memory. After a crash, or a wait of hours, there is no token left.
Storing tokens would leave usable credentials in the database.

## Decision

identity-service issues a fresh delegated token for a run ID, to a caller holding `SERVICE_KEY`. It works while the run
is unfinished, or for a day after it for memory-service to learn from it; always for the run's own user, merchant and agent version, and with the user's roles as they are now,
so someone who has lost access is not acted for. M3 replaces the shared key with a credential per service (TRUST-F01).
