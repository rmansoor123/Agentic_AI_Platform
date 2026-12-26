"""Identity, tool tokens, rate limits and the kill switch, through the real gateways (M3)."""

import asyncio
import os
import subprocess
import time
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
import yaml
from common.auth import Claims, sign, verify

from tests.integration.test_isolation import get
from tests.integration.test_tools import (
    APPROVAL,
    IDENTITY,
    REGISTRY,
    call,
    exchange,
    mcp,
    post,
    url,
    user_token,
)

pytestmark = pytest.mark.integration
MODEL, KNOWLEDGE = url("PORT_MODEL", 18007), url("PORT_KNOWLEDGE", 18011)
DEFINITION = Path("packs/merchant/agents/merchant-support.yaml").read_text()
STACK, HEALTH = os.environ.get("STACK", "agent-platform"), "merchant-devices.get_device_health"


async def admin():
    return await user_token("usr_admin", None)


async def verified_admin():
    r = await post(IDENTITY, "/v1/dev/step-up", await admin(), code="000000")
    return r.json()["access_token"]


SKIP = "a throwaway agent in a test"


REVIEWERS = {"agent-security": "usr_sam", "agent-privacy": "usr_priya", "agent-risk": "usr_rosa"}


async def propose(definition, semver="1"):
    """A candidate that its reviewers have approved. It serves nobody yet."""
    r = await post(REGISTRY, "/v1/agents/versions", await admin(), semver=semver, definition=definition)
    assert r.status_code == 201, r.text
    version = r.json()["version_id"]
    r = await post(REGISTRY, f"/v1/versions/{version}/submit", await admin())
    assert r.status_code == 200, r.text
    for role in r.json()["waiting_for"]:
        who = await user_token(REVIEWERS[role], None)
        r = await post(REGISTRY, f"/v1/versions/{version}/reviews", who, role=role, decision="approved")
        assert r.status_code == 201, r.text
    return version


async def deploy(definition, semver="1"):
    """Approved and in service, without evals."""
    version = await propose(definition, semver)
    path = f"/v1/versions/{version}/traffic"
    r = await post(REGISTRY, path, await verified_admin(), percent=100, bypass_reason=SKIP)
    assert r.status_code == 200, r.text
    return version


def named(name):
    definition = yaml.safe_load(DEFINITION)
    definition["metadata"]["name"] = name
    return definition


async def register(name, semver="1"):
    """A throwaway agent, so these tests never switch off the real one."""
    return await deploy(named(name), semver)


async def acting(version):
    r = await exchange(await user_token(), agent_version_id=version)
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


async def chat(token):
    body = {
        "messages": [{"role": "user", "content": "Say ok"}], "max_tokens": 5,
        "metadata": {"capability": "tool_calling", "tier": "mid", "run_id": f"run_{uuid4().hex}"},
    }  # fmt: skip
    async with httpx.AsyncClient(timeout=60) as c:
        return await c.post(
            MODEL + "/v1/chat/completions", json=body, headers={"Authorization": f"Bearer {token}"}
        )


async def switch(level, target, active):
    return await post(
        REGISTRY, "/v1/kill-switch", await admin(), level=level, target=target, active=active, reason="a test"
    )


@pytest.fixture
async def off():
    """Switch things off, and always back on."""
    done = []

    async def turn_off(level, target):
        r = await switch(level, target, True)
        assert r.status_code == 200, r.text
        done.append((level, target))

    yield turn_off
    for level, target in done:
        assert (await switch(level, target, False)).status_code == 200


@pytest.mark.req("TRUST-F01")
@pytest.mark.req("REG-F02")
async def test_revoking_one_identity_stops_that_version_everywhere():
    name = f"t-{uuid4().hex[:8]}"
    first, second = await register(name, "1"), await register(name, "2")
    old, new = await acting(first), await acting(second)
    assert (await call(old, HEALTH))["outcome"] == "success"
    r = await post(IDENTITY, f"/v1/agent-identities/{first}:revoke", await admin())
    assert r.status_code == 200
    # The token itself is still valid for minutes; every gateway refuses it anyway.
    assert (await call(old, HEALTH))["outcome"] == "denied"
    assert (await chat(old)).status_code == 404
    assert (await post(KNOWLEDGE, "/v1/search", old, query="E-204")).status_code == 404
    assert (await exchange(await user_token(), agent_version_id=first)).status_code == 403
    assert (await call(new, HEALTH))["outcome"] == "success"
    await propose(named(name), "1")  # registering it again does not bring it back
    assert (await call(old, HEALTH))["outcome"] == "denied"
    assert (
        await post(IDENTITY, f"/v1/agent-identities/{second}:revoke", await user_token())
    ).status_code == 403


@pytest.mark.req("REG-F02")
async def test_unregistered_agents_are_refused():
    ghost = sign(
        Claims(sub="usr_maria", org_id="org_demo", subtenant_id="mer_maria_bakery", roles=["merchant_owner"], actor="ver_ghost"),
        os.environ["JWT_PRIVATE_KEY"],
    )  # fmt: skip
    assert (await call(ghost, HEALTH))["outcome"] == "denied"
    assert (await chat(ghost)).status_code == 404


@pytest.mark.req("TOOL-F03")
@pytest.mark.req("TRUST-F02")
async def test_a_tool_token_opens_one_tool_and_nothing_else():
    agent = await acting(await register(f"t-{uuid4().hex[:8]}"))
    token = (await exchange(agent, "MCP", tool="knowledge.search_knowledge")).json()["access_token"]
    claims, parent = (verify(t, os.environ["JWT_PUBLIC_KEY"]) for t in (token, agent))
    assert (claims.sub, claims.org_id, claims.subtenant_id, claims.actor, claims.roles) == (
        parent.sub, parent.org_id, "mer_maria_bakery", parent.actor, parent.roles,
    )  # fmt: skip
    assert claims.scopes == ["tool:knowledge.search_knowledge"]
    assert (await post(KNOWLEDGE, "/v1/search", token, query="E-204")).status_code == 200
    for base, path in ((REGISTRY, "/v1/agents"), (APPROVAL, "/v1/requests/x"), (IDENTITY, "/v1/me")):
        assert (await get(base, path, token)).status_code == 403
    assert (await chat(token)).status_code == 403
    other = (await exchange(agent, "MCP", tool=HEALTH)).json()["access_token"]
    assert (await post(KNOWLEDGE, "/v1/search", other, query="E-204")).status_code == 403
    # Nothing can be widened or traded sideways.
    assert (await exchange(token, "MCP", tool=HEALTH)).status_code == 403
    assert (await exchange(agent, "MCP", tool="merchant-payments.release_risk_hold")).status_code == 403
    assert (await exchange(agent, agent_version_id=parent.actor)).status_code == 403


@pytest.mark.req("XC-SEC-03")
async def test_each_service_key_opens_only_its_own_doors():
    version = await register(f"t-{uuid4().hex[:8]}")
    user, agent = await user_token(), await acting(version)
    assert (await exchange(user, "nonsense", agent_version_id=version)).status_code == 401
    assert (await exchange(user, "MCP", agent_version_id=version)).status_code == 403
    assert (await exchange(agent, "CHANNEL", tool=HEALTH)).status_code == 403
    async with httpx.AsyncClient() as c:
        for service, purpose in (("CHANNEL", "continue"), ("MEMORY", "continue"), ("RUNTIME", "remember")):
            r = await c.post(
                IDENTITY + "/v1/token:renew", json={"org_id": "org_demo", "run_id": "run_x", "purpose": purpose},
                headers={"X-Service-Key": os.environ[f"SVC_KEY_{service}"]},
            )  # fmt: skip
            assert r.status_code == 403 and "service" in r.text


@pytest.mark.req("TRUST-F03")
async def test_expired_tokens_are_rejected_by_every_gateway():
    live = verify(await acting(await register(f"t-{uuid4().hex[:8]}")), os.environ["JWT_PUBLIC_KEY"])
    expired = sign(live, os.environ["JWT_PRIVATE_KEY"], ttl_s=-1)
    assert live.exp - time.time() <= 900
    assert (await chat(expired)).status_code == 401
    assert (await get(REGISTRY, "/v1/agents", expired)).status_code == 401
    with pytest.raises(BaseException):  # noqa: B017 - the MCP client wraps the refusal in an exception group
        await mcp(expired, lambda c: c.list_tools())


@pytest.mark.req("TOOL-F09")
async def test_a_runaway_loop_is_throttled():
    token = await acting(await register(f"t-{uuid4().hex[:8]}"))
    outcomes = []
    for _ in range(5):
        batch = await asyncio.gather(*(call(token, HEALTH) for _ in range(10)))
        outcomes += [o["outcome"] for o in batch]
    # 30 a minute. The loop may cross into a second minute, never a third.
    assert set(outcomes) == {"success", "rate_limited"} or outcomes.count("success") == 50
    assert outcomes.count("success") in range(30, 61)


@pytest.mark.req("TRUST-F31")
async def test_switching_off_a_tool_and_a_model(off):
    token = await acting(await register(f"t-{uuid4().hex[:8]}"))
    assert (await call(token, HEALTH))["outcome"] == "success"
    await off("tool", HEALTH)
    assert await call(token, HEALTH) == {"outcome": "denied", "reasons": ["tool_disabled"]}
    listed = await mcp(token, lambda c: c.list_tools())
    assert HEALTH not in {t.name for t in listed.tools}
    used = (await chat(token)).json()["model"]
    await off(
        "model",
        used,
    )
    after = await chat(token)
    assert after.status_code == 200 and after.json()["model"] != used


@pytest.mark.req("TRUST-F31")
@pytest.mark.req("REG-F05")
async def test_switching_off_a_version_rolls_back_and_an_agent_stops(off):
    name = f"t-{uuid4().hex[:8]}"
    first, second = await register(name, "1"), await register(name, "2")
    token = await acting(second)

    async def serving():
        agents = (await get(REGISTRY, "/v1/agents", await user_token())).json()
        return next((a["version_id"] for a in agents if a["name"] == name), None)

    assert await serving() == second
    await off("version", second)
    assert await serving() == first and (await call(token, HEALTH))["outcome"] == "denied"
    await off("agent", name)
    assert await serving() is None and (await call(await acting(first), HEALTH))["outcome"] == "denied"
    seen = await asyncio.to_thread(
        subprocess.run, ["docker", "exec", f"{STACK}-redpanda-1", "rpk", "topic", "consume", "registry.changes", "-o", ":end"],
        capture_output=True, text=True, timeout=30,
    )  # fmt: skip
    assert "kill_switch.on.version" in seen.stdout and second in seen.stdout


@pytest.mark.req("TRUST-F31")
async def test_switching_off_a_tenant_and_the_way_back():
    version = await register(f"t-{uuid4().hex[:8]}")
    token = await acting(version)
    try:
        assert (await switch("tenant", "org_demo", True)).status_code == 200
        assert (await call(token, HEALTH))["outcome"] == "denied" and (await chat(token)).status_code == 404
    finally:
        assert (await switch("tenant", "org_demo", False)).status_code == 200
    assert (await call(token, HEALTH))["outcome"] == "success"
    [last, *_] = (await get(REGISTRY, "/v1/kill-switch", await admin())).json()
    assert (
        last["created_by"] == last["reversed_by"] == "usr_admin"
        and not last["active"]
        and last["reason"] == "a test"
    )


async def test_the_switch_is_for_admins_and_refuses_typos():
    assert (
        await post(REGISTRY, "/v1/kill-switch", await user_token(), level="tool", target=HEALTH, reason="abc")
    ).status_code == 403
    assert (await switch("tool", "merchant-devices.no_such_tool", True)).status_code == 404
    assert (await switch("tool", HEALTH, False)).status_code == 404
