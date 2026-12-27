"""Off switch, audit view and degraded mode, through the channel gateway as a browser would (M5)."""

import asyncio
import hashlib
import os
import subprocess
import time

import httpx
import pytest

from tests.integration.test_bakery import CHANNEL, MARIA, owner, said, talk  # noqa: F401
from tests.integration.test_isolation import get
from tests.integration.test_tools import post, user_token
from tests.integration.test_trust import HEALTH, STACK, admin

pytestmark = pytest.mark.integration
PORTAL = "/v1/portal/"


async def flip(level, target, active):
    body = {"level": level, "target": target, "active": active, "reason": "a portal test"}
    return await post(CHANNEL, PORTAL + "kill-switch", await admin(), **body)


@pytest.mark.req("OBS-F07")
@pytest.mark.req("TRUST-F31")
async def test_a_tool_switched_off_in_the_portal_stops_within_a_minute_and_runs_fail_safe(owner):  # noqa: F811
    targets = (await get(CHANNEL, PORTAL + "kill-switch/targets", await admin())).json()
    assert HEALTH in [t["target"] for t in targets["tool"]] and targets["model"] and targets["version"]
    started = time.monotonic()
    assert (await flip("tool", HEALTH, True)).status_code == 200
    try:
        events, ids = await talk("My card reader keeps disconnecting, what is wrong with it?")
        assert time.monotonic() - started < 60
        done = next(d for e, d in events if e == "done")
        used = await owner.fetch(
            "SELECT result_status FROM tool_call_records WHERE trace_id=$1 AND tool=$2",
            ids["trace_id"],
            HEALTH,
        )
        assert {r["result_status"] for r in used} <= {"denied"}
        assert done["outcome"] == "escalated" and any(e == "handoff" for e, _ in events), said(events)
    finally:
        assert (await flip("tool", HEALTH, False)).status_code == 200
    history = (await get(CHANNEL, PORTAL + "kill-switch", await admin())).json()
    last = next(h for h in history if h["target"] == HEALTH)
    assert (last["active"], last["created_by"], last["reversed_by"]) == (False, "usr_admin", "usr_admin")
    # Both directions are in the tamper-evident log.
    assert (await owner.fetchval("SELECT count(*) FROM audit_log WHERE record_id=$1", last["switch_id"])) == 2


@pytest.mark.req("TRUST-F26")
async def test_an_interaction_is_reconstructed_in_order_with_its_versions(owner):  # noqa: F811
    _, ids = await talk(MARIA)
    path = f"{PORTAL}traces/{ids['trace_id']}/evidence"
    pack = (await get(CHANNEL, path, await admin())).json()
    events = pack["events"]
    kinds = [e["kind"] for e in events]
    assert [e["at"] for e in events] == sorted(e["at"] for e in events)
    assert {
        "message",
        "guardrail_events",
        "policy_decisions",
        "tool_call_records",
        "approval_requests",
        "model_call",
        "context",
    } <= set(kinds)
    texts = [e["facts"]["text"] for e in events if e["kind"] == "message"]
    assert "disconnecting" in texts[0] and "000123456789" not in str(pack) and len(texts) >= 2
    assert pack["versions"]["agent"].startswith("merchant-support ")
    assert all(pack["versions"][k] for k in ("prompts", "models", "policies"))
    # The pack can be checked without the platform.
    assert pack["records_intact"]
    for r in pack["records"]:
        line = "|".join([r["prev_hash"], str(r["seq"]), r["kind"], r["record_id"], r["body"]])
        assert hashlib.sha256(line.encode()).hexdigest() == r["hash"]
    recent = (await get(CHANNEL, PORTAL + "interactions", await admin())).json()
    assert ids["trace_id"] in [r["trace_id"] for r in recent]
    seen = "SELECT count(*) FROM audit_events WHERE kind='evidence.viewed' AND detail->>'trace_id'=$1"
    assert await owner.fetchval(seen, ids["trace_id"]) == 1


async def test_the_portal_is_for_administrators_and_opens_nothing_else():
    maria = await user_token()
    for path in ("kill-switch", "interactions", "incidents", "showback", "verify"):
        assert (await get(CHANNEL, PORTAL + path, maria)).status_code == 403, path
    for path in (
        "tool-servers",
        "../v1/grants",
        "kill-switch/../records",
        "alerts",
        "records",
        "service-token",
    ):
        assert (await get(CHANNEL, PORTAL + path, await admin())).status_code == 404, path
    # A parameter cannot replace the caller's token or the service that is asked.
    r = await get(CHANNEL, PORTAL + "kill-switch?token=x&service=MODEL&headers=y", maria)
    assert r.status_code == 403


@pytest.mark.req("CHAN-F10")
async def test_when_the_runtime_is_down_the_channel_says_so_and_offers_help():
    async def docker(verb):
        await asyncio.to_thread(
            subprocess.run, ["docker", verb, f"{STACK}-agent-runtime-1"], check=True, capture_output=True
        )

    await docker("stop")
    try:
        r = await post(
            CHANNEL,
            "/v1/messages",
            await user_token(),
            text="My reader disconnects",
            channel="clover_device",
        )
        assert (r.status_code, r.json()["code"]) == (503, "UNAVAILABLE")
        async with httpx.AsyncClient() as c:
            help_ = (await c.get(CHANNEL + "/v1/help")).json()
        assert (
            help_["contact"]["phone"] and help_["articles"][0]["title"] == "Card reader keeps disconnecting"
        )
        assert all(a["sections"] for a in help_["articles"])
    finally:
        await docker("start")
        async with asyncio.timeout(60), httpx.AsyncClient() as c:
            while True:
                try:
                    port = os.environ.get("PORT_RUNTIME", "18009")
                    if (await c.get(f"http://127.0.0.1:{port}/healthz")).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(1)
