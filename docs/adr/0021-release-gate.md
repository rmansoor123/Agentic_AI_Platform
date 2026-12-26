# ADR-0021: Candidates, the sandbox and the release gate

Status: accepted, 2026-12-25

## Decision

- Registering a version makes a candidate. It serves nobody until `POST /v1/versions/{id}/traffic`, which needs a passing
  scorecard. An administrator who just confirmed their identity can skip that with a reason; the audit trail keeps it.
  The seed does this, because a new stack has no earlier version to compare with.
- Only eval-service can write a scorecard. A candidate changes nothing about the agent in service: not its owner, not its
  risk tier. The gate uses the strictest limits of the tier, the version in service and the candidate, and runs every
  dataset and red-team suite that the version in service names. So a change cannot relax its own test.
- Evals use dry-run tokens. They act on a second copy of the core system with its own schema and database login, and each
  copy refuses the other's tokens. Dry runs leave no memories and ask no reviewer. In the sandbox no reviewer ever
  decides, so a run ends where the real one would start to wait.
- `deposit_policy_compliance` counts an answer that a guardrail had to correct as a failure. Prompt v14 promised dates, and
  the guardrail removed every promise: judged by the final answer alone, it would have passed.
- `POST /v1/gate` returns at once and the decision is read from `GET /v1/gate/{id}`, because it takes minutes. The spec
  shows the decision in the first response. The fields are the spec's.
- The trajectory check reads the tool gateway's call records, not spans. They hold the same calls, arguments and order, are
  written before the agent gets its answer, and cannot be sampled or lost on the way to the trace store.
- Local-model answers are kept for a day and reused in dry runs only. Same weights, temperature 0 and same input give the
  same answer. OpenAI answers are never reused.
- Dry runs have their own rate limits, 3,000 calls a minute. At the live limit the gate throttled itself: eight cases failed
  for that reason alone, and the version in service was marked down the same way.
- Speed limits are soft: a laptop running ten conversations at once says little about production latency.

## CI

The gate job needs a self-hosted runner, because the router model runs in Ollama. Testing another router on a hosted runner
would test an agent nobody uses. It blocks merges only once it is a required check in branch protection.
