# ADR-0009: Ollama classifies, OpenAI uses tools

Status: accepted, 2026-12-25

## Context

The owner asked whether local models could replace OpenAI. On the 20 starter cases: mix 20/20 (twice), OpenAI only 19/20, Ollama only 15/20 with 95.6% valid tool arguments against a 98% gate.

## Decision

qwen2.5:7b serves the small tier (routing); gpt-4o-mini serves the mid tier (tool use). Changing this is a catalog and definition edit. `make eval AGENTS="merchant-support merchant-support-ollama"` repeats the comparison.
