# ADR-0028: Reviews by risk tier and the status of an agent

Status: accepted, 2026-12-26

## Decision

- Reviewers by tier: L0 and L1 none (recorded as approved by policy), L2 security, L3 security and privacy, L4 security,
  privacy and risk. The spec fixes L1 and L3; L2 and L4 are our reading of "3+ needs reviewers".
- registry-service enforces it wherever a version could get customers. A recorded reason can still replace the evals, but
  never a review. Taking traffic away (0%) always works.
- The tier that counts is the highest of: what the version declares, what the agent in service has, and L2 if the version
  holds a T3 or T4 tool. Otherwise a change of one word would skip the review.
- One person speaks for one role per version, and never about a version they made. Decisions are added, never changed; the
  last one of each role counts. Approval with conditions counts as approval, and the conditions stay visible.
- Versions already in service got one entry that says nobody reviewed them, so rolling back to them stays possible.
- Status goes draft, pilot, production, retired. First customers make a draft a pilot. Production needs a version in
  service that is approved and passed its evals. Retired is final: grants and identities are revoked, and the name is
  not reused.
- The agent card is made from the definition each time, so it cannot go out of date.

## Consequence

The seed approves the demo agents in the reviewers' names and says in every entry that a script did it, not a person.
