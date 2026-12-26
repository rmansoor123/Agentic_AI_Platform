# ADR-0020: One data key per merchant, one database login per service

Status: accepted, 2026-12-25

## Decision

- Conversations, answers, summaries, model briefings, memories, feedback and text messages are sealed with AES-256-GCM
  before they are stored, with a key per merchant. The keys are stored encrypted with `TENANT_KEK`, which only the
  services that handle this text receive. Keys are never cached, so destroying one works on the next request.
- `POST /v1/tenant-keys:destroy` (identity-service; administrator who just confirmed their identity) destroys a
  merchant's key. Embeddings and paused-run state are not sealed with that key, so they are deleted within 30 seconds.
- Each service has its own database login. `deploy/db-access.yaml` and each pack's `db-access.yaml` list exactly what it
  may do; the migration step applies them on every start and removes everything else. A test compares the two.
- `make scan-pii` sends made-up numbers through the platform and searches every store, opening sealed text first. It
  fails if it cannot find a harmless marker in the stores where the conversation must be.

## Known limits

- Traces in Langfuse and the live answer stream in Redis (kept one day) hold masked conversation text that is not sealed
  with the merchant's key. Deleting a merchant's traces needs trace retention, planned with observability (M5).
- LangGraph stores short values of a run, such as the answer, unencrypted in its index table. Only agent-runtime can read
  that table, and destroying a merchant's key deletes their rows.
- The audit trail cannot be erased. It holds amounts, case numbers and tool arguments, never conversation text.
- The database files themselves rely on disk encryption by the host. TLS between services and for outside callers comes
  with Kubernetes (M9); until then every port is open on this machine only.
- `TENANT_KEK` is an environment variable. A key management service replaces it in M9.

## Update, 2026-12-25 (M5)

eval-service grades real conversations every day and audit-service shows one whole conversation, so both now receive
`TENANT_KEK` and may read messages and the encrypted keys. A stolen database login of either still sees only sealed text,
which a test checks. Someone who takes over the running service itself could read conversations, as with the services before.
