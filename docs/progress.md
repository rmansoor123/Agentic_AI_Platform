# Progress

## M0 Foundations: done, 2026-12-25

| Requirement | Evidence |
| --- | --- |
| INFRA-F01, INFRA-N01 | `make up`: 5 containers healthy in 32 s, including the image build |
| INFRA-F03 | `make integration` uses its own project, ports and volumes, then removes them |
| XC-TEN-01 | Data layer refuses a missing org_id; Postgres row-level security refuses it again |
| XC-SEC-05 | gitleaks clean on history; a planted fake token is caught |
| XC-SEC-06 | pip-audit clean; trivy reports 0 critical fixable vulnerabilities |

Demo: `make down && make up`, then `curl localhost:18001/healthz`.

### Known gaps
- CI has not run on GitHub: the repo has no remote. The same checks pass locally (`make ci scan-image`).
- Sign-in is a passwordless stub (`AUTH_DEV_MODE`), replaced by OIDC in M3.
- Spans go to the collector's debug output until Langfuse arrives in M1.
- Containers join the stack when first needed (ADR-0008).

## M1 Thin slice: in progress

### Tool plane: done, 2026-12-25

Tested through the real gateway, OPA, Redis, Postgres and MCP servers (`make integration`).

| Requirement | Evidence |
| --- | --- |
| TOOL-F01, F02 | MCP servers sit on an internal network; agents list only granted tools |
| TOOL-F04, F05 (minimal), TRUST-F08 (tools) | Schema validation, then OPA; missing input fields mean deny |
| TOOL-F07 | Replay, conflict, five concurrent calls, and Redis down (writes refused, reads allowed) |
| TOOL-F10 | One redacted record per call, including denials |
| TRUST-F11 (confirm) | Answers are bound to one action; agents and other users cannot give them |
| REG-F01, OPS-F02, INFRA-F02 | Registry with mandatory owner and cost center; seed can be repeated |

### Guardrails: done, 2026-12-25

TRUST-F04 (input and output checkpoints): card, bank and SSN values are masked, and promises about funds
or internal risk reasons are rewritten. The rules live in the merchant pack. Nothing calls the service until
agent-runtime and model-gateway exist.

### Remaining
- model-gateway (GW-F01-F03, F08, F09), context-service (CTX-F01, F02, F09, F10)
- agent-runtime and the bakery agent (ORCH-F01, F05, F07, F08, F12)
- channel-gateway, web chat and simulated device (CHAN-F01-F03, F09)
- Langfuse tracing (OBS-F01-F03), 20-case eval harness (EVAL-F01)

### Needs from the owner
- A model provider key in `.env` (OPENAI_API_KEY or ANTHROPIC_API_KEY).
- Docker memory for Langfuse; the fraud dashboard is still in use by another session.

### Known gaps
- Token exchange proves the user, not the agent; the agent's own credential is M3 (TRUST-F01).
- knowledge.search_knowledge is left out of the bakery agent until knowledge-service exists (M2).
- A write whose outcome is unknown is stored as failed, so its key can never run it twice.
