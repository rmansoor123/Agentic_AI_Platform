# ADR-0013: MiniLM cross-encoder as the local reranker

Status: accepted, 2026-12-25

## Context

The spec's default is a local BGE reranker. It is a much larger model and likely too slow on a laptop CPU for the
300 ms search target. That has not been measured here.

## Decision

Use ms-marco-MiniLM-L-6-v2 (ONNX), baked into the image. `RERANK_MODEL` switches it. KNOW-F11 (M4) measures retrieval
quality and can overturn this.
