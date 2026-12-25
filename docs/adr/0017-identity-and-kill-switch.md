# ADR-0017: Agent identities, one-tool tokens and the kill switch

Status: accepted, 2026-12-25

## Decision

- Every agent version has a row in `agent_identities`. All agents run inside agent-runtime, so a separate secret per
  agent would sit in the same process and protect nothing. The identity is therefore a record that identity-service
  checks when it issues a token and registry-service checks on every call.
- Each service has its own key, and `SERVICES` in identity-service lists what each key may do.
- mcp-gateway trades the agent's token for one that lives 60 seconds and names one tool. No other endpoint accepts it.
- Revocation is permanent. The kill switch can be undone. Both take effect on the next call, because gateways ask the
  registry every time and cache nothing. `registry.changes` is for observers; enforcement does not depend on it.
- When the newest version is switched off, the previous usable one takes over.

## Consequence

registry-service is needed for every call. If it is down, agents stop. That is the safe direction.
