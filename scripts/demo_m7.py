"""M7 on the running stack: an agent from the builder page, and the four sample agents at work."""

import asyncio
import json
import os
import time
from uuid import uuid4

import asyncpg
import httpx
import yaml

from scripts.announce import announce
from scripts.demo_kit import finish, show
from tests.integration.test_bakery import CHANNEL, said
from tests.integration.test_channels_and_triggers import COPILOT
from tests.integration.test_definitions import PROVISIONING
from tests.integration.test_sample_agents import MER, ask, get, put_record, run_about, until
from tests.integration.test_tools import APPROVAL, PG, post, user_token
from tests.integration.test_trust import admin, verified_admin

db: asyncpg.Connection


async def builder() -> str:
    """The calls the builder page makes: draft, try, deploy."""
    d = yaml.safe_load(COPILOT)
    d["metadata"]["name"] = f"sales-copilot-{uuid4().hex[:6]}"
    token, text = await admin(), yaml.safe_dump(d, sort_keys=False)
    draft = (await post(CHANNEL, "/v1/portal/drafts", token, text=text)).json()
    assert draft["valid"], draft
    async with httpx.AsyncClient(timeout=200) as c:
        body = {
            "versions": [draft["version_id"]],
            "text": "Prep me for Sunrise Cafe",
            "scenario": "SCN-COPILOT",
            "role": "sales_rep",
        }
        [out] = (
            await c.post(
                CHANNEL + "/v1/portal/playground", json=body, headers={"Authorization": f"Bearer {token}"}
            )
        ).json()
    assert out["outcome"] == "resolved", out
    body = {"definition": d, "bypass_reason": "demo: the same definition passed its evals under its own name"}
    done = (await post(PROVISIONING, "/v1/definitions:apply", await verified_admin(), **body)).json()
    assert done["status"] == "done", done
    return f"tried in {out['seconds']} s with {len(out['calls'])} tool calls on made-up systems, then in service as {d['metadata']['name']}"


async def meeting() -> str:
    key = f"mtg_{uuid4().hex[:8]}"
    announce(
        "meeting_scheduled", key, user="usr_jason", occurs_at=time.time() + 3603, account_id="acc_sunrise"
    )
    await until(lambda: db.fetch("SELECT 1 FROM notifications WHERE subject_key=$1", key))
    note = (await get(CHANNEL, "/v1/notifications", await user_token("usr_jason", None)))[0]["body"]
    return "an hour before the meeting, in the sales sidebar: " + " ".join(note.split())[:120] + "…"


async def onboarding() -> str:
    key = f"app_{uuid4().hex[:8]}"
    await put_record(db, "application", key)
    announce("application_submitted", key, user="usr_omar")
    run = await until(lambda: run_about(db, "onboarding-risk", key))

    async def waits(what: str) -> bool:
        return (
            await db.fetchval("SELECT waiting_for FROM runs WHERE run_id=$1", run["run_id"])
        ) == f"event:{what}:{key}"

    await until(lambda: waits("documents_received"))
    announce("documents_received", key)
    await until(lambda: waits("underwriting_decided"))
    una = await user_token("usr_una", None)
    mine = next(r for r in await get(APPROVAL, "/v1/queues/underwriting", una) if r["subject_key"] == key)
    r = await post(
        APPROVAL, f"/v1/requests/{mine['request_id']}:decide", una, decision="rejected", note="Vape goods"
    )
    assert r.status_code == 200, r.text
    await until(lambda: db.fetchval("SELECT status='done' FROM runs WHERE run_id=$1", run["run_id"]))
    e = mine["evidence"]
    return f"asked for missing documents, waited, found {e['restricted']} on the website, recommended {e['recommendation']}; a person said no"


async def chargeback() -> str:
    key, maria = f"cbk_{uuid4().hex[:8]}", await user_token()
    await put_record(db, "chargeback", key, MER)
    announce("chargeback_received", key, user="usr_maria", merchant=MER)
    run = await until(lambda: run_about(db, "chargeback-monitor", key))

    async def asked() -> dict | None:
        return next(
            (
                c
                for c in await get(CHANNEL, "/v1/confirmations", maria)
                if c["session_id"] == run["session_id"]
            ),
            None,
        )

    question = await until(asked)
    body = {"option": "approved", "session_id": run["session_id"]}
    assert (
        await post(CHANNEL, f"/v1/confirmations/{question['request_id']}", maria, **body)
    ).status_code == 202
    await until(lambda: db.fetchval("SELECT status='done' FROM runs WHERE run_id=$1", run["run_id"]))
    data = json.loads(
        await db.fetchval("SELECT data FROM mock_records WHERE kind='chargeback' AND record_id=$1", key)
    )
    assert data["status"] == "submitted"
    return "drafted an answer from the delivery evidence, asked Maria, and sent it only after the yes"


async def sales() -> str:
    events, _ = await ask("sales-analysis", "Why did my sales drop last week?", "usr_maria", MER)
    text = said(events)
    assert "18" in text and "sourdough" in text.lower(), text
    return "computed in a container without network: " + " ".join(text.split())[:160] + "…"


async def main() -> None:
    global db
    db = await asyncpg.connect(f"postgresql://platform_owner:{os.environ['POSTGRES_PASSWORD']}@{PG}")
    await show("Sales Copilot, made in the builder", builder)
    await show("A meeting starts the copilot by itself", meeting)
    await show("Onboarding Risk prepares, an underwriter decides", onboarding)
    await show("A chargeback starts the monitor", chargeback)
    await show("Sales analysis finds the causes", sales)
    await db.close()


if __name__ == "__main__":
    asyncio.run(main())
    finish()
