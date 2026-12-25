# ADR-0013: MiniLM cross-encoder as the local reranker

Status: accepted, 2026-12-25

## Context

The spec's default is a local BGE reranker. It is a much larger model and likely too slow on a laptop CPU for the
300 ms search target. That has not been measured here.

## Decision

Use ms-marco-MiniLM-L-6-v2 (ONNX), baked into the image. It runs directly on onnxruntime; the fastembed wrapper
was dropped because it pulled in an image library with an unfixed vulnerability (CVE-2026-137940). KNOW-F11 (M4) measures retrieval
quality and can overturn this.
