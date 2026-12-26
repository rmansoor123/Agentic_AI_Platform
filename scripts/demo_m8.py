"""M8 on the running stack: a second organization in the EU installs the merchant pack, and nothing crosses over."""

import asyncio
import json
import os

import asyncpg

from scripts.demo_kit import finish, show
from scripts.pack import Installer
from tests.integration import test_second_org as t
from tests.integration.test_tools import PG

db: asyncpg.Connection
installed: dict[str, object] = {}


async def install() -> str:
    async with Installer(t.BETA) as i:
        await i.install("platform")
        out = await i.install("merchant", {"merchant-support": 50})
    installed.update(out)
    return f"{len(out['agents'])} agents, their tools, knowledge and rules: {', '.join(out['agents'])}"


async def cafe() -> str:
    answer, ids = await t.ask(t.BETA, "usr_bea", t.CAFE, "What does error E-204 on my reader mean?")
    models = await db.fetch("SELECT DISTINCT model FROM cost_records WHERE trace_id=$1", ids["trace_id"])
    return f"{' '.join(answer.split())[:120]}… (models: {', '.join(m['model'] for m in models)})"


async def apart() -> str:
    await t.test_nothing_of_one_organization_can_be_read_from_the_other(installed, db)
    return "the other administrator tried 6 records, 17 lists and 5 changes: nothing found, nothing changed"


async def rules() -> str:
    await t.test_rules_and_budget_belong_to_one_organization(installed, db)
    return "a forbidden tool and a spent budget stopped Beta's agent; the same agent at Demo Org went on"


async def region() -> str:
    await t.test_an_eu_customer_never_reaches_a_model_in_the_us(installed, db)
    return "the judge model runs only in the US: refused for the EU before any provider was called"


async def keys() -> str:
    await t.test_without_its_keys_an_organization_is_unreadable_for_good(db)
    return "a made-up third organization lost its keys: its memory can no longer be read, by anyone"


async def main() -> None:
    global db
    db = await asyncpg.connect(f"postgresql://platform_owner:{os.environ['POSTGRES_PASSWORD']}@{PG}")
    await db.execute("SELECT 1")
    await show("Beta Org (EU) installs the merchant pack", install)
    await show("A cafe in the EU asks for help", cafe)
    await show("Neither side sees the other", apart)
    await show("Each organization has its own rules and budget", rules)
    await show("Models stay in the region", region)
    await show("Deleting the keys deletes the data", keys)
    print(json.dumps({"organizations": [t.DEMO, t.BETA]}))
    await db.close()


if __name__ == "__main__":
    asyncio.run(main())
    finish()
