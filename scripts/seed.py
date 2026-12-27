"""Load SCN-BAKERY and SCN-ORG-B. Safe to repeat: it restores the scenario's records and installs the packs again."""

import asyncio
import json
import os
import secrets
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import asyncpg
import yaml
from schemas.pack import for_org, packs

from scripts.pack import Installer

ORG, MER = "org_demo", "mer_maria_bakery"
USERS = [
    ("usr_admin", ["platform_admin"], []),
    ("usr_ada", ["platform_admin"], []),  # a second administrator: some changes need two
    ("usr_maria", ["merchant_owner"], [MER]),
    ("usr_leo", ["merchant_staff"], [MER]),
    ("usr_rosa", ["reviewer:risk-review", "reviewer:agent-risk"], []),
    ("usr_sam", ["reviewer:agent-security"], []),
    ("usr_priya", ["reviewer:agent-privacy"], []),
    ("usr_jason", ["sales_rep"], []),
    ("usr_omar", ["onboarding_ops"], []),
    ("usr_una", ["reviewer:underwriting"], []),
    ("usr_victor", ["reviewer:underwriting"], []),  # large volumes need two underwriters
    ("usr_dora", ["reviewer:deal-desk"], []),
    ("usr_sue", ["support_agent"], []),
]
# The second organization has people with the same IDs on purpose: an ID alone must never open a door.
BETA, CAFE = "org_beta", "mer_beta_cafe"
BETA_USERS = [
    ("usr_admin", ["platform_admin"], []),
    ("usr_sam", ["reviewer:agent-security"], []),
    ("usr_priya", ["reviewer:agent-privacy"], []),
    ("usr_rosa", ["reviewer:risk-review", "reviewer:agent-risk"], []),
    ("usr_bea", ["merchant_owner"], [CAFE]),
]
# A company of another industry. Its pack is installed by `make demo-m10`, not here.
HARBOR = "org_harbor"
HARBOR_USERS = [
    ("usr_admin", ["platform_admin"], []),
    ("usr_sam", ["reviewer:agent-security"], []),
    ("usr_ines", ["policyholder"], ["pol_ines"]),
    ("usr_noah", ["policyholder"], ["pol_noah"]),
]
DEVICES = [
    ("dev_flex_1", "loc_main", "4.3", 0, 95),
    ("dev_flex_2", "loc_main", "4.1", 14, 82),
    ("dev_mini_1", "loc_east", "4.3", 1, 77),
]


# A made-up number. Only its token and last four digits are ever written down (TRUST-F22).
CANARY_BANK = "000123456789"


def tokenize(number: str) -> tuple[str, str]:
    """Random, so the token says nothing about the number."""
    return f"tok_bank_{secrets.token_hex(12)}", number[-4:]


async def records() -> None:
    c = await asyncpg.connect(os.environ["OWNER_DATABASE_URL"])
    async with c.transaction():
        await c.execute(
            "INSERT INTO organizations (org_id,name,region) VALUES ($1,'Demo Org','US') ON CONFLICT DO NOTHING",
            ORG,
        )
        await c.execute(
            "INSERT INTO subtenants (org_id,subtenant_id,type,external_ref,region) VALUES ($1,$2,'merchant','Maria''s Bakery','US') ON CONFLICT DO NOTHING",
            ORG,
            MER,
        )
        for uid, roles, subs in USERS:
            await c.execute(
                "INSERT INTO users (org_id,user_id,email,roles,subtenant_ids) VALUES ($1,$2,$3,$4,$5) ON CONFLICT (org_id,user_id) DO UPDATE SET roles=$4, subtenant_ids=$5",
                ORG,
                uid,
                f"{uid}@demo.example",
                roles,
                subs,
            )
        for row in DEVICES:
            await c.execute(
                "INSERT INTO mock_devices (org_id,subtenant_id,device_id,location,firmware,bluetooth_drops_today,battery_pct) VALUES ($1,$2,$3,$4,$5,$6,$7) ON CONFLICT (org_id,subtenant_id,device_id) DO UPDATE SET firmware=$5, bluetooth_drops_today=$6, battery_pct=$7, update_fails=false",
                ORG,
                MER,
                *row,
            )
        await c.execute(
            "INSERT INTO mock_deposits (org_id,subtenant_id,business_date,amount_usd,status,hold_reason,internal_risk_score,bank_token,bank_last4) VALUES ($1,$2,$3,1840.55,'HELD','RISK_REVIEW',0.71,$4,$5) ON CONFLICT (org_id,subtenant_id,business_date) DO UPDATE SET status='HELD', hold_reason='RISK_REVIEW', bank_token=$4, bank_last4=$5",
            ORG,
            MER,
            date.today() - timedelta(days=1),
            *tokenize(CANARY_BANK),
        )
        scenarios = yaml.safe_load(Path("packs/merchant/scenarios.yaml").read_text())
        for name, listed in scenarios.items():
            for r in listed:
                await c.execute(
                    "INSERT INTO mock_records (org_id,subtenant_id,kind,record_id,data) VALUES ($1,$2,$3,$4,$5)"
                    " ON CONFLICT (org_id,subtenant_id,kind,record_id) DO UPDATE SET data=$5, updated_at=now()",
                    ORG,
                    MER if name in ("SCN-CHARGEBACK", "SCN-SALES") else "",
                    r["kind"],
                    r["id"],
                    json.dumps(r["data"], default=str),
                )
    # The demo starts fresh each time: Maria's shop is a first-time visitor and has not used today's update limit.
    await c.execute("DELETE FROM memories WHERE org_id=$1 AND subtenant_id=$2", ORG, MER)
    await c.execute(  # a new count from now on; the records themselves are never changed
        "INSERT INTO limit_resets (org_id, subtenant_id, tool) VALUES ($1,$2,'merchant-devices.push_firmware_update')"
        " ON CONFLICT (org_id, subtenant_id, tool) DO UPDATE SET reset_at=now(), updated_at=now()",
        ORG,
        MER,
    )
    # Reviews left over from earlier demos and evals would hide the new one. They expire; none is deleted.
    await c.execute(
        "UPDATE approval_requests SET deadline=now(), updated_at=now()"
        " WHERE org_id=$1 AND type='approve' AND status='pending' AND deadline > now()",
        ORG,
    )
    await catalog(c, ORG)
    await beta(c)
    await harbor(c)
    await c.close()


async def catalog(c: Any, org: str, also_for: tuple[str, ...] = ()) -> None:
    """also_for: data classes of its own that the organization lets the same models see."""
    for m in yaml.safe_load(Path("packs/merchant/models.yaml").read_text()):
        await c.execute(
            "INSERT INTO model_catalog (org_id,model_id,provider,tier,capabilities,residency,allowed_uses,priority,fallback_groups,provider_version)"
            " VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10) ON CONFLICT (org_id,model_id) DO UPDATE SET provider=$3, tier=$4,"
            " capabilities=$5, residency=$6, allowed_uses=$7, priority=$8, fallback_groups=$9, provider_version=$10",
            org,
            m["model_id"],
            m["provider"],
            m["tier"],
            m["capabilities"],
            m["residency"],
            [*m["allowed_uses"], *also_for]
            if "merchant_confidential" in m["allowed_uses"]
            else m["allowed_uses"],
            m["priority"],
            m.get("fallback_groups", []),
            m["provider_version"],
        )


async def harbor(c: Any) -> None:
    await c.execute(
        "INSERT INTO organizations (org_id,name,region) VALUES ($1,'Harbor Mutual','US') ON CONFLICT DO NOTHING",
        HARBOR,
    )
    for customer, name in (("pol_ines", "Ines"), ("pol_noah", "Noah")):
        await c.execute(
            "INSERT INTO subtenants (org_id,subtenant_id,type,external_ref,region) VALUES ($1,$2,'policyholder',$3,'US')"
            " ON CONFLICT DO NOTHING",
            HARBOR, customer, name,
        )  # fmt: skip
    for uid, roles, subs in HARBOR_USERS:
        await c.execute(
            "INSERT INTO users (org_id,user_id,email,roles,subtenant_ids) VALUES ($1,$2,$3,$4,$5) ON CONFLICT (org_id,user_id)"
            " DO UPDATE SET roles=$4, subtenant_ids=$5",
            HARBOR, uid, f"{uid}@harbor.example", roles, subs,
        )  # fmt: skip
    await catalog(c, HARBOR, ("policyholder_confidential",))


async def beta(c: Any) -> None:
    """An organization in the EU with one cafe. It gets the same model list, so only the residency rule keeps it away from
    models that run in the US."""
    await c.execute(
        "INSERT INTO organizations (org_id,name,region) VALUES ($1,'Beta Org','EU') ON CONFLICT DO NOTHING",
        BETA,
    )
    await c.execute(
        "INSERT INTO subtenants (org_id,subtenant_id,type,external_ref,region) VALUES ($1,$2,'merchant','Beta Cafe','EU')"
        " ON CONFLICT DO NOTHING",
        BETA,
        CAFE,
    )
    for uid, roles, subs in BETA_USERS:
        await c.execute(
            "INSERT INTO users (org_id,user_id,email,roles,subtenant_ids) VALUES ($1,$2,$3,$4,$5) ON CONFLICT (org_id,user_id)"
            " DO UPDATE SET roles=$4, subtenant_ids=$5",
            BETA,
            uid,
            f"{uid}@beta.example",
            roles,
            subs,
        )
    await c.execute(
        "INSERT INTO mock_devices (org_id,subtenant_id,device_id,location,firmware,bluetooth_drops_today,battery_pct)"
        " VALUES ($1,$2,'dev_beta_1','loc_beta','4.1',9,64) ON CONFLICT DO NOTHING",
        BETA,
        CAFE,
    )
    await catalog(c, BETA)


async def pack() -> None:
    async with Installer(ORG) as i:
        for name in ("platform", "merchant"):
            for agent, state in (await i.install(name))["agents"].items():
                print(agent, state["status"], *state.get("problems", []))
        # Same agent with one provider throughout, for `make eval` comparisons.
        [base] = [a for a in packs()["merchant"].agents() if a["metadata"]["name"] == "merchant-support"]
        for suffix, tier in (("ollama", "small"), ("openai", "mid")):
            variant = for_org(base, ORG, "US", None)
            variant["metadata"]["name"] = f"merchant-support-{suffix}"
            variant["models"] |= {
                "router": {"capability": "classify", "tier": tier},
                "default": {"capability": "tool_calling", "tier": tier},
            }
            await i.deploy(variant)


async def main() -> None:
    await records()
    await pack()


if __name__ == "__main__":
    asyncio.run(main())
