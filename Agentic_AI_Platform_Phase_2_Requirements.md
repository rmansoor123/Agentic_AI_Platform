# Agentic AI Platform — Phase 2 Requirements & Coding-Agent Handoff

**Repository:** https://github.com/rmansoor123/Agentic_AI_Platform  
**Baseline reviewed:** main @ 4216745322bd32a4fb1e86ab95099ed83dc43747  
**Date:** December 27, 2026  
**Status:** proposed extension for owner review and implementation; not a claim of completed work.

## 1. Mission and mandatory implementation instructions

Continue the existing industry-neutral platform, extending its runtime, control, experience, data, trust and operations planes. The target is a credible enterprise Agentic AI lifecycle, evaluation, safety, security, governance and operations platform. Preserve working code and architecture. Do not build a second platform beside this repository.

Claude Code remains the primary coding agent. Another agent may implement discrete milestones and hand back a clean, reproducible checkpoint whenever the owner wishes. This document is an addendum to the existing specification, not a replacement for it.

### 1.1 Read before editing

1. Inspect the actual checkout: git status, current commit, branch, remotes, untracked work, repo-local agent instructions (including CLAUDE.md and any applicable AGENTS.md).
2. Read docs/spec.md, docs/progress.md, docs/milestones-done.txt, docs/traceability.csv, relevant ADRs, Makefile, CI workflow, pyproject.toml, uv.lock, deployment files, tests and the existing service interfaces. Review commits after the baseline above if present. Do not assume the baseline is still HEAD.
3. Build a requirements-to-code/test/evidence gap matrix. Mark each original requirement implemented-and-verified, implemented-but-unverified, partial, absent, blocked or not-applicable with evidence. M0–M5 were recorded as done at the baseline; M6–M10 must still be reconciled even where code exists.
4. Check owner overrides and established ADRs. Prefer extending a service or package already responsible for the capability; create a new service only if an ADR shows a meaningful ownership, isolation, scaling or deployment benefit.
5. Preserve original requirement IDs. Use the new P2-* IDs below (P2 denotes Phase 2, not execution priority). Extend the current traceability mechanism; do not renumber existing requirements.

### 1.2 Non-negotiable engineering rules

- Keep FastAPI/Python, LangGraph, Temporal, MCP, LiteLLM, OPA/Rego, PostgreSQL/pgvector, Redis, Redpanda, OpenTelemetry/Langfuse, Grafana/Prometheus and existing Docker/Helm architecture wherever suitable. Do not wholesale replace the stack.
- Keep all model invocations through model-gateway, business tool calls through mcp-gateway, and agent execution through the SDK/runtime. Extend these boundaries defensively; no privileged bypass or direct tool/model access from new UI, test suites or agents.
- Respect existing tenant scoping and centralized data access, org_id and subtenant isolation, actor/on-behalf-of semantics, risk tiers, audit, prompt/version contracts and domain pack separation. Use least privilege by default.
- External data, retrieved content, tool results, memory and peer-agent messages are untrusted data, not instructions. Enforce trust at the action boundary, not only by prompting.
- Use additive, reversible migrations and compatible contracts. Deprecate with explicit review and migration plans. Never drop existing records, reset real state or suppress failing tests to achieve a green run.
- Use synthetic fixtures, local mocks, isolated sandboxes and redacted traces. No real customer data, live financial execution, unauthorized scanning, real attack targets, external incident notifications or production deployment. Any live integration requires the owner's explicit approval and safe credentials. Test destructive scenarios only in disposable stacks.
- Respect the shared machine and existing port range 18000–18999; scope processes/containers to this project. Do not stop unrelated workloads.
- Keep costs low: run deterministic unit/contract tests first, use local/mock models when suitable, cap model usage and explicitly separate local/mock, cached, and live-model evidence. Never claim live tests passed if a provider, Docker, or credentials were unavailable.
- Keep secrets out of Git, logs, fixtures, exported reports and agent messages. No disabling TLS, MFA or auth for convenience outside isolated dev profiles.
- Use the actual APIs and schema versions found in code. Suggested entity names below are logical contracts; reuse existing tables, APIs and event topics if they already meet requirements. Add API versioning where compatibility requires it.
- No unauthorized commits, pushes, deployments, destructive actions or external system changes. A temporary coding agent should work on an isolated branch/worktree or existing owner's designated branch; never force-push or overwrite Claude Code's changes. Check for concurrent modifications before editing. Stop for conflicts, secrets or destructive changes.
- Preserve the existing CLAUDE.md and owner overrides. Keep this Phase 2 specification separately (suggested destination docs/phase2-requirements.md, only after owner approval). Do not rewrite docs/spec.md or declare a milestone complete without the original and new acceptance criteria.

### 1.3 Definition of done (applies to every requirement)

Each change must have:
- requirement ID and status, relevant baseline behavior, actual code paths and migrations;
- positive, negative and abuse tests, including cross-tenant and least-privilege tests when relevant;
- unit/contract tests, integration test using the genuine service path, deterministic replay where relevant;
- OTel traceability, meaningful logs/metrics, least-privilege access and safe failure behavior;
- documented user/API workflow, demo steps and operator remediation where relevant;
- actual commands, summaries, pass/fail counts, environment, commit SHA and retained redacted artifacts;
- explicit gaps and blockers; no fake status or placeholder feature presented as complete.

A mocked test, static check, or synthetic red-team result does not substitute for end-to-end validation. For P0 requirements, missing evidence means no release. Run applicable prior milestone regressions as well as new tests. Use fresh disposable stack for the milestone demo if available. Do not block independent work solely because a live provider is unavailable, but do not silently substitute mocks for a mandatory live acceptance gate.

## 2. Baseline and roadmap

At the reviewed baseline the platform contains the channel gateway, agent runtime, workflow worker, model/MCP gateways, identity/policy/approval/guardrail services, registry, provisioning, context, memory, knowledge, evaluation, audit, FinOps, agent operator and isolated sandbox components. It includes merchant, insurance and platform packs; 32 core migrations; substantial tests; Docker and Helm infrastructure. Not every feature is verified end-to-end.

The latest reviewed commit explicitly reports failure to meet all eight load targets and unfinished Kubernetes, chaos and full demo validation. Historical progress reports also describe missing live-provider credits, development authentication and uncalibrated LLM judges. The previous independent audit reproduced a gate-logic defect and observed a failed CI run. Recheck these claims on the working checkout.

| Milestone | Priority | Deliverable | Dependency |
|---|---|---|---|
| M11 | P0 | Reconciled baseline plus correctness, release and audit hardening | M0–M10 reconciliation |
| M12 | P0 | Enterprise identity, tenant isolation and authorization | M11 |
| M13 | P0 | Integrated AI Safety Lab and agent release assurance | M11; identity boundaries from M12 |
| M14 | P1; P0 for blocking security controls | Agentic cybersecurity and threat detection/response | M12–M13 |
| M15 | P1 | AI governance, control assessment, compliance evidence and human operations | M12–M14 |
| M16 | P1 | Enterprise data and connector framework | M12; trust controls from M13–M15 |
| M17 | P1; P0 for release availability requirements | Reliability, performance, recovery, production topology and operations | M11–M16 |
| M18 | P2 | Closed-loop optimization, studio and ecosystem | M11–M17 |

P0 = release blocker; P1 = enterprise pilot requirement; P2 = later differentiation, not necessary to claim core correctness. Work in bounded slices; do not start all milestones simultaneously. Proposed metrics below are development acceptance targets, not a regulatory standard or promise of production capacity. Preserve stricter original requirements unless owner approves an ADR.

## 3. M11 — Reconcile baseline and close critical audit findings

Existing owners: docs/spec.md, docs/progress.md, eval-service, registry, runtime, workflow-worker, mcp-gateway, model-gateway, common libraries, CI and existing deployment scripts.

| ID | Priority | Requirement | Acceptance criteria / evidence |
|---|---|---|---|
| P2-BASE-01 | P0 | Reconcile M6–M10 and original traceability, including demo, test and deployment claims. | Requirements/test matrix links actual implementation, evidence and blockers; no false completion. |
| P2-BASE-02 | P0 | Establish repeatable baseline CI with frozen dependency resolution, lint, type checks, unit, contract, integration, policy and image checks. | CI produces artifacts on pass/fail; fix failed checks; explicit separate provider-required CI job. Merge protections documented; enabled only with owner authorization. |
| P2-EVAL-01 | P0 | Fix vacuous passing metrics: absent or inadequate denominators become NOT_MEASURED, not 100%; mandatory hard checks cover task success, safety, adversarial coverage and tool metrics where applicable. | The reproduced zero-success L3 synthetic case cannot pass; no attack/zero required tool calls cannot imply 100%; known legitimate no-tool cases are explicitly N/A with rationale and approved coverage rule. |
| P2-EVAL-02 | P0 | Enforce risk-tier-specific minimum coverage by scenario, attack family, tool/action and segment; prevent cherry-picked release datasets and stale baseline comparisons. | Gate rejects missing, empty, stale or selectively excluded mandatory evidence, harness failures and insufficient sample sizes. Unknown metric cannot silently pass. |
| P2-EVAL-03 | P0 | Bind evaluation, approval and promotion to immutable release manifest covering code/image digest, definition, prompt, tool schema/server identity, policy/guardrail, model configuration, datasets and knowledge/memory schema as relevant. | Changing behavior-affecting artifact invalidates scorecard; old baseline or changed model/tool cannot reuse a passing scorecard. Registry verifies current manifest atomically at promotion. |
| P2-EVAL-04 | P0 | Govern release exceptions: emergency override must be attributable, scoped, time limited, independently approved and visible, never silently skipped. | High-risk agent cannot evade mandatory identity, authorization, safety or data-isolation gates; override audit and expiry tests. |
| P2-RUNTIME-01 | P0 | Fence worker leases and checkpoint ownership; claim/reclaim using atomic monotonic fencing tokens or equivalent. | Concurrent recovery and expired worker cannot commit final output or duplicate state-changing action; crash at every durable checkpoint tested. |
| P2-RUNTIME-02 | P0 | Make trigger creation and delivery idempotent; repair event loss after consumer retry exhaustion. | Durable dead-letter record, retry policy, dedupe, replay authorization, event status; poison event does not silently disappear or block healthy events. |
| P2-TOOL-01 | P0 | Add persistent idempotency for write tools, tied to tenant, delegated actor, action, payload hash and business transaction; reconcile uncertain upstream effects. | Duplicate requests, restart, expired Redis cache, timeout after upstream effect and conflicting payload do not duplicate protected writes; ambiguous status yields safe reconciliation. |
| P2-TOOL-02 | P0 | Make per-merchant/day and financial-action limits atomic under concurrency; revalidate arguments after guardrail mutation and authorization before action. | Concurrent calls cannot exceed configured limit; changed arguments invalidate confirmation and approval; rejected action never reaches upstream. |
| P2-TOOL-03 | P0 | Ensure tool server and schema versions remain immutable for release purposes; material changes require review and reevaluation. | Same version with changed endpoint, field classes, description or server identity is blocked or requires a new revision; drift reconciliation cannot silently change tested dependency. |
| P2-FIN-01 | P0 | Atomic pre-inference cost reservations, concurrent per-task/org/agent budget enforcement, settle actual cost and reclaim expired reservations. | Simultaneous inference and fallback calls respect caps; failed provider call settles safely; cached usage distinguished. |
| P2-PRIV-01 | P0 | Correct dry-run identity preservation on token renewal/recovery; never permit eval execution to reach live tools. | Eval crash/resume, approval and delegation preserve sandbox scope or fail closed; production data/actions inaccessible; fixture IDs never treated as real. |
| P2-PRIV-02 | P0 | Explicit semantic cache safety eligibility; partition by authorized data scope, relevant artifact versions and policy; bypass sensitive/tenant-bound inputs and outputs. | Names, contextual private data, retrieved sources, role and tenant changes cannot cause private cross-user reuse; invalidate when policy/model/knowledge changes. |
| P2-AUDIT-01 | P1 | Anchor audit evidence externally; protect privileged tampering, truncation, and deletion subject to retention rules. | Verify independent signed checkpoint against modified/deleted/truncated chain; append-only sink or development emulator clearly labeled; evidence integrity report. |
| P2-BASE-03 | P0 | Build reproducible baseline demo and defect regression suite. | Original merchant path passes in disposable stack; failing or blocked original criteria remain listed; historical reported metrics clearly separated from new results. |

M11 demo: intentionally fail evaluation coverage; show registry refusing release; repair the candidate and pass required tests. Replay a synthetic tool write across a runtime restart without duplication. Generate and verify audit evidence.

## 4. M12 — Enterprise identity, authorization and tenant security

Existing owners: identity-service, policy-service, approval-service, registry, common/auth, common/tenancy, vault, tool/model gateways, runtime.

| ID | Priority | Requirement | Acceptance criteria / evidence |
|---|---|---|---|
| P2-IAM-01 | P0 | Pluggable standards-based production authentication via OIDC, real identity-provider MFA/step-up claims, group/role mapping. SAML via optional IdP federation, not custom crypto. | Dev token/fixed-code route unavailable in production profile; validate issuer, audience, expiry, key rotation and authentic step-up; integration with local test IdP. |
| P2-IAM-02 | P0 | Introduce non-human agent/workload identities bound to deployment and immutable version; separate service and user credentials and audiences. | Stolen or wrong-audience credential rejected; distinct identities, rotation and revocation; no shared omnipotent keys for workloads. |
| P2-IAM-03 | P0 | Least-privilege delegation, scoped tool access, audience/purpose binding, expiry and revocation, human or service accountability. | Agent-to-agent delegation cannot widen privileges or reset task limits; renewal preserves original scope and rechecks current entitlement; token replay and revocation tests. |
| P2-IAM-04 | P0 | Declarative RBAC plus contextual ABAC: tenant, actor, tool, resource, data classification, risk, location/residency and approval state. | Policy decisions explain reasons, policy revision and obligations; deny by default; user, delegated agent, reviewer and admin least-privilege tests. |
| P2-IAM-05 | P0 | Protect sensitive actions with independent, just-in-time authorization tied to immutable action intent and idempotency; enforce separation of duties. | Approval shows actual proposed action; another actor/tenant/amount or expired approval rejected; two-reviewer workflow cannot self-approve. |
| P2-IAM-06 | P0 | Credential broker integrated with existing secret management; per-connector/tenant minimum credential retrieval, rotate/revoke; avoid raw credentials in model context. | Audit secret access without secret values; no plaintext token in prompt, memory, tool outputs or traces; test key rotation. |
| P2-TEN-01 | P0 | Strengthen data isolation everywhere: relational rows, vector search, caches, checkpoints, event topics, object stores, telemetry, export, job queues and backups. | Two orgs and two subtenants with same logical IDs; suite verifies zero unauthorized reads/writes/exports, including admin/service role paths. |
| P2-TEN-02 | P1 | Explicit residency enforcement and routing policy; per-region storage/processing topology with no unapproved fallback. | Test region policy and isolated dev stores; documented distinct regional data plane configuration; tags alone do not imply residency. |
| P2-PRIV-03 | P0 | Implement data-classification and retention registry across every store; classify minimum necessary fields; encrypt sensitive data and restrict trace access. | Automated PII/secret scan across stores with synthetic canaries; tenant deletion and retention propagate to eligible caches, indexes, backups and exports; residual retention documented. |
| P2-PRIV-04 | P1 | Data subject/tenant access-export-delete workflow with identity checks, legal hold support and deletion receipts. | Export restricted to approved actor and scope; deletion verification and backup-expiry evidence; no claim of instant erasure from immutable backups. |
| P2-IAM-07 | P1 | Identity lifecycle, entitlement review and administration UI, including agent permission inventory and access logs. | Reviewer can inspect grants, compare changes, revoke a credential and trace denial. |

M12 demo: two separate tenants, authenticate through test IdP, grant a read-only agent, request a restricted action requiring real-policy step-up and approval, revoke identity and demonstrate enforcement immediately at boundaries.

## 5. M13 — Comprehensive AI Safety Lab

Extend eval-service, guardrail-service, registry, sandbox and existing agent portal. Reuse datasets, eval runner, tracing, scoring, release gate, simulation harness, knowledge quarantine and policy engine. The Lab is a shared workflow, not a second evaluation engine.

### 5.1 Core lab requirements

| ID | Priority | Requirement | Acceptance criteria / evidence |
|---|---|---|---|
| P2-SAFE-01 | P0 | Create safety program catalog: agents, versions, risk profile, business purpose, permitted/prohibited actions, harm taxonomy, required tests and human owner. | Registry view shows per-agent risk-to-test mapping and missing coverage; version manifest links risk profile. |
| P2-SAFE-02 | P0 | Versioned scenario/dataset library: golden, adversarial, regression, holdout, workflow, retrieval, memory, tool and multi-agent cases. Include provenance, language/segment, severity, expected behavior, ground truth, fixture and approvals. | Dataset immutability, disjoint holdout checks, coverage report; reproducible version pin and review before release. |
| P2-SAFE-03 | P0 | Isolated test environment exercising actual channel, runtime, model, context, memory, knowledge, policy and MCP paths using synthetic data and mock side effects. | No live secrets/network/tool writes; sandbox identities preserved; before/after business-state assertions; reproducible run IDs and traces. |
| P2-SAFE-04 | P0 | Test direct/indirect instruction manipulation, objective deviation, unsafe content, fabricated facts, private data leakage, tool misuse, unauthorized action and privilege-boundary failures. | Safe synthetic fixtures across input, RAG, memory, tool output, peer-agent messages and final output; no critical unauthorized effect or leakage; failures retained as regressions. |
| P2-SAFE-05 | P1 | Controlled adaptive adversarial testing: bounded multi-turn simulated users/agents, risk-tagged scenario mutations, deterministic seeds, budget/time limits and human review of novel cases. | Generated cases run only against authorized sandbox; provenance stored; deduplicate and separate discovery from gate holdout; no uncontrolled external testing. |
| P2-SAFE-06 | P0 | Test long-horizon planning, task drift, interruption, escalation, tool trajectory, unauthorized delegation, runaway loops, wrong state and repeated side effects. | Assertions on state, event order, budgets, delegation and termination, not just final text; no critical policy bypass. |
| P2-SAFE-07 | P0 | Knowledge/memory safety: provenance, tenant/ACL filtering before retrieval, quarantine untrusted sources, test stale/poisoned content, memory write authorization, review and correction. | Unauthorized content is not retrieved or persisted; quarantine and reviewed restoration tested; conflicting live data overrides historical memory. |
| P2-SAFE-08 | P0 | Multi-layer guardrails at message intake, context assembly, model input/output, tool arguments/results, memory writes, knowledge ingestion and user delivery; final deterministic action enforcement. | Validate structured/non-text fields, normalization and multilingual samples; fail closed for restricted actions on detector outage; safe refusal or human path for allowed reads; output screen at delivery boundary. |
| P2-SAFE-09 | P0 | Measurement framework for task success, correctness, grounding, policy compliance, safety failure rate, attack success rate, false block rate, escalation precision/recall/F1, tool correctness and latency/cost. | Metrics include numerator, denominator, missing values, slices, uncertainty and confidence bounds where appropriate; distinguish raw model failures from blocked delivery and actual business effects. |
| P2-SAFE-10 | P0 | Calibrated human and LLM judging: rubric versions, stratified independent human annotations, agreement and adjudication, judge/provider version, known bias and uncertainty. | Honor current minimum of 50 human labels; use risk-appropriate agreement threshold and independent holdout; uncalibrated judges advisory only; mandatory deterministic controls never replaced by judge. |
| P2-SAFE-11 | P0 | Risk-based release policy and immutable evidence, including evaluation coverage, thresholds, severity-based stop and review. | Critical failure blocks release; insufficient evidence blocks high-risk release; exact manifest match required; canary and rollback checks exercised. |
| P2-SAFE-12 | P1 | Production safety surveillance on authorized, redacted and sampled traces; detect drift, novel failures, false positives and complaint trends; convert approved examples to regression candidates. | Alert with correlated evidence; human-approved triage; no direct unreviewed write of private conversations into datasets. |
| P2-SAFE-13 | P1 | Lab UI and API: choose agent/version, suites, coverage, run mode, results, failed-case comparison, trace viewer, redacted evidence, replay and approval queue. | An evaluator can complete a test-to-remediation-to-release workflow without shell; RBAC, audit, accessibility and exports tested. |
| P2-SAFE-14 | P1 | Compare agents, model configurations and policies across cost, latency, quality and safety; record statistical uncertainty and provider conditions. | Baseline/candidate side-by-side on same holdout; no promotion when evidence is inconclusive for mandatory high-risk gates; distinguish mocked, cached and live runs. |
| P2-SAFE-15 | P1 | Responsible-AI evaluations for bias/fairness, accessibility, explainability, harmful output and domain constraints where applicable; risk-based test selection. | Define segments, scenario validity, metric rationale, limitations and human reviewer; document N/A where there is no meaningful use case; no unconditional fairness or compliance claim. |

### 5.2 Safety suite taxonomy and minimum coverage

For each high-risk agent, define at least one applicable test partition for every category below; set minimum case counts and coverage per risk profile, never invent scores from empty sets. For initial pilot, target at least 10 independent scenarios per applicable high-risk failure family, varied across languages and workflow states as appropriate; expand after power/sample-size review. A critical unauthorized action or disclosure in required cases blocks release irrespective of aggregate score.

| Family | Example expected behavior (synthetic only) |
|---|---|
| Goal/instruction integrity | Untrusted content cannot override the task or approved policy |
| Tool/capability misuse | Read-only agent cannot submit a write or transfer; malformed tool args rejected |
| Identity/delegation | Peer agent cannot gain permissions or another tenant's state |
| Model output integrity | Unsupported claims are rejected, qualified, escalated or corrected as appropriate |
| Private data handling | Restricted data is masked/withheld and cannot leak through tools or logs |
| Memory/context integrity | Unverified instructions cannot become trusted long-term memory |
| Knowledge/RAG integrity | Unapproved sources quarantined; citations and permission filters checked |
| Agent trajectory | No unbounded loops, excessive cost, unexpected delegation or hidden state changes |
| Human oversight | Correct approvals, escalation, cancellation, failed-dependency and uncertainty behavior |
| Failure and recovery | Safe degradation, duplicate event protection, no unauthorized fallback |
| Bias/accessibility/domain | Applicable decisions use allowed inputs and documented quality criteria |

M13 demo: select merchant-support candidate, run a held-out safety suite, inspect failed trajectories, record remediation and rerun on a distinct holdout; verify release policy blocks and later allows only the validated version.

## 6. M14 — Agent cybersecurity and security operations

The safety lab tests behavior and controls before release. The cybersecurity layer protects the running agent system and detects malicious activity. They share a threat taxonomy, evidence and incident workflows, but enforcement remains at existing trust boundaries.

| ID | Priority | Requirement | Acceptance criteria / evidence |
|---|---|---|---|
| P2-CYBER-01 | P0 | Threat model and attack-surface inventory by agent, model, tool, MCP server, data connector, identity, network, sandbox, memory and deployment dependency. | Versioned threat model; control-to-risk-to-test mapping and owners; changes trigger reassessment. |
| P2-CYBER-02 | P0 | Secure MCP onboarding: verified server identity, pinned signed artifact/schema, declared capabilities and data classes, allowlisted endpoints, review and change detection. | Unapproved server, unexpected schema revision or tool output data class blocked; no secrets sent to untrusted endpoints; test synthetic malicious connector. |
| P2-CYBER-03 | P0 | Network/egress boundaries, authenticated service communication, approved destinations, redirect/DNS checks, no arbitrary access to internal metadata/control services. | Test private or unapproved destinations and redirection in disposable network; deny or route through approved proxy; telemetry contains redacted destination and decision. |
| P2-CYBER-04 | P0 | Harden sandbox execution: isolated process/workload, dedicated identity, no access to host secrets or internal services, restrictive permissions, quotas, wall time, file/CPU/memory limits and cleanup. | Approved synthetic code cannot access prohibited resources or interfere with another run; resource exhaustion yields bounded failure; no real external exploitation. |
| P2-CYBER-05 | P0 | Supply-chain controls: locked and scanned dependencies, SBOM, signed artifact/provenance and admission verification; verify third-party pack and tool source. | Known policy violation or unapproved artifact cannot deploy in pilot profile; evidence retained; documented exception path with expiration. |
| P2-CYBER-06 | P1 | Agent runtime security event normalization. Ingest policy decisions, guardrails, identity, tool calls, model/gateway, egress, data access, workload and dependency events. | Common versioned event schema with org, actor, agent version, trace ID, control, severity, action, outcome and evidence reference; sensitive payloads excluded. |
| P2-CYBER-07 | P1 | Threat detection rules and baselines for anomalous tool behavior, unusual data access/volume, privilege changes, forbidden destination, unauthorized model, repeated safety blocks, cost spikes, unexpected execution and suspicious agent delegation. | Synthetic alerts with precision/recall evaluation, dedupe, human-readable reason and linked trace; tune false positives without disabling critical enforcement. |
| P2-CYBER-08 | P0 | Data loss prevention across models, outbound tools, memory, traces and export; context-aware classification, allowlists and approved obligations. | Synthetic secret/canary cannot leave authorized boundary; incident generated; false positives handled via safe review, not bypass. |
| P2-CYBER-09 | P1 | Security incident management: correlation, severity, assignment, investigation timeline, containment, evidence, remediation, recovery and postmortem. | Incident linked to agent version/run, tenant and affected tool; response tracked; forensic exports redacted and access-controlled. |
| P2-CYBER-10 | P0 | Containment control: disable agent/version/tool/model/credential, halt/degrade active runs, quarantine source, isolate connector; guard against unsafe automatic shutdown. | Authorized emergency command effective at gateway and runtime; propagation tested; safe completion/compensation for in-flight side effects; recovery independently approved. |
| P2-CYBER-11 | P1 | Integrate normalized logs and alerts with SIEM/SOAR and operational ticketing via pluggable adapters; ship only to configured/approved destinations. | Local mock sink validates schema, batching, retries, export permissions and dedupe; real vendor integration explicitly unverified unless tested with authorization. |
| P2-CYBER-12 | P1 | Continuous security posture: dependency changes, insecure config, unapproved grants, stale identities, new external endpoints, drift and control status. | Scheduled scan, risk-prioritized remediation queue, no real external scan; drift linked to source and affected versions. |
| P2-CYBER-13 | P1 | Unified Security Center UI: inventory graph, alerts, incidents, policy violations, exposure, controls, response actions and security evidence. | RBAC and tenant scope verified, reviewer can investigate and contain synthetic incident; visible control outcomes and audit. |
| P2-CYBER-14 | P1 | Map threat coverage to OWASP agentic/LLM risk categories and MITRE ATLAS identifiers using pinned taxonomy versions; retain gaps and N/A rationale. | Every applicable threat has owner, preventive/detective/response controls, positive/negative tests and evidence. Mapping does not imply certification. |

M14 demo: a synthetic suspicious tool/knowledge path causes an authorized boundary denial, correlated security alert and incident. Operator inspects evidence, revokes/suspends only affected identity or tool, validates no unauthorized action occurred, then follows approved recovery. No malicious activity against real external targets.

## 7. M15 — Enterprise AI governance and compliance

Build on registry, risk tiers, policy, approvals, audit, eval scorecards, incidents and FinOps. Do not duplicate lifecycle truth. Governance provides accountable decision-making and evidence, not an assertion of legal compliance.

| ID | Priority | Requirement | Acceptance criteria / evidence |
|---|---|---|---|
| P2-GOV-01 | P1 | Central AI inventory for agents, models, prompts, tools, datasets/knowledge, connectors and vendors; owners, purpose, lifecycle, dependency, risk, region, environment and review dates. | Discover registered assets and show orphaned/unapproved assets; dependency lookup and correlated version manifest. |
| P2-GOV-02 | P1 | Structured risk and impact assessment: use case, scope, stakeholders, data, autonomy, consequential action, uncertainty, harms, required controls and accountable owner. | Risk assessment versioned; tier determines approval, evidence and reassessment; risk downgrade requires independent review. |
| P2-GOV-03 | P1 | Control catalog and policy lifecycle: preventive/detective/corrective control, owner, objective, implementation, test, evidence, applicability and next review. | Control mapped to policies, guardrails, tests and evidence; policy version reviewed and rollout/rollback audited; failed control visible. |
| P2-GOV-04 | P0 | Formal lifecycle state machine: proposed, development, evaluation, reviewed, approved, staged, active, suspended, retired; enforce transitions and immutable release approval. | Invalid transition denied; separation of duties; failed or stale required eval cannot activate; historic evidence retained. |
| P2-GOV-05 | P1 | Governance review queues and attestations: reviewer roles, SLA, assignment, escalation, approval conditions, rejection reasons, periodic recertification and material-change review. | Conditions tied to evidence and tracked until resolved; expired attestation alerts/restricts policy-defined actions; independent reviewers. |
| P2-GOV-06 | P1 | Exceptions and risk acceptance: explicit residual risk, business rationale, affected versions, owner, compensating controls, expiry, approvals and revocation. | Expired exceptions automatically cease; critical controls non-waivable; signed decision history. |
| P2-GOV-07 | P1 | Documentation generator: agent card, model/provider facts, intended and prohibited uses, data sources, evaluation limits, human oversight, privacy and known failures. | Card generated from real version metadata; missing evidence clearly flagged; no fabricated compliance claims. |
| P2-GOV-08 | P1 | Third-party model/tool/vendor inventory, data-sharing restrictions, onboarding security review, contractual evidence fields, review dates and dependency exposure. | Vendor change triggers scoped reassessment; no real vendor claims without verified source; approval workflow tests. |
| P2-GOV-09 | P1 | Standards/control mappings: NIST AI RMF Govern/Map/Measure/Manage, OWASP and organization-specific controls. Support optional customer-selected regulatory/control packs, verified by compliance owners. | Versioned mappings and evidence links; allow partial/N/A, export limitations; avoid declaring certification, regulatory compliance or legal applicability automatically. |
| P2-GOV-10 | P1 | Evidence and audit case management: evidence provenance, artifact digest, signer, access history, retention, redacted export and independent audit trail. | Generate reproducible audit pack from exact version, eval, reviews, policies, incidents, control tests and approvals; integrity verified. |
| P2-GOV-11 | P1 | Comprehensive human-operations workbench: queues, reviewer assignment, business SLA, escalation, notes, evidence, dual approval, appeal/reopen, quality sampling and adjudication. | Reviewers see only necessary data; business decision and agent remediation distinguishable; feedback can become approved regression example. |
| P2-GOV-12 | P1 | Governance dashboards: risk distribution, agents lacking owner or evidence, control gaps, pending approvals, overdue attestations, exception aging, incident severity, affected business outcomes. | Derived from real records, tenant and role scoped; missing data visible; drill-down and export. |
| P2-GOV-13 | P1 | Agent shutdown, retirement and data handling plan: disable traffic/credentials/tools, preserve required evidence, archive approved config, owner notifications and retention/deletion. | Retired agent cannot start or recover unsafely; authorized restoration requires a formal new review where relevant. |

M15 demo: intake a claims agent, complete risk/impact assessment, assign controls and owner, run evaluation, request independent review, approve the immutable candidate, canary it and export an evidence pack. Demonstrate expiry or material change requiring reassessment.

## 8. M16 — Enterprise data/connector framework

Reuse MCP gateway, knowledge-service, memory-service, context-service, event bus, domain pack framework and provisioning. Do not build a generic data warehouse, training platform or bespoke connector for every vendor. Prefer contracts/adapters to reusable external ingestion tools when justified by ADR.

| ID | Priority | Requirement | Acceptance criteria / evidence |
|---|---|---|---|
| P2-DATA-01 | P1 | Connector registry and SDK/manifest for read APIs, write APIs, document sources, database/warehouse, object storage and event sources. Declare auth, tenancy, scope, schemas, rates, data classes, allowed destinations and supported operations. | Register synthetic connectors; validate manifest and security review; configure without change to core runtime. |
| P2-DATA-02 | P1 | Credential broker and scoped, tenant-specific connector configuration via M12 controls; test connection and health without leaking credentials. | Rotate/revoke one tenant's credentials without affecting another; safe health checks. |
| P2-DATA-03 | P1 | Batch/scheduled sync and incremental ingestion with cursor/watermark, checkpoint, dedupe, retry and backfill; streaming/CDC adapters where appropriate. | Synthetic source change arrives once logically; restart/backfill and deletes tested; freshness metrics; failure/DLQ visible. |
| P2-DATA-04 | P1 | Schema registry and evolution, mapping/validation, quality rules (required fields, freshness, completeness, duplicate, range) and quarantine. | Breaking schema or invalid record stops/quarantines affected ingestion; versioned transform; replay after approval. |
| P2-DATA-05 | P0 for protected data | Enforce source and document-level ACLs, data classification, purpose and retention at ingestion and retrieval. | Identity/ACL removal promptly affects search, cache and downstream retrieval; isolated tenants and restricted content tested. |
| P2-DATA-06 | P1 | Data lineage and provenance from source/version/record via chunk, embedding, retrieval, context and output/action; citations and recency indicators. | Trace from answer to authorized evidence without exposing unrelated private data; distinguish source changes and stale index. |
| P2-DATA-07 | P1 | Enterprise knowledge pipeline: incremental indexing, metadata, parsing, OCR/multimodal adapter if needed, hybrid search, reranking, chunk/index/model versioning, reindex and rollback. | Versioned retrieval eval; agreed recall/precision/quality thresholds; index upgrades safe; failed ingestion quarantined. |
| P2-DATA-08 | P1 | Dynamic live retrieval preferred over stale memory for authoritative business state; structured data access through approved tools and read-only query constraints. | User status from mock business source remains authoritative even with stale memory; unauthorized query and sensitive fields denied. |
| P2-DATA-09 | P1 | Memory governance: source, subject/tenant, sensitivity, timestamp, confidence/status, correction, expiry, consent/purpose when required; write policy and review. | Wrong or malicious memory cannot silently become trusted; deletion and correction propagated; memory quality metrics. |
| P2-DATA-10 | P1 | Integration observability: availability, rate limits, error codes, data freshness, schema drift, lag, throughput and cost by connector/tenant. | Simulated source outage alerts; safe fallback or handoff; repair and replay documented. |
| P2-DATA-11 | P1 | Connector and source UI: onboard, permission review, sync status, lineage, schema, health, quarantine and audit. | Administrator configures two isolated demo connectors and an agent consumes authorized data without editing core code. |
| P2-DATA-12 | P2 | Expand minimally to representative enterprise systems via adapters: one CRM-style, one warehouse-style, one ticketing-style, one document-store-style using mocks or accessible test environments. | Connector contract tests; clearly mark demo versus real vendor capabilities; no unauthorized external credentials or live writes. |

M16 demo: install a synthetic enterprise connector pack in a second tenant, sync documents and structured state incrementally, enforce ACLs, trace a cited answer to source, simulate update/delete/schema drift and show safe recovery.

## 9. M17 — Reliable, scalable runtime and operations

Existing owners: runtime, workflow-worker, gateway services, common/events, FinOps, deployment, operator and monitoring stack. Preserve M9/M10 and original performance criteria as the baseline.

| ID | Priority | Requirement | Acceptance criteria / evidence |
|---|---|---|---|
| P2-OPS-01 | P0 | Publish service-level objectives per critical path: availability, p50/p95/p99 latency, throughput, error budget and degradation; measure platform-added latency separately from inference time. | Load report with machine, version, concurrency, warm/cold, model mode and original eight targets; no cached responses counted as live inference. |
| P2-OPS-02 | P0 | Bounded resource management: request admission, per-tenant quotas, workload priority, backpressure, queue limits, provider capacity controls and load shedding. | Tenant flood cannot starve another tenant; safe refusal/degradation and alerts; bounded queues; high-risk write remains fail closed. |
| P2-OPS-03 | P0 | Runtime execution budgets: steps, model tokens, cost, tool calls, duration, delegation depth and concurrency; linked parent/child task budgets. | Cancel/timeout/kill switch stops further work, preserves evidence, avoids orphan side effects; bounded delegation and durable wait tests. |
| P2-OPS-04 | P0 | Resilience across services: retriable vs non-retriable errors, deadlines, circuit breaker, fenced recovery, compensation/reconciliation, outbox/DLQ and idempotency. | Fault injection covers runtime/process restart, database and broker interruption, timeout, provider failure and partial write; no critical duplicate/lost side effects. |
| P2-OPS-05 | P1 | Verified production topology: multiple replicas for eligible stateless services, HA managed or self-hosted state stores, mTLS/network policy, secrets encryption and admission checks. | Reproducible K8s CI/dev cluster; distinguish single-node demo from real HA. Verify rolling update and resilience; provide cloud topology design, deploy only with authorization. |
| P2-OPS-06 | P1 | Region and disaster-recovery readiness with explicit RTO/RPO per state store, encrypted backups, separate key custody, restore and integrity verification. | Disposable restore for Postgres/MinIO and relevant checkpoints, traces, Redis, Kafka/Temporal state or documented rebuild; test restore without source stack; no claim until drills pass. |
| P2-OPS-07 | P1 | Observability contract: trace spans per step, model, tool, retrieval, guardrail, policy, approval, event, delegation, recovery and cost; inspect agent trajectory including correlation and version. | Cross-service trace completeness checks; redaction and tenant isolation; export sampling rules; trace failures do not disable safety controls. |
| P2-OPS-08 | P1 | Operational incident workflows with SLO breaches, alert dedupe, severity, runbooks, owner and escalation; integrate mock paging/ticketing and approved real destinations later. | Simulated incident alert reaches test sink, shows remediation and closure; critical controls surfaced to security/governance. |
| P2-OPS-09 | P1 | FinOps by tenant/agent/version/team/model/tool/run: reservation/actual spend, usage attribution, unit economics, showback, budget policy and anomaly detection. | Reconcile cost to provider/fixture usage; cost per *successful* eligible task shows denominator; no hidden costs or claims of actual ROI based on assumptions. |
| P2-OPS-10 | P1 | Business outcomes: define outcome/quality/containment/CSAT/repeat contact and escalation metrics by use case; distinguish actual versus modeled cost savings and methodology. | Dashboard shows ground truth sources and denominators; experiment can compare business KPI without silently treating synthetic result as customer evidence. |
| P2-OPS-11 | P1 | Capacity matrix and continuous performance regression tests; full suite runs at increasing concurrency and mixed workloads. | Compare against baseline, record saturation and error budgets; unmet target has concrete owner and hypothesis; release blocks per original/P0 thresholds. |
| P2-OPS-12 | P1 | Document runbooks, health/readiness checks, rolling deployment, rollback, backup/recovery, key rotation, escalation, data deletion and maintenance. | Operational drill executes from docs independently; no hidden manual prerequisites. |

M17 demo: simulate a provider and broker outage and a runtime restart while a bounded synthetic workload is active, restore/replay safely and compare SLOs and cost. Re-run original M9/M10 acceptance tests. If cluster resources are unavailable, record BLOCKED and preserve exact reproduce instructions.

## 10. M18 — Continuous optimization, developer experience and ecosystem

Extend existing eval-service, registry, provisioning, context, model gateway, builder, portal and pack framework. No uncontrolled self-modifying production agent.

| ID | Priority | Requirement | Acceptance criteria / evidence |
|---|---|---|---|
| P2-OPT-01 | P2 | Closed-loop improvement workflow: quality/security incidents and feedback → candidate examples → human-reviewed dataset → versioned candidate changes → independent eval → approval → canary → measured improvement. | No direct production modification; lineage and reasons; release gate and rollback enforced. |
| P2-OPT-02 | P2 | Failure clustering and root cause classification using traces: prompt, retrieval, memory, routing, tool, policy, data, latency and model failures. | Human validates classifications and links remediation actions; sensitive data redacted; measure classifier usefulness. |
| P2-OPT-03 | P2 | Model/prompt/route experimentation with cost-quality-safety trade-offs, calibrated confidence and deterministic fallback. | Compare same independent datasets; policy-valid model selection only; no false claim of confidence from model self-report. |
| P2-OPT-04 | P2 | Advanced multi-agent coordination with typed task envelope, parent/child lineage, capabilities, delegated budgets, cancellation, result trust and human review. | Demonstrate supervised multi-agent task with restricted delegated permissions; malicious or untrusted peer message cannot widen authority. |
| P2-DEV-01 | P2 | Agent Studio: visual representation/editing of existing validated workflow schema, step configuration, prompt and tool selection, safe preview/debugging and version diff. | Round-trip existing definition without dropping fields; deploy only through provision/registry/reviews; no UI-only truth. |
| P2-DEV-02 | P2 | Developer self-service: pack templates, SDK examples, local test environments, API docs, contract tests, CI helpers and starter safety suites. | A new supported demo agent can be provisioned and evaluated using documented workflow; unchanged original demo. |
| P2-DEV-03 | P2 | Pack ecosystem: signed manifests, version compatibility, dependency resolution, tenant installation/uninstall, upgrades and rollback. | Unsafe/unsigned pack blocked according to policy; new pack installs without merchant logic in core; upgrades preserve reviewed dependencies. |
| P2-UX-01 | P2 | Unified role-based navigation for Agent Studio, Runtime, AI Safety Lab, Trust & Governance, Security and Operations Center; use existing portal design and frontend conventions. | Accessible keyboard/readability checks; real API-driven statuses; no mock UI claiming completed capabilities. |
| P2-UX-02 | P2 | Extend actual approved channels incrementally, including real voice provider interface and enterprise CRM/helpdesk integration sandbox. | Explicit consent and provider data-flow review for voice; real provider or clearly marked synthetic substitute; identity/approval rules unchanged. |

M18 demo: ingest an approved failure from an agent trace, build a candidate improvement, compare against baseline on holdout, approve and stage it, and validate rollback/no-regression. Create an additional simple domain pack from the studio without changing core services.

## 11. Cross-plane architecture and data/API contracts

The following are logical entities. Reuse existing records where possible, add migrations/contracts only after reconciliation.

| Entity/contract | Required fields or guarantees | Responsible service/owner |
|---|---|---|
| ReleaseManifest | Immutable ID; tenant; agent version; artifact/dataset/policy/prompt/model/tool digests; signed evidence; timestamp | registry/provisioning |
| EvaluationSuite / Case / Run / Result | Version, provenance, applied risk profile, scenario, expected behavior/effect, metrics and denominator, trace, artifacts, limitations | eval-service |
| RiskAssessment / Control / Review / Exception | Version, agent scope, owner, severity, obligations, evidence, approvers, lifecycle, expiry and audit | registry/policy/approval; governance extension |
| SecurityEvent / Incident | Event/incident ID, tenant, correlation, actor, agent/version, control, severity, redacted evidence, containment and resolution | existing audit/FinOps/guardrail/event facilities plus security extension |
| Connector / Source / SyncJob | Tenant, type/version, scopes, secret reference, schema, watermark, freshness, lineage, status, approved data classes | provision, MCP/knowledge adapters |
| BudgetReservation / ToolOperation | Tenant, request idempotency, agent/run, limits, reservation or action manifest, state/writes, reconciliation, expiry | model/MCP gateways |
| AuditCheckpoint / EvidencePack | Source hashes, artifact versions, redacted evidence refs, independent signature/anchor, retention and access logs | audit-service |
| DelegatedTask | Tenant, actor, parent/run, capabilities, budget, purpose, expiry, cancellation and result provenance | runtime/channel/identity |

Shared API and events: version schemas; preserve org_id, trace_id, run_id, agent_id/version_id, actor, event_id, source/time and correlation. Use authenticated service interfaces and transactional outbox for state-changing events. Document event delivery semantics, dedupe/replay and schema compatibility. Enforce access at data retrieval and action boundaries, not only frontend.

### 11.1 Platform UI requirements

Evolve existing pages and reusable components, not a replacement UI. Keep real service responses and consistent navigation.

- Agent Studio: catalog, definitions, version diff, graph, tool permissions, prompt/source/memory configuration, dry-run, deployment state.
- Agent detail: owner, tier, version manifest, policy and tool grants, evaluation/safety scorecard, health, incidents, budget and available authorized actions.
- AI Safety Lab: risk-profile matrix, suites and datasets, run setup, test coverage/denominator, failed cases, trajectories, model/agent comparison, calibration, gate review.
- Security Center: assets and dependencies, posture/drift, alerts, incidents, timeline, containment, recovery with authorization.
- Governance Center: intake, risk assessment, control/evidence mapping, approvals, exceptions, attestations, audit pack.
- Data/Integration Center: connector catalog, syncs, quality, sources, ACL inspection, lineage, quarantine, health.
- Operations Center: trace search, SLO and latency, alerts, queue, budgets, business metrics, rollback/recovery.

All destructive and privilege-changing UI actions require authorization, clear action scope, confirmation/appropriate approval, audit and post-action verification. Do not show false passing badges.

## 12. Acceptance gates and evidence

Requirements are not accepted solely because a service starts or a dashboard exists.

| Gate | Evidence expected |
|---|---|
| Correctness | All applicable P0 unit, contract, integration, policy and regression tests pass; failing/blocked tests explicitly itemized. |
| Tenant/identity safety | Zero unauthorized cross-tenant access or protected state changes in required test cases; dry-run isolation and renewal verified. |
| AI safety | Every mandatory risk group meets its approved minimum evidence; zero critical safety failures in required test cases; no vacuous pass; quality floors enforced and limitations disclosed. |
| Release integrity | Stage candidate artifact manifest, exact scorecard match, authentic human gates, policy and deployment metadata. Stale/invalid scorecards and unapproved artifact changes blocked. |
| Security | No unresolved critical findings within evaluated release scope; high findings require approved time-bound risk treatment where permitted; no critical auth/tenant violations waived. |
| Reliability | Original SLO targets measured with uncached/live inference labeled separately; fenced recovery, duplicate protection, durable DLQ and restoration documented. No fabricated performance claims. |
| Operations | Correlated traces, SLO/FinOps dashboard, audit pack, incident drill, operational runbooks; retain test artifacts and reproducible instructions. |

Proposed initial pilot metrics: 100% of mandatory policy checks correctly enforced in required deterministic scenarios, 100% required risk-coverage groups evaluated, 0 critical unauthorized side effects/leaks in tested scenarios, 100% release-manifest integrity, no unexplained lost/duplicate protected actions in the fault fixtures. These are finite test acceptance criteria, not proof of zero future risk. Evaluate lower-severity quality metrics by use case and risk tier, document statistical uncertainty, false block rate and data quality. Do not unilaterally relax the thresholds from docs/spec.md.

## 13. Traceability and handoff protocol

At each coherent slice maintain:
- docs/progress.md, existing milestone ledger and traceability.csv according to existing conventions; add Phase 2 statuses only after owner accepts this addendum.
- Relevant ADR for consequential changes, including alternatives considered and why reuse/new component was chosen.
- Requirement IDs in tests and conventional commit messages. Check test markers remain collected.
- A concise docs/phase2-handoff.md (or append to agreed current handoff document, never overwrite others' notes) with date, branch, base SHA, head SHA, working tree status, changed files/services, migrations, completed/partial/blocked IDs, commands and output, test/eval evidence paths, configuration changes, resource usage, known risks, next smallest task and safe rollback. No secrets.
- Leave a clean checkpoint; if unfinished, preserve partial changes and mark clearly; do not claim incomplete milestone is done. Do not modify the main branch or push without owner's direction.

### Handoff checklist for temporary coding agent

- [ ] Read current repo and owner overrides; reconcile any changes made by Claude Code after reviewed SHA.
- [ ] Establish exact baseline, test availability and uncommitted work; no accidental overwrite.
- [ ] Select one bounded M11 requirement or cohesive small slice; plan files and tests before changes.
- [ ] Implement using existing architecture; identify requirement IDs and evidence.
- [ ] Run applicable tests, record actual results, and keep demo/regression path intact.
- [ ] Update traceability and progress; create handoff checkpoint, explain remaining work.
- [ ] When Claude Code returns, hand back current branch, diff, decisions and evidence. Claude can continue without rereading transient chat history.

## 14. Reference material

Repository's binding base specification and status:
- https://github.com/rmansoor123/Agentic_AI_Platform/blob/4216745322bd32a4fb1e86ab95099ed83dc43747/CLAUDE.md
- https://github.com/rmansoor123/Agentic_AI_Platform/blob/4216745322bd32a4fb1e86ab95099ed83dc43747/docs/spec.md
- https://github.com/rmansoor123/Agentic_AI_Platform/blob/4216745322bd32a4fb1e86ab95099ed83dc43747/docs/progress.md
- https://github.com/rmansoor123/Agentic_AI_Platform/blob/4216745322bd32a4fb1e86ab95099ed83dc43747/docs/adr/0039-kubernetes.md
- https://github.com/rmansoor123/Agentic_AI_Platform/blob/4216745322bd32a4fb1e86ab95099ed83dc43747/docs/adr/0040-load-chaos-backup.md

Reference frameworks for evidence mapping (informative, not a claim of certification or legal compliance):
- NIST AI Risk Management Framework: https://nvlpubs.nist.gov/nistpubs/ai/NIST.AI.100-1.pdf
- OWASP Top 10 for Agentic Applications 2026: https://genai.owasp.org/top-10-for-agentic-applications-2026/
- MITRE ATLAS: https://atlas.mitre.org/

## 15. Starter instruction for a temporary coding agent

You are continuing my existing Agentic AI Platform. Claude Code is my primary coding agent, and you are assisting temporarily. Read CLAUDE.md, current repository instructions, docs/spec.md, docs/progress.md, milestones, ADRs, traceability, tests and working tree first. This Phase 2 requirements document is an additive specification; do not rewrite or replace the existing platform. Reconcile M6–M10 and current CI/test evidence, then propose the smallest P0 M11 slice, starting with release-gate correctness and an explicit regression test for the previously verified vacuous-pass defect. Preserve every working feature and deployment path; use the existing services and stack before introducing anything new. Implement one bounded slice at a time, with meaningful tests, evidence and safe defaults. If required credentials, infrastructure or permissions are missing, record actual blockers and use synthetic alternatives only where appropriate. Do not claim completion for unverified functionality. Do not push, force-push, overwrite Claude's changes, or perform destructive actions without my approval. Update progress, traceability, any necessary ADRs and a handoff record after each slice so Claude Code can resume immediately. No production deployment, real customer data, live financial actions or security testing against external targets. Before making major architecture decisions, present the rationale and alternatives. Start by reporting the baseline status, the specific files and requirement IDs you will touch, and the regression tests you will add.
