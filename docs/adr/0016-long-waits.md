# ADR-0016: The user is answered first, then the run waits

Status: accepted, 2026-12-25

## Context

A held deposit can take hours to resolve (ORCH-F04). The merchant should not wait for that, and the event that ends the
wait comes from another system.

## Decision

The run delivers its answer, then stays open. Temporal holds the wait and the deadline; Postgres holds the run. When the
event arrives, the agent reads the live deposit status again and only then sends a text, so an early or forged event
cannot announce money that was not released. The deadline comes from `hitl.approve` in the agent definition.

## Update, 2026-12-25

Several runs can wait for the same event, for example three chats about one held deposit. They join one Temporal workflow,
named after the event, and all of them are woken. The first one sets the deadline. The core system returns the case that is
already open, and a notification with a subject is sent once per user, so the merchant still gets one case number and one text.
