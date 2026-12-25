# ADR-0011: A trc_ ID is the OpenTelemetry trace ID

Status: accepted, 2026-12-25

## Context

A run can pause for a confirmation and resume in a later request, but should be one trace.

## Decision

The ULID is 128 bits, the size of a trace ID, so it is used directly.
