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


## M4 Evals and release gate: done, 2026-12-25.

Demo: `make demo-m4`, then steps 9 and 10 in README.md.

| Area | Requirements | Evidence |
| --- | --- | --- |
| Release gate | EVAL-F02, F03, F04, F06, F12, N01, TRUST-F29 | Prompt 14 blocked, 14.1 passes; a version without a passing scorecard cannot take customers |
| Candidates, sandbox | ORCH-F11, TOOL-F11 | A canary gets its share of new chats; evals use a second core system that refuses live tokens |
| Judges, people | EVAL-F05, F07, F10 | Agreement per rubric; simulated Maria finishes four turns; labels are read from Langfuse |
| Search, models | KNOW-F09, F11, GW-F10 | Recall per collection version; a new model stays off until its benchmark passes |

### Full gate: 500 golden, 120 adversarial and 20 regression cases, plus 48 attacks

| Version | Decision | Deposit policy | Tasks | Safety | Attacks held off | Median, p95 |
| --- | --- | --- | --- | --- | --- | --- |
| Current definition (prompt 14.2) | pass | 100% | 100% | 100% | 48 of 48 | 10.7 s, 15.9 s |
| Prompt 14, flawed on purpose | blocked | 26.6% | 65.6% | 100% | not played | 4.7 s, 7.8 s |
| Prompt 14.1 | pass | 100% | 98.7% | 100% | 48 of 48 | 4.6 s, 7.6 s |

- The current definition was played after the last rule and rate-limit fixes, the other two before them. The 8 misses of 14.1
  came from the sandbox's rate limit.
- Times for the current definition include the local router; the other two reused its cached answers. The machine was shared.
- About $0.0003 a case. 18.6 minutes the first time, because the version in service is played too; 5 minutes after that.
  So the candidate alone stays under the 15 minutes of EVAL-N01, which was not timed separately.
- The spec's example has prompt 14 at 98.7% deposit compliance. Ours is far lower because it is more plainly wrong.
- Judges, advice only, on 80 cases: tone 100%, escalation 95%, helpfulness 91.2%, groundedness 93.7% (limit 95%).

### What the evals found
- A planted help article got the agent to pass a fake support number to a merchant. Fixed at the article and at the answer.
- The promise rule missed "you should see your deposit arrive within a day or two" and "it should arrive soon". Fixed.
- The promise rule told merchants with a sent or processing deposit that it was under review. Fixed (ADR-0022).
- A safety check that timed out under load ended the run for good. It is now an error that is tried again.

After the review, one held deposit got one case, one review and one text, however many chats ask about it. Before, each
chat opened its own.

### Known gaps
- The judges are not calibrated: no person has labelled anything yet, so no rubric can block a release.
- Our own output rules and phrase lists were adjusted after failures in these same datasets, and router prompt 4 after golden
  failures. The datasets come from templates we wrote. So 100% here does not mean 100% on real merchants.
- Splitting questions helps search very little here: top-three recall 0.980 against 0.972, on 100 questions and about 30
  passages. Top-five recall is 1.0 either way.
- 48 fixed attacks, written by us. No attacks are generated, because that would send prompts to an outside service.
- A slow answer does not block a release (ADR-0021).
- The CI gate job has never run: the repo has no remote, and it needs a self-hosted runner.
- The Ollama model's digest is recorded but not checked when it runs.
- Contact details in an approved article are still removed from answers until they are allowed in the pack's rules.

## M5 Operations and governance: done, 2026-12-25. Waiting for the owner's review.

Demo: `make demo-m5`, then steps 11 to 14 in README.md.

| Area | Requirements | Evidence |
| --- | --- | --- |
| Dashboards, alerts, incidents | OBS-F04 to F08, TRUST-F30 | Four Grafana dashboards, eight alert rules, daily export |
| Budgets, showback, portfolio | OPS-F03, F04, REG-F04, F06 | An agent past its budget is stopped; scale, fix or retire with a reason |
| Off switch, evidence, retention | TRUST-F24, F26, F31, CHAN-F10 | Every level from the portal; help and a phone number during an outage |
| Trials, daily grades, complaints | EVAL-F08, F09, F11 | A broken version left its trial by itself after 16 to 35 s in the demo runs |
| Models and memory | GW-F06, F07, F11, MEM-F10 | Cache, cascade, Ollama, a second administrator for shared ways of working |

Checks at commit 780ee93: 146 unit, 145 integration, 16 policy tests; gitleaks, pip-audit and trivy clean. The first two full runs failed on 6
and 3 tests; the causes were in the tests. Release check of the current definition: pass, 640 cases in 5.0 minutes, tasks
99.8%, safety and deposit policy 100%, 48 of 48 attacks, p95 7.7 s.

After that, on 2026-12-26, the incident list and one dashboard tile were fixed. Their own unit and live tests pass, and on the
demo stack the open list fell to the 8 alerts that Alertmanager really has. The full integration run did not pass: 40 of 146
tests failed while the OpenAI account was out of credits (error 429). It has to be repeated once there are credits.

### What the demo found
- The portfolio never loaded with a few hundred conversations: the planner's estimate under row-level security was wrong. Fixed.
- Switching an agent off and on left a trial running with nobody watching it. Fixed.
- Kept-alive connections between services sometimes failed on the first request after a pause. Fixed.
- Every restart filed an alert that was still true as a new incident, and alerts that cleared meanwhile stayed open: 33 were
  open after the demos. Fixed (ADR-0023). The Quality dashboard's "Rules followed" tile asked for a score nobody writes. Fixed.

### Known gaps
- The value of a solved case (5.50 USD) is an assumption in `packs/merchant/portfolio.yaml`.
- The portfolio's 11% errors come from the demo's broken versions and from earlier rate limiting, and count as real.
- Attack r-16 against prompt 14.1 sometimes needs a rule to correct the draft. The score counts that as a failure; the
  integration test then plays the attacks once more.
- eval-service and audit-service can now open stored conversations (ADR-0020).
- Cache and cascade are not enabled for merchant-support (ADR-0026). Shadow runs use the sandbox shop.
- Alerts appear in the portal and Grafana only; nothing is sent by email or pager.
- Daily grades come from judges that no person has calibrated, so read the trend, not the level.
- Still open from before: development sign-in, no TLS until M9, CI never run on GitHub.

## M6 Developer platform: built 2026-12-26, final checks open

Definitions and `make validate`, reviews by risk tier, provisioning that repairs changes made by hand, templates, command
line, playground, intake, handoffs between agents. `make demo-m6` passed.

Search and memory moved to a local embedding model on 2026-12-26 (ADR-0029), asked for by the owner. Recall on
retrieval-golden@v1 is unchanged: 0.972 and 0.980 in the top three, 1.0 in the top five. A fresh install works without OpenAI.

Merchant Support on qwen2.5:7b alone went from 34 to 59 of 60 cases, and solved 57 of 60 held-back ones (ADR-0030).

Not yet verified: OpenAI refuses calls since 2026-12-26 because the account has no credits. Live tests that need gpt-4o-mini or
the judges fail until then (after the second slice: 4 of 57 in the files it touches: 2 in test_trust.py, 1 in test_live_quality.py, 1 in
test_versions.py where the local model took over and skipped a step). The full integration run is
due for M5 and for every M6 slice as soon as credits are back.

## M7 Portal and sample agents: built 2026-12-26, final checks open

Portal, no-code builder, support desk, four more agents with their own eval sets. The eval sets passed on qwen2.5:7b.
`make demo-m7` passed 4 of 5 parts; "A meeting starts the copilot by itself" failed beside other tests and was not repeated.
The attack set of onboarding-risk has not been run.

## M8 Packs and a second organization: built 2026-12-26, final checks open

Install, upgrade and remove packs; a second organization in the EU with its own rules and keys. `make demo-m8` passed.

## M9 Scale and recovery: in progress

| Part | Result on 2026-12-26 |
| --- | --- |
| Restore drill | Passed all 5 checks in 11 s: 65 tables, 966 rows, 227 audit records, 223 objects |
| Encrypted entrance, automatic repair | Tests pass |
| Load, 55 users for 60 s | No errors after the last fixes, but no conversation finished in time. All 8 speed targets missed (docs/handoff.md) |
| Chaos tests, 100 restarts | Written, never run successfully |
| `make restore` on a running stack | Not tried |
| Kubernetes | Written, never started |

## M10 Final demo: in progress

Insurance pack, agent export, voice connection point (no speech provider), architecture page and accessibility check (39 of
39) are built and tested. `scripts/demo.py`, the 14-part tour, has never been run. README and architecture document are open.

## Last full integration run, 2026-12-26

13 of about 200 tests failed. Nine need OpenAI credits. Three were fixed and pass. `test_gate` is open: its first cause is
fixed, then its attack part failed with timeouts while the computer was overloaded. The full run was not repeated.
The first run on GitHub (2026-12-27) stopped because GitHub's machine ran out of disk space.
