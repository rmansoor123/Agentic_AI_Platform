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

## M1 Thin slice: done, 2026-12-25. Reviewed.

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

## M2 Runtime depth: done, 2026-12-25. Waiting for the owner's review.

Demo: `make demo-m2`, then the steps in README.md.

| Area | Requirements | Evidence |
| --- | --- | --- |
| Orchestration | ORCH-F02-F04, F06 | Six templates; runtime killed mid-run twice; wait survives restarting runtime, worker and Temporal |
| Context | CTX-F03-F08, F11 | Budgets, reranking, isolation, freshness marks, summaries, stable prefix, glossary |
| Memory | MEM-F01-F07 | Second visit recalls the first; account numbers and claims of authority are refused |
| Knowledge | KNOW-F01-F08 | Exact error code first, with citations; restricted text never returned |
| Resilience | GW-F04, TOOL-F08 | Provider outage falls back within the request; failing tool is cut off |
| Channels, tenancy | CHAN-F08, XC-TEN-02 | Text to the mock inbox; isolation suite covers memory, documents, sessions, runs, approvals, notifications and tool tokens |

After the review, the isolation suite found that an agent token could start a run on another merchant's session and read
its history or summary. Fixed, together with missing merchant checks on feedback, notifications and memory ingestion.

### Eval results, support-golden@v0 (20 cases)

| Models | Passed | Median | Cost per case |
| --- | --- | --- | --- |
| Mix | 20, 20 | 5.7-7.2 s | $0.0002 |
| OpenAI only | 20 | 4.8 s | $0.0003 |
| Ollama only | 14 | 8.9 s | $0 |

These cases were used while tuning prompts, so they show no regression rather than quality on new questions. M4 adds
unseen and adversarial sets. The Ollama run is from before empty replies were escalated.

### Known gaps
- If OpenAI is down, tool use falls back to Ollama, which passed 14 of 20 cases.
- An event lost between the runtime and the bus means one visit is not remembered (outbox: M9).
- The event bus has no authentication on the private network (M3, M9).
- Memory uses our own engine, not Mem0 (ADR-0015); the reranker is smaller than the spec's default (ADR-0013).
- The risk team is a command until the review portal (M6). Texts go to a mock inbox.
- Token renewal uses one key shared by three services until M3 (ADR-0014).
- Latency targets are measured in M9. CI has not run on GitHub: the repo has no remote.

## M3 Trust and access: done, 2026-12-25. Waiting for the owner's review.

Demo: `make demo-m3`, then the steps in README.md.

| Area | Requirements | Evidence |
| --- | --- | --- |
| Identity | TRUST-F01-F03, TOOL-F03, REG-F02 | Revoked or unregistered agents are refused everywhere; a tool token opens one tool for 60 s |
| Kill switch, limits | TRUST-F31 (basic), REG-F05, TOOL-F09 | Tool, version, agent, model and tenant switched off and on again; runaway loop throttled |
| Guardrails | TRUST-F04-F07, XC-SEC-02, KNOW-F10 | Detectors are configuration; attacks in messages, tool results and documents are stopped |
| Decisions | TRUST-F08-F11, F13, TOOL-F05 | Every access decided and recorded; a new policy tried on old decisions; reviewer's decision resumes the run |
| Audit | TRUST-F25 | A changed or deleted record, or a changed log entry, is found |
| Data | TRUST-F20-F23, TOOL-F06, MEM-F08, F09, XC-SEC-01, XC-SEC-03 | Private number scan of every store; a destroyed merchant key; exact database rights per service |

### Eval results, support-golden@v0 (20 cases)

| Models | Passed | Median | Cost per case |
| --- | --- | --- | --- |
| Mix | 20, 20 | 6.0 s | $0.0002-0.0003 |
| OpenAI only | 20 | 5.7 s | $0.0003 |
| Ollama only | 14 | 15.1 s | $0 |

Same cases as before, so they show that the protections broke nothing, not how well attacks are caught in general. M4
adds adversarial sets. The machine was shared with another project during the runs.

### Known gaps
- Sign-in is still a development stub without a password, and the second factor is a fixed demo code.
- The injection classifier raised 6 false alarms on 45 harmless texts. On messages it therefore only flags; patterns
  decide. On documents it holds the text for a person. Harmful-language detection is a word list (ADR-0018).
- Traces are not sealed with the merchant's key and have no retention limit yet (M5, ADR-0020).
- Someone with full database access could cut entries off the end of the audit log unnoticed (M9, ADR-0019).
- No TLS between services and no login on the event bus until M9. All ports are open on this machine only.
- Agents share one runtime, so an agent's identity is a checked record, not a secret of its own (ADR-0017).
- If OpenAI is down, tool use falls back to Ollama, which passes 14 of 20 cases.
- CI has not run on GitHub: the repo has no remote.

Next: M4. Not started; CLAUDE.md says to wait for the owner.
