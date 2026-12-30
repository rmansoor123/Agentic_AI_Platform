# Handoff: where the work stands

Rules: `AGENTS.md`. Results per milestone: `docs/progress.md`. Keep this file short and true; replace, do not append.

**Updated:** 2026-12-29 by Claude Code. **Branch:** `docs/agent-handoff`, from `main` at `4216745`.

## In one paragraph
M0 to M5 are done. M6 to M8 are built, with final checks open. M9 and M10 are partly built. The platform runs on the owner's
Mac and can be tried at http://localhost:18000/demo/home.html. The owner is reviewing it. Nobody is changing code right now.

## Next step
Waiting for the owner's approval of this order:
1. Fix the confirmed defects below, each with a test that fails first. Start with the release check (defect 1).
2. Make GitHub's checks finish: its machine ran out of disk space in `make ci`.
3. Finish M9 and M10 (list below).
4. Then Phase 2, if the owner accepts it.

`Agentic_AI_Platform_Phase_2_Requirements.md` is a **proposal** with 102 items (M11 to M18), brought in by the owner on
2026-12-27 from work with Codex. It is not approved. Its status claims were written from the code at `4216745`.

## Confirmed defects (read in the code on 2026-12-29; number 1 also reproduced)
1. **The release check passes an agent that solves nothing.** `share(0, 0)` and `f1([])` return 1.0 in
   `services/eval-service/eval_service/scoring.py`, and `task_success` is only a soft limit in every agent definition and is
   missing from `FLOORS` in `gate.py`. 20 failed cases with no tool calls give "pass" at L1, and at L3 once the attack suite
   is met. Only a comparison with a version in service would catch it. (P2-EVAL-01)
2. **A test run loses its "test only" mark after a crash.** `/v1/token:renew` in identity-service builds the token without
   `runs.dry_run`, so a continued eval could reach the normal tools. Not seen in practice. (P2-PRIV-01)
3. **Daily tool limits and budgets are checked, then counted later.** Simultaneous calls can exceed them: `calls_today` in
   mcp-gateway, `enforce_limits` in model-gateway. (P2-TOOL-02, P2-FIN-01)
4. **An event that fails four times is skipped** with only a log line: `libs/common/events.py`. (P2-RUNTIME-02)
5. **Repeat protection for writes lasts 24 hours, in Redis only:** `mcp_gateway/idempotency.py`. (P2-TOOL-01)
6. **A lease has no owner:** `keep_lease` in agent-runtime extends a run without checking who holds it. The answer itself is
   delivered once; whether two runtimes can overlap has not been tested. (P2-RUNTIME-01)

## Open work in M6 to M10
- **Speed:** all 8 targets missed (`make load`). Known so far: guardrail checks take 4.8 s at p95 (Presidio and the attack
  detector on 2 threads, `engine.py` has 8 workers), and search with ranking 1.4 s. The ranking model was already limited to
  2 threads and agent-runtime raised to 768 MB. Other projects also load this Mac; measure when it is quiet.
- **Never run:** `make chaos`, `make chaos-restarts`, `make k8s-up`, `make k8s-check`, `make demo-tour`, `make restore`.
- **Repeat alone, when quiet:** `make test-files FILES=gate`, `make demo-m7`, then one full `make integration`.
- **Not run:** attack suites of onboarding-risk and chargeback-monitor; `make scan-image` on the latest image.
- **Documents:** README commands, architecture document, test markers for CHAN-F11 and OPS-F05, `docs/milestones-done.txt`.

## Tests that fail without OpenAI credits (9, expected)
`test_models` capability and cost; `test_search_and_models` benchmark; `test_portfolio_routing` cascade; `test_trust` switch
off tool and model; `test_judges` (3); `test_live_quality` (2). OpenAI answers 429; chat falls back to local qwen2.5:7b.

## How to run and test
| Need | Command |
| --- | --- |
| Start the demo and load its data | `make up seed` |
| Fast checks | `make lint`, `make unit policy` (260 unit and 49 policy tests) |
| A separate test copy on ports 181xx | `make gate-stack`; remove it with `make gate-down` |
| Some integration tests on it | `make test-files FILES="bakery tools"` |
| Everything | `make integration` (removes its test copy at the end) |
| After editing compose, `deploy/` or `policies/` | `make chart` |

- **Memory:** Docker has 18 GB. Run the demo or the test copy, not both: `make down` keeps the data. Kubernetes needs 14 GB.
- **Test order:** bakery, decisions, injection, portal, recovery, sample_agents and tools share data; never run them side by
  side. Run developer_tools alone. The local model answers two requests at a time, so parallel evals cause timeouts.
- **Red team:** detector timeouts are reported as "corrected by pii". Check the computer's load before believing them.
- **Versions never change:** editing a prompt, agent or dataset under the same version needs a fresh stack.
- **Environment:** `.env`, Ollama with `qwen2.5:7b` and Docker exist only on the owner's Mac. A cloud agent can edit, lint and
  run unit tests; it must write "integration tests not run" in the log below.

## Traps in the code
- Every table needs `org_id`, row-level security and rights in `deploy/db-access.yaml`.
- Never call another audited service inside an open transaction that has already written an audit entry.
- A new service or pack must be added to Dockerfile, `pyproject.toml`, Makefile and `docker-compose.yml`.
- The pages in `apps/demo-channels` are built into the image: `docker compose build migrate`, then recreate channel-gateway.

## Permissions given by the owner
- Finish M6 to M10 without stopping between milestones (2026-12-26). The owner's review has since started.
- Private GitHub repository `rmansoor123/Agentic_AI_Platform`; everything pushed on 2026-12-26 at the owner's request.
- **Not given:** merging to `main`, making the repository public, adding the playbook, connecting this Mac as a GitHub runner.

## Questions for the owner
1. Is the order under "Next step" right?
2. Is the Phase 2 document the direction after M10?
3. May agents push their own branches without asking each time?
4. OpenAI credits, or a local judge for the graded tests?

## Log (newest first, one line each)
- 2026-12-29, Claude Code: checked the Phase 2 document against the code, wrote these handoff files. No product code changed.
- 2026-12-27, Codex: Phase 2 requirements document. No code changed.
- 2026-12-26, Claude Code: M9 and M10 work, architecture page, first push to GitHub.
