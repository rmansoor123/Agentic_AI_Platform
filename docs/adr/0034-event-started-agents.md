# ADR-0034: agents that an event, a schedule or another agent starts

**Decision.** Each business event starts one durable Temporal workflow named after it, so an event delivered twice starts nothing twice and "one hour
before the meeting" survives restarts. Nobody is signed in then. identity-service gives the agent a token only if the definition in service, which its reviewers saw,
names that event or a schedule, and only for a person and merchant that belong together. Schedules follow the definitions within a minute and run for
the accountable person.

An agent can hand a task to another agent. The second gets a token for tools that both have, and cannot hand the task on.

**Applicant data** (`restricted_pii`) is cleared only for the model on our own machine. The spec asks for a large model in onboarding-risk; ours is small, so the
recommendation and reason codes come from rules, and the model only writes the memo. Large volumes need two different underwriters.
