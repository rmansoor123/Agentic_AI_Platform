# ADR-0012: What M1 leaves for later

Status: accepted, 2026-12-25

## Context

The thin slice needs every plane, not every service.

## Decision

Sessions live in channel-gateway until session-service (M2). Branches run in turn until ORCH-F06 (M2). Answers are screened in full and then streamed. The merge step joins text rather than calling a model, so approved deposit wording cannot change.
