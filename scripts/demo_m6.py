"""M6 on the running stack: from a definition, and from nothing, to an agent in service."""

import asyncio
import tempfile
import time
from pathlib import Path
from uuid import uuid4

import yaml

from scripts.demo_kit import cli, finish, show
from tests.integration.test_bakery import CHANNEL, said
from tests.integration.test_definitions import PROVISIONING
from tests.integration.test_sample_agents import MER, ask, get
from tests.integration.test_tools import REGISTRY, post, user_token
from tests.integration.test_trust import DEFINITION, admin, verified_admin

NAME = f"demo-{uuid4().hex[:6]}"
REVIEWERS = {"agent-security": "usr_sam", "agent-privacy": "usr_priya", "agent-risk": "usr_rosa"}


async def bakery() -> str:
    """The merchant support agent under a new name, from its file to its first answer."""
    started, d = time.monotonic(), yaml.safe_load(DEFINITION)
    d["metadata"]["name"] = name = f"{NAME}-support"
    body = {"definition": d, "bypass_reason": "demo: the same definition passed its evals under its own name"}
    out = (await post(PROVISIONING, "/v1/definitions:apply", await verified_admin(), **body)).json()
    assert out["status"] == "waiting_for_review", out
    while out["status"] == "waiting_for_review":
        waiting = [r for r in await get(REGISTRY, "/v1/reviews/pending", await admin()) if r["name"] == name]
        for role in waiting[0]["waiting_for"]:
            token = await user_token(REVIEWERS[role], None)
            r = await post(
                REGISTRY,
                f"/v1/versions/{out['version_id']}/reviews",
                token,
                role=role,
                decision="approved",
                reason="demo review",
            )
            assert r.status_code == 201, r.text
        out = (await post(PROVISIONING, "/v1/definitions:apply", await verified_admin(), **body)).json()
    assert out["status"] == "done", out
    events, _ = await ask(name, "What does error E-204 on my reader mean?", "usr_maria", MER)
    assert said(events)
    seconds = time.monotonic() - started
    assert seconds < 300, f"{seconds:.0f} s"
    return f"{len(out['steps'])} layers set up, reviewed by two people, first answer after {seconds:.0f} s: {said(events)[:90]}…"


async def mistakes() -> str:
    d = yaml.safe_load(DEFINITION)
    d["tools"].append("merchant-payments.no_such_tool")
    d["risk"].pop("guardrail_profile")
    r = (
        await post(
            PROVISIONING, "/v1/definitions:validate", await admin(), text=yaml.safe_dump(d, sort_keys=False)
        )
    ).json()
    assert not r["valid"]
    return "; ".join(f"line {p['line']}: {p['message']}" for p in r["problems"][:3])


async def from_nothing() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp) / f"{NAME}-codes"
        await asyncio.to_thread(
            cli, "init", "support", folder.name, "--into", tmp, "--goal", "Explain card reader error codes to colleagues",
            "--collections", "help-center,support-runbooks", "--data-classes", "internal,merchant_confidential", "--in-scope", "error codes",
        )  # fmt: skip
        tried = await asyncio.to_thread(cli, "run", folder, "What does error code E-117 mean?")
        assert "waiting for evals" in await asyncio.to_thread(cli, "deploy", folder, code=3)
        assert (await asyncio.to_thread(cli, "eval", folder)).strip().endswith("pass")
        await asyncio.to_thread(cli, "deploy", folder)
    return "init, run, eval and deploy; it said: " + " ".join(tried.split())[:170]


async def idea() -> str:
    body = {
        "title": "Reader helper", "people_per_week": 900, "minutes_each": 12, "data_ready": 5,
        "problem": "Merchants call because their card readers disconnect and they ask where their deposit is. We want a bot for that.",
    }  # fmt: skip
    r = (await post(CHANNEL, "/v1/portal/intakes", await admin(), **body)).json()
    assert "merchant-support" in [s["name"] for s in r["similar_to"]], r
    return f"{r['score']['total']} of 100 points, but {r['similar_to'][0]['name']} does this already"


async def main() -> None:
    await show("An agent comes from one file, with the reviews its risk tier needs", bakery)
    await show("Mistakes in a file are named with their line", mistakes)
    await show("A new agent from a template, with the command line", from_nothing)
    await show("A new idea is compared with what exists", idea)


if __name__ == "__main__":
    asyncio.run(main())
    finish()
