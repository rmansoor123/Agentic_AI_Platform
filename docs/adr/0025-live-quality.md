# ADR-0025: Experiments, daily grades and nightly jobs

Status: accepted, 2026-12-25

## Decision

- eval-service checks each canary every 10 seconds from the recorded conversations and takes it out of service on a miss:
  95% latency over target, more than 10% errors, or more than 10% of answers corrected by a safety rule. It needs five
  conversations first. It does not depend on Prometheus, so a broken monitor cannot keep a bad version in service.
- A canary or A/B test needs passed evals, like any release. A person promotes; the platform only ever rolls back.
- A shadow run replays the opening messages of recent conversations through both versions in the sandbox. The sandbox has
  its own made-up shop, so it compares behavior, not the exact answer the merchant would have got.
- Every night 5% of real conversations are graded, at least five per agent on a quiet day. A drop of 3 points against the
  week before raises an alert. The grader is the same uncalibrated judge as in the release gate, so the trend means more
  than the level.
- Complaints are grouped by meaning into proposed test cases. The owner accepts one and adds the right answer, because
  the platform cannot know it.
- Temporal starts the nightly jobs and makes up for missed ones. The export holds no message text or user.
- finops-service cannot delete rows. It calls one database function that knows which kinds may go and refuses to touch
  the last day. Audited records are not among them.

## Consequence

The export uses the storage account that Langfuse also uses. Separate accounts come with the hardening milestone (M9).
