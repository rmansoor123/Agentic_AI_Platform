# ADR-0027: How agent definitions are checked

Status: accepted, 2026-12-26

## Decision

- The shape lives in one place, `libs/schemas/definition.py`. The JSON Schema for editors is generated from it, so the two
  cannot disagree. Types are strict: services read the stored document itself, so "8" is not accepted for 8.
- Safety rules live in `policies/platform/definitions.rego` and run in the same policy engine as every other decision, so
  they take effect without a release. The rule set is called `deny`, which conftest also understands. CI therefore needs
  no second copy.
- `POST /v1/definitions:validate` also looks up every prompt, tool, collection, dataset and model that is named. If one of
  those lists cannot be read, there is no verdict.
- All problems are returned at once, each with its field and line. YAML aliases and repeated fields are refused.
- Two sample definitions in the spec (sales-copilot, onboarding-risk) have a `tone` with an unquoted comma, which YAML reads
  as an extra field. The packs use the quoted form.
- The platform's own helpers (eval-judge, eval-customer, eval-benchmark) are identities for metering, not agents people
  talk to. They have no graph, memory or channels, and are not checked against this schema.
