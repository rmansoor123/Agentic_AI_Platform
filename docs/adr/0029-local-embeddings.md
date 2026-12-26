# ADR-0029: Search and memory use a local embedding model

Status: accepted, 2026-12-26. Asked for by the owner.

## Context

Embeddings came from OpenAI. When the account ran out of credits, article search, memory and a fresh install stopped
completely, while chat still had a local fallback.

## Decision

- all-MiniLM-L6-v2 (ONNX, 384 numbers), baked into the image like the reranker and pinned by checksum. It runs inside
  model-gateway, so masking, metering, tracing and the off switch stay as they were. Text no longer leaves the machine.
- Vectors of two models cannot be compared. The migration drops the old ones, and scripts/migrate.py makes new ones from
  the stored text in the same step. It runs outside model-gateway, masks the same way, and calls no provider.
- The limits for "the same" were measured again on labelled pairs: reuse of an answer stays at 0.93, related memories go
  from 0.45 to 0.35, complaints about the same thing from 0.60 to 0.45.
- The model reads 256 tokens per text. Longer sections are found by their beginning and by keyword search.
