# ADR-0007: Host ports live in 18000-18999

Status: accepted, 2026-12-25

## Context

The machine runs other stacks that hold the default ports.

## Decision

Publish only on 127.0.0.1 in 18000-18999. Containers keep their default ports on the internal network.
