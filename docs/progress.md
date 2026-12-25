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
- Containers join the stack when first needed (ADR-0008).

## M1 Thin slice: done, 2026-12-25. Waiting for the owner's review.

Demo: `make demo-m1`, then the steps in README.md.

| Area | Requirements | Evidence |
| --- | --- | --- |
| Channels | CHAN-F01-F03, F09 | Maria's request in a real browser: streaming, confirmation card, feedback |
| Runtime | ORCH-F01, F05, F07, F08, F12 | Limits, retries, pause and resume, clarifying question |
| Context | CTX-F01, F02, F09, F10 | Pinned immutable prompts, wrapped untrusted text, snapshot per step |
| Models | GW-F01-F03, F08, F09 | Ollama and OpenAI behind one endpoint; budgets; masking; cost per call |
| Tools | TOOL-F01, F02, F04, F05 (minimal), F07, F10 | See tests/integration/test_tools.py |
| Trust | TRUST-F04 (input, output), F08 (tools), F11 (confirm) | OPA decisions, bound confirmations, rewritten promises |
| Registry, seed | REG-F01, OPS-F02, INFRA-F02 | Owner and cost center mandatory; seed can be repeated |
| Tracing | OBS-F01-F03 | One Langfuse trace from channel to tools, without the account number |
| Evals | EVAL-F01 | 20 cases, below |

### Eval results, support-golden@v0 (20 cases)

| Models | Passed | Valid tool arguments | Deposit policy | Median | Cost per case |
| --- | --- | --- | --- | --- | --- |
| Mix: Ollama routes, OpenAI uses tools | 20, 20 | 100% | 100% | 4.7-6.3 s | $0.0002 |
| OpenAI only | 19, 19 | 100% | 100% | 5.4-6.7 s | $0.0003 |
| Ollama only | 15 | 95.6% | 100% | 7.1 s | $0 |

The first mix run scored 19; its miss led to support-router@2, so these cases are no longer unseen for the
router. Ollama latency was measured while another project shared it. Twenty cases cannot separate 19 from 20.

### Known gaps
- Token exchange proves the user, not the agent; the agent's own credential is M3 (TRUST-F01).
- A run interrupted by a runtime crash is not resumed until M2 (ORCH-F03).
- No knowledge or memory yet; those sections of the context are empty until M2.
- Wording: the deposit reply can tell a calm merchant that they sound upset.
- CI has not run on GitHub: the repo has no remote.

Next: M2, runtime depth. Not started; CLAUDE.md says to wait for the owner.
