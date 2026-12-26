"""Load SCN-BAKERY. Safe to repeat: it restores the scenario's records and re-registers the pack."""

import asyncio
import json
import os
import secrets
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import asyncpg
import httpx
import yaml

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
REVIEWERS = {"agent-security": "usr_sam", "agent-privacy": "usr_priya", "agent-risk": "usr_rosa"}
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
    for m in yaml.safe_load(Path("packs/merchant/models.yaml").read_text()):
        await c.execute(
            "INSERT INTO model_catalog (org_id,model_id,provider,tier,capabilities,residency,allowed_uses,priority,fallback_groups,provider_version)"
            " VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10) ON CONFLICT (org_id,model_id) DO UPDATE SET provider=$3, tier=$4,"
            " capabilities=$5, residency=$6, allowed_uses=$7, priority=$8, fallback_groups=$9, provider_version=$10",
            ORG,
            m["model_id"],
            m["provider"],
            m["tier"],
            m["capabilities"],
            m["residency"],
            m["allowed_uses"],
            m["priority"],
            m.get("fallback_groups", []),
            m["provider_version"],
        )
    await c.close()


async def deploy(c: httpx.AsyncClient, definition: dict[str, Any], semver: str = "0.7.0") -> str:
    """Register, have it reviewed by the demo's reviewers, and put it in service. Repeating it changes nothing."""
    registry, identity = os.environ["REGISTRY_URL"], os.environ["IDENTITY_URL"]
    r = await c.post(registry + "/v1/agents/versions", json={"semver": semver, "definition": definition})
    version = r.raise_for_status().json()["version_id"]
    name = definition["metadata"]["name"]
    known = (await c.get(f"{registry}/v1/agents/{name}/versions")).raise_for_status().json()
    if any(v["version_id"] == version and v["live_at"] for v in known):
        return version
    waiting = (
        (await c.post(f"{registry}/v1/versions/{version}/submit")).raise_for_status().json()["waiting_for"]
    )
    for role in waiting:
        who = {"org_id": ORG, "user_id": REVIEWERS[role]}
        token = (await c.post(identity + "/v1/dev/token", json=who)).raise_for_status().json()["access_token"]
        r = await c.post(
            f"{registry}/v1/versions/{version}/reviews",
            json={
                "role": role,
                "decision": "approved_with_conditions",
                "conditions": "Seed data of a demo stack: approved by the seed script, not by a person.",
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        r.raise_for_status()
    reason = "Seed data of a demo stack: there is no earlier version to compare with."
    r = await c.post(
        f"{registry}/v1/versions/{version}/traffic", json={"percent": 100, "bypass_reason": reason}
    )
    r.raise_for_status()
    return version


def tool_list() -> list[dict[str, Any]]:
    manifest = yaml.safe_load(Path("packs/merchant/manifest.yaml").read_text())
    ours = yaml.safe_load(Path("services/sandbox-tools/tools.yaml").read_text())
    theirs = yaml.safe_load(Path("packs/merchant/tools.yaml").read_text())
    shared = {server: box for box, servers in manifest["mounts"].items() for server in servers} | {
        "sandbox": "sandbox-tools"
    }
    out = []
    for t in [*theirs, *ours]:
        server, props = t["name"].split(".")[0], t.pop("properties")
        url = (
            f"http://{shared[server]}:8000/{server}/mcp" if server in shared else f"http://{server}:8000/mcp"
        )
        out.append(
            {"field_classes": manifest["tools"].get(t["name"], {}), "version": "1.0.0"}
            | t
            | {
                "server_url": url,
                "owner_team": "platform" if server == "sandbox" else "merchant-platform",
                "cost_center": "MP-10",
                "input_schema": {
                    "type": "object",
                    "properties": props,
                    "required": list(props),
                    "additionalProperties": False,
                },
            }
        )
    return out


async def tools(c: httpx.AsyncClient) -> None:
    """The security reviewer approves each server first; without that the registry refuses its tools (TRUST-F32)."""
    registry, listed = os.environ["REGISTRY_URL"], tool_list()
    who = {"org_id": ORG, "user_id": REVIEWERS["agent-security"]}
    r = await c.post(os.environ["IDENTITY_URL"] + "/v1/dev/token", json=who)
    sam = {"Authorization": f"Bearer {r.raise_for_status().json()['access_token']}"}
    for url in sorted({t["server_url"] for t in listed}):
        body = {
            "server_url": url,
            "image": "agent-platform:dev",
            "tools": [t for t in listed if t["server_url"] == url],
        }
        (await c.post(registry + "/v1/tool-servers", json=body, headers=sam)).raise_for_status()
    for tool in listed:
        (await c.put(registry + "/v1/tools", json=tool)).raise_for_status()


async def pack() -> None:
    async with httpx.AsyncClient(timeout=60) as c:
        r = await c.post(
            os.environ["IDENTITY_URL"] + "/v1/dev/token", json={"org_id": ORG, "user_id": "usr_admin"}
        )
        c.headers["Authorization"] = f"Bearer {r.raise_for_status().json()['access_token']}"
        r = await c.post(os.environ["IDENTITY_URL"] + "/v1/dev/step-up", json={"code": "000000"})
        c.headers["Authorization"] = f"Bearer {r.raise_for_status().json()['access_token']}"
        await tools(c)
        for path in sorted(Path("packs/merchant/prompts").glob("*.md")):
            name, _, version = path.stem.partition("@")
            r = await c.post(
                os.environ["CONTEXT_URL"] + "/v1/prompts",
                json={"name": name, "version": version, "template": path.read_text()},
            )
            r.raise_for_status()
        knowledge = os.environ["KNOWLEDGE_URL"] + "/v1/collections"
        for name, sensitivity in (
            ("help-center", "public"),
            ("support-runbooks", "internal"),
            ("merchant-docs", "public"),
            ("sales-enablement", "internal"),
            ("underwriting-policy", "restricted"),
            ("disputes-playbook", "internal"),
        ):
            body = {
                "name": name,
                "sensitivity": sensitivity,
                "owner_team": "support-content",
                "cost_center": "SC-20",
            }
            (await c.post(knowledge, json=body)).raise_for_status()

            async def load(path: Path, name: str = name) -> None:
                _, front, text = path.read_text().split("---\n", 2)
                meta = yaml.safe_load(front)
                form = {
                    "doc_id": path.stem,
                    "title": meta["title"],
                    "effective_date": str(meta["effective_date"]),
                    "metadata": json.dumps(meta["metadata"]),
                }
                r = await c.post(
                    f"{knowledge}/{name}/documents",
                    data=form,
                    files={"file": (path.name, text.encode(), "text/markdown")},
                )
                r.raise_for_status()

            await asyncio.gather(*(load(p) for p in Path(f"packs/merchant/knowledge/{name}").glob("*.md")))
        kinds = {"retrieval-golden": "retrieval"}
        for path in sorted(Path("packs/merchant/evals").glob("*.jsonl")):
            name, _, version = path.stem.partition("@v")
            cases = [json.loads(line) for line in path.read_text().splitlines()]
            body = {
                "name": name,
                "version": int(version),
                "kind": kinds.get(name, name.split("-")[1]),
                "cases": cases,
            }
            (await c.post(os.environ["EVAL_URL"] + "/v1/datasets", json=body)).raise_for_status()
        ours = Path("services/eval-service/agents").glob("*.yaml")
        for path in [*ours, *Path("packs/merchant/agents").glob("*.yaml")]:
            print(path.stem, await deploy(c, yaml.safe_load(path.read_text())))
        # Same agent with one provider throughout, for `make eval` comparisons.
        base = yaml.safe_load(Path("packs/merchant/agents/merchant-support.yaml").read_text())
        for suffix, tier in (("ollama", "small"), ("openai", "mid")):
            models = base["models"] | {
                "router": {"capability": "classify", "tier": tier},
                "default": {"capability": "tool_calling", "tier": tier},
            }
            variant = base | {
                "metadata": base["metadata"] | {"name": f"merchant-support-{suffix}"},
                "models": models,
            }
            await deploy(c, variant)


async def main() -> None:
    await records()
    await pack()


asyncio.run(main())
