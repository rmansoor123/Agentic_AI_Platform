# ADR-0015: Memory is built on pgvector directly, without Mem0

Status: accepted, 2026-12-25. Departs from the stack table in spec section 3.

## Context

The spec names Mem0 behind the memory-service API. Mem0 calls models and writes to its store by itself. That goes around
three binding rules: model calls go through model-gateway, tenant data goes through the shared data layer with
row-level security, and sensitive facts are blocked before any write.

## Decision

memory-service implements extraction, consolidation and ranking itself, behind the API in the spec. Callers would not
notice a later change of engine.
