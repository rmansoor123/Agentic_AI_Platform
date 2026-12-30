# CLAUDE.md: working rules for the agent platform build

@AGENTS.md

Several coding agents work on this project. `AGENTS.md` (above) says how they take over from each other; `docs/handoff.md`
says where the work stands. The rules below apply to all of them.

## Source of truth
- docs/spec.md is the specification. Requirement IDs (e.g. TOOL-F07) are binding.
- Design rationale lives in the reference playbook; do not re-decide settled choices.
- If the spec is ambiguous or conflicts with reality, choose the simplest option consistent with
  the design principles (section 1), record it as an ADR in docs/adr/, and continue.

## How to work
- Build milestones in order: M0, M1 (thin slice), then M2..M10.
- M1 must produce a working end-to-end demo across all planes before any layer is deepened.
- At the end of each milestone:
  1. Run all tests and evals for that milestone; fix until P0 acceptance criteria pass.
  2. Run the milestone demo on a fresh stack (make down && make up && make seed && make demo-mN).
  3. Update docs/progress.md: requirements done (by ID), demo steps and results, known gaps,
     next milestone plan.
  4. Continue immediately to the next milestone. Stop and ask only if blocked by missing
     credentials, a destructive action, or a spec conflict you cannot resolve with an ADR.
- Work in small, reviewable commits with conventional commit messages referencing requirement IDs.
- Keep the demo running at all times; never leave main broken.

## Engineering rules
- Every entity and request carries org_id; use the shared data-access layer.
- All tools go through mcp-gateway; all model calls through model-gateway; all agents through the SDK.
- Emit OpenTelemetry spans for every model call, tool call, retrieval, guardrail check and step.
- Never use real customer data; use the merchant pack's synthetic data only.
- Secrets come from environment variables; never commit secrets.
- Keep model spend low during development: default to small models and cached eval runs;
  respect GW budgets; set a dev budget cap.
- Write tests with the code: unit, contract, and an integration test per flow.
- Prefer boring, well-documented components; follow the stack in section 3.

## Owner overrides (these win over the rules above)
- 2026-12-26: the owner approved M6 to M10 in one go and reviews after M10. Do not stop between milestones.

## Shared machine
- Other projects run on this machine. Only stop containers and processes this project started.
- This project's host ports are in the 18000-18999 range (ADR-0007); never publish default ports.
