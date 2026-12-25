# ADR-0008: One Python image; containers join the stack when first needed

Status: accepted, 2026-12-25

## Context

INFRA-F01 (M0) asks for the whole stack in Compose, but most services have no requirement until later
milestones, and laptop memory is shared with other projects.

## Decision

- All Python services share one lockfile and one image; Compose selects the app. Service boundaries
  stay real: separate processes, credentials and APIs.
- A container joins docker-compose.yml in the milestone that first uses it: OPA, LiteLLM and Langfuse
  in M1; Redpanda, Temporal and MinIO in M2 (or earlier if Langfuse needs them).
