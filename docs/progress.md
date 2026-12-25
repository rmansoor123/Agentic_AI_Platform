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

Needs from the owner: a model provider key in `.env` (OPENAI_API_KEY or ANTHROPIC_API_KEY), and Docker
memory freed for Langfuse. Work that needs neither comes first.
