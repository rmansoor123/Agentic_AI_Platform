# ADR-0026: Portfolio rules, answer cache, cascade and shared ways of working

Status: accepted, 2026-12-25

## Decision

- The portfolio's advice comes from fixed rules in `finops_service/portfolio.py`, not from a model, and always gives its
  reason. Below 20 conversations a month it says it is too early. What a solved case is worth is an assumption, kept in
  the pack's `portfolio.yaml` and named as an estimate on the page.
- Cache and cascade are settings of a step in the registered agent definition. A request cannot turn them on.
- A question may use the cache only if nothing in the whole prompt looks personal: no ID, long number, masked value,
  history, tool, or words like "my". A similar question matches at 0.93 or closer, and only with the same numbers.
  Entries live one hour and never cross an organization or an agent.
- With a cascade, the cheap model answers first and states its confidence. Below the limit, or without a usable number,
  the better tier answers.
- merchant-support uses neither. Its prompts always hold the merchant's context, and its router is already local and free.
- A procedural memory for a whole agent or organization waits until a second administrator approves it.

## Consequence

The cache helps future agents with general questions. For the current agent it saves nothing, and it should not.
