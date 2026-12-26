# ADR-0032: agents without code run a list of steps

**Decision.** A definition may hold `pattern.flow`: a list of steps of eight types (agentic, tool, parallel_tools, policy, approval, wait, notify,
answer). One engine in the SDK (`platform_sdk/steps.py`) runs every such agent, whether written by hand, made from a template or in the no-code
builder. The templates support, copilot and research have a usual flow; workflow and monitor must list theirs. A pack can still bring a graph module.

**Why.** Four sample agents, five templates and a builder would otherwise be many graphs with the same safety rules written again. Now limits,
confirmations, guardrails and records exist once. The spec's samples use `steps` in a looser form, so ours is called `flow`.

**Consequences.** Placeholders such as `{application.website}` move facts between steps; a missing fact stays empty and is never invented. The check on
figures in answers takes facts from tool results and rules only, never from text the model wrote. Rules that must always hold (discount limit,
underwriting outcome, submission only after a yes) are steps the model cannot skip or change.
