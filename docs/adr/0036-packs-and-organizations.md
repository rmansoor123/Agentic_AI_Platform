# ADR-0036: Packs, organizations and regions

Status: accepted (M8)

- **One manifest per pack** (`packs/<name>/manifest.yaml`) names everything in the folder; `libs/schemas/pack.py` compares the
  two in both directions. `packs/platform` is the base every organization needs: search, sandbox and the agents that grade.
- **provisioning-service installs.** It uses the same public APIs, reviews and evals as a person would. Where a security
  reviewer or the evals must decide it stops and says so, and calling it again continues. No shortcut exists for packs.
- **Upgrade** compares each agent with the version in service, so only changed agents get a new version. An older pack never
  replaces a newer one. Documents that a new version no longer has are kept and must be removed by hand.
- **Uninstall switches off, it does not delete.** Retiring an agent is final, which is wrong for a reversible action, so the
  installer uses the emergency switches and remembers which ones it set. A switch that a person set stays set.
- **No industry in the core** (PACK-F03). `scripts/neutral.py` takes the forbidden words from the manifests and fails `make lint`.
  Exempt: `merchant_dashboard`, `clover_device` and `max_per_merchant_per_day`, which the specification itself defines.
- **An organization's own rules** (`PATCH /v1/organization`) can only be stricter: forbidden tools, extra confirmations, a
  total budget. policy-service adds them to every decision, so no caller can leave them out.
- **Region.** A model must be allowed in the region of the agent, the organization and the customer. The database tags stored
  rows itself. On this single machine the tag is a promise for later: one database holds both regions. Real separation needs
  a database per region, chosen by this tag.
- **Leaving.** `POST /v1/organization-keys:destroy` ends every key of an organization at once and blocks new ones.
- Search results have the class `by_collection`: search already returned only collections the agent may read, so filtering
  its text a second time only hid answers from new agents.
