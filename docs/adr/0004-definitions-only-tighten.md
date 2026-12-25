# ADR-0004: Agent definitions may tighten tool policy, never loosen it

Status: accepted, 2026-12-25

## Context

restart_device is T2 (allowed by policy) but is listed in the support agent's hitl.confirm.

## Decision

hitl.confirm is passed to policy as context.require_confirm. The strictest outcome wins: deny, approve, confirm, allow.
