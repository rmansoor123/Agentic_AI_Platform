# ADR-0010: Prompts live in our own registry, not Langfuse

Status: accepted, 2026-12-25

## Context

Definitions pin versions such as support-deposit@14.1. Langfuse versions are whole numbers it assigns itself.

## Decision

context-service owns an immutable (name, version) table. Langfuse is used for traces.
