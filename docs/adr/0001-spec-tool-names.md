# ADR-0001: Tool names use the merchant-* prefix

Status: accepted, 2026-12-25

## Context

Section 7 named tools clover-*, while the API contracts (6.1), pack (14.2) and Rego examples used merchant-*. The agent's grants would not have resolved.

## Decision

Use merchant-* everywhere. The channel id clover_device is unchanged because it is part of the binding envelope contract.
