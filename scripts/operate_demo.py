"""M5 on the running stack: trouble happens for real, and each line says what the platform did about it."""

import asyncio
import os
import subprocess
import sys
import time
from uuid import uuid4

import httpx
import yaml

from tests.integration.test_bakery import CHANNEL, talk
from tests.integration.test_isolation import get
from tests.integration.test_live_quality import EVAL, experiment, job
from tests.integration.test_models import chat
from tests.integration.test_observability import FINOPS, agent
from tests.integration.test_portal import PORTAL, flip
from tests.integration.test_tools import REGISTRY, exchange, post, user_token
from tests.integration.test_trust import DEFINITION, HEALTH, admin, verified_admin

STACK = os.environ.get("STACK", "agent-platform")
WHY = "demo: a version that is broken on purpose"
failed = False


def report(what: str, good: bool, seen: object) -> None:
    global failed
    failed |= not good
    print(f"{'ok  ' if good else 'FAIL'} {what}\n       {seen}", flush=True)


async def bad_release() -> None:
    """A version whose budget per task was set to zero by mistake, tried on half of the new conversations."""
    definition = yaml.safe_load(DEFINITION)
    definition["models"]["budget_per_task_usd"] = 0
    body = {"semver": f"broken-{uuid4().hex[:6]}", "definition": definition}
    version = (await post(REGISTRY, "/v1/agents/versions", await admin(), **body)).json()["version_id"]
    trial = {"mode": "canary", "agent_version_id": version, "percent": 50, "bypass_reason": WHY}
    r = await post(EVAL, "/v1/experiments", await verified_admin(), **trial)
    if r.status_code != 202:
        return report("A broken version starts a trial", False, r.text)
    started, x = time.monotonic(), {"status": "running"}
    for _ in range(8):
        await asyncio.gather(*(talk("My reader shows error E-204, what do I do?") for _ in range(4)))
        x = await experiment(r.json()["experiment_id"])
        if x["status"] != "running":
            break
    for _ in range(20):
        if x["status"] != "running":
            break
        await asyncio.sleep(1)
        x = await experiment(r.json()["experiment_id"])
    report("A broken version was taken out of its trial by itself", x["status"] == "rolled_back",
           f"after {time.monotonic() - started:.0f} s: {x.get('reason')}")  # fmt: skip
    events, _ = await talk("My reader shows error E-204, what do I do?")
    done = next(d for e, d in events if e == "done")
    report(
        "The next customer is answered by the good version", done["outcome"] == "resolved", done["outcome"]
    )


async def budget() -> None:
    name, version = await agent("demo-budget", budgets={"monthly_usd": 0.000001, "warn_at": 0.8})
    token = (await exchange(await user_token(), agent_version_id=version)).json()["access_token"]
    first, _ = await chat(token, "Reply with the word ok.", "tool_calling", "mid")
    second, _ = await chat(token, "Reply with the word ok.", "tool_calling", "mid")
    stopped = first.status_code == 200 and second.json().get("code") == "BUDGET_EXCEEDED"
    report("An agent that reached its monthly budget is stopped", stopped, second.json().get("detail"))
    async with asyncio.timeout(90):
        while not (
            found := [
                i for i in (await get(FINOPS, "/v1/incidents", await admin())).json() if i["agent"] == name
            ]
        ):
            await asyncio.sleep(2)  # fmt: skip
    report("Its owner sees an alert", True, found[0]["summary"])


async def switch() -> None:
    await flip("tool", HEALTH, True)
    try:
        events, _ = await talk("My card reader keeps disconnecting, what is wrong with it?")
        done = next(d for e, d in events if e == "done")
        report("With a tool switched off, the customer gets a person", done["outcome"] == "escalated", done["outcome"])  # fmt: skip
    finally:
        await flip("tool", HEALTH, False)


async def outage() -> None:
    name = f"{STACK}-agent-runtime-1"
    await asyncio.to_thread(subprocess.run, ["docker", "stop", name], check=True, capture_output=True)
    try:
        body = {"text": "Where is my deposit?", "channel": "clover_device"}
        r = await post(CHANNEL, "/v1/messages", await user_token(), **body)
        async with httpx.AsyncClient() as c:
            help_ = (await c.get(CHANNEL + "/v1/help")).json()
        report("With the assistant down, help and a phone number remain", r.status_code == 503 and bool(help_["articles"]),
               f"{len(help_['articles'])} articles, {help_['contact']['label']}: {help_['contact']['phone']}")  # fmt: skip
    finally:
        await asyncio.to_thread(subprocess.run, ["docker", "start", name], check=True, capture_output=True)


async def night() -> None:
    done = await job(EVAL, "online-evals")
    report("Real conversations were graded", done.status_code == 200, done.json())
    rows = (await get(CHANNEL, PORTAL + "portfolio", await admin())).json()
    mine = next(r for r in rows if r["agent"] == "merchant-support")
    report("The portfolio has a recommendation", True, f"{mine['recommendation']}: {mine['why']}")


async def main() -> None:
    await asyncio.gather(bad_release(), budget())
    await switch()
    await night()
    await outage()
    sys.exit(failed)


asyncio.run(main())
