"""The tool plane end to end, through the real gateway, OPA, Redis and MCP servers."""

import asyncio
import json
import os
import subprocess
from uuid import uuid4

import asyncpg
import httpx
import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

pytestmark = pytest.mark.integration


def url(name: str, default: int) -> str:
    return f"http://127.0.0.1:{os.environ.get(name, default)}"


IDENTITY, REGISTRY = url("PORT_IDENTITY", 18001), url("PORT_REGISTRY", 18002)
APPROVAL, GATEWAY = url("PORT_APPROVAL", 18004), url("PORT_MCP", 18005)
EVAL_URL = url("PORT_EVAL", 18010)
PG = f"127.0.0.1:{os.environ.get('PORT_POSTGRES', '18432')}/platform"
PUSH = "merchant-devices.push_firmware_update"


async def post(base, path, token=None, **body):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    async with httpx.AsyncClient() as c:
        return await c.post(base + path, json=body, headers=headers)


async def user_token(user="usr_maria", subtenant="mer_maria_bakery"):
    r = await post(IDENTITY, "/v1/dev/token", org_id="org_demo", user_id=user, subtenant_id=subtenant)
    return r.json()["access_token"]


async def exchange(token, service="CHANNEL", **body):
    headers = {
        "Authorization": f"Bearer {token}",
        "X-Service-Key": os.environ.get(f"SVC_KEY_{service}", service),
    }
    async with httpx.AsyncClient() as c:
        return await c.post(IDENTITY + "/v1/token:exchange", json=body, headers=headers)


async def agent_token(user="usr_maria"):
    token = await user_token(user)
    async with httpx.AsyncClient() as c:
        agents = (await c.get(REGISTRY + "/v1/agents", headers={"Authorization": f"Bearer {token}"})).json()
    r = await exchange(
        token,
        agent_version_id=next(a["version_id"] for a in agents if a["name"] == "merchant-support"),
    )
    return r.json()["access_token"]


async def mcp(token, fn):
    http = httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=75)
    async with http, Client(streamable_http_client(GATEWAY + "/mcp", http_client=http)) as c:
        return await fn(c)


async def call(token, name, args=None, **meta):
    r = await mcp(token, lambda c: c.call_tool(name, args or {}, meta=meta))
    return r.structured_content


@pytest.fixture
async def owner():
    c = await asyncpg.connect(f"postgresql://platform_owner:{os.environ['POSTGRES_PASSWORD']}@{PG}")
    await c.execute("DELETE FROM tool_call_records")
    await c.execute(
        "UPDATE mock_devices SET firmware='4.1', bluetooth_drops_today=14 WHERE device_id='dev_flex_2'"
    )
    yield c
    await c.close()


async def confirmed_push(token, key):
    ask = await call(token, PUSH, {"device_id": "dev_flex_2"}, idempotency_key=key)
    assert ask["outcome"] == "confirmation_required", ask
    r = await post(
        APPROVAL, f"/v1/requests/{ask['request_id']}:decide", await user_token(), decision="approved"
    )
    assert r.status_code == 200
    return ask["request_id"]


@pytest.mark.req("TOOL-F02")
async def test_agent_sees_only_granted_tools():
    tools = await mcp(await agent_token(), lambda c: c.list_tools())
    names = {t.name for t in tools.tools}
    assert PUSH in names and len(names) == 7 and not any("release" in n for n in names)


@pytest.mark.req("TOOL-F05")
@pytest.mark.req("TRUST-F08")
async def test_ungranted_tool_is_denied_and_recorded(owner):
    out = await call(await agent_token(), "merchant-payments.release_risk_hold")
    assert out == {"outcome": "denied", "reasons": ["not_granted"]}
    assert await owner.fetchval("SELECT result_status FROM tool_call_records") == "denied"


@pytest.mark.req("TOOL-F05")
@pytest.mark.req("TRUST-F11")
@pytest.mark.req("TOOL-F10")
async def test_firmware_needs_confirmation_then_runs_once(owner):
    token, key = await agent_token(), uuid4().hex
    approval = await confirmed_push(token, key)
    args = {"device_id": "dev_flex_2"}
    done = await call(token, PUSH, args, idempotency_key=key, confirmation_id=approval)
    assert done["result"] == {"device_id": "dev_flex_2", "status": "updated", "firmware": "4.3"}
    # A replay returns the stored result without running again.
    await owner.execute("UPDATE mock_devices SET firmware='4.1' WHERE device_id='dev_flex_2'")
    assert await call(token, PUSH, args, idempotency_key=key, confirmation_id=approval) == done
    assert await owner.fetchval("SELECT firmware FROM mock_devices WHERE device_id='dev_flex_2'") == "4.1"
    rows = await owner.fetch(
        "SELECT policy_decision, result_status FROM tool_call_records ORDER BY created_at"
    )
    assert [tuple(r) for r in rows] == [
        ("confirm", "confirmation_required"),
        ("allow", "success"),
        ("allow", "replayed"),
    ]


@pytest.mark.req("TRUST-F11")
async def test_confirmation_cannot_be_forged_or_reused(owner):
    token, key = await agent_token(), uuid4().hex
    ask = await call(token, PUSH, {"device_id": "dev_flex_2"}, idempotency_key=key)
    path = f"/v1/requests/{ask['request_id']}:decide"
    assert (await post(APPROVAL, path, token, decision="approved")).status_code == 403  # the agent itself
    assert (await post(APPROVAL, path, await user_token("usr_leo"), decision="approved")).status_code == 404
    pending = await call(
        token, PUSH, {"device_id": "dev_flex_2"}, idempotency_key=key, confirmation_id=ask["request_id"]
    )
    assert pending["outcome"] == "confirmation_required"
    await post(APPROVAL, path, await user_token(), decision="approved")
    other = await call(
        token, PUSH, {"device_id": "dev_mini_1"}, idempotency_key=key, confirmation_id=ask["request_id"]
    )
    assert other == {"outcome": "denied", "reasons": ["confirmation_is_for_another_action"]}


async def test_definition_tightens_t2_and_fourth_push_is_denied(owner):
    token = await agent_token()
    out = await call(
        token, "merchant-devices.restart_device", {"device_id": "dev_flex_2"}, idempotency_key=uuid4().hex
    )
    assert out["outcome"] == "confirmation_required"
    for _ in range(3):
        key = uuid4().hex
        approval = await confirmed_push(token, key)
        out = await call(
            token, PUSH, {"device_id": "dev_flex_2"}, idempotency_key=key, confirmation_id=approval
        )
        assert out["outcome"] == "success"
    out = await call(token, PUSH, {"device_id": "dev_flex_2"}, idempotency_key=uuid4().hex)
    assert out == {"outcome": "denied", "reasons": ["daily_limit"]}


@pytest.mark.req("TOOL-F04")
async def test_bad_arguments_never_reach_policy_or_the_server(owner):
    token = await agent_token()
    for args in ({"device_id": "../deposits"}, {}, {"device_id": "dev_flex_2", "force": True}):
        assert (await call(token, PUSH, args, idempotency_key=uuid4().hex))["outcome"] == "invalid_arguments"
    assert (await call(token, PUSH, {"device_id": "dev_flex_2"}))["outcome"] == "invalid_arguments"  # no key
    assert (
        await owner.fetchval("SELECT count(*) FROM tool_call_records WHERE policy_decision IS NOT NULL") == 0
    )


@pytest.mark.req("TOOL-F07")
async def test_idempotency_conflict_and_concurrent_calls(owner):
    token, key = await agent_token(), uuid4().hex
    case = "merchant-cases.create_risk_case"
    await owner.execute("UPDATE mock_cases SET status='resolved'")  # an open case would be returned again
    before = await owner.fetchval("SELECT count(*) FROM mock_cases")
    outs = await asyncio.gather(
        *(call(token, case, {"summary": "held deposit"}, idempotency_key=key) for _ in range(5))
    )
    assert {o["outcome"] for o in outs} <= {"success", "in_progress"}
    assert await owner.fetchval("SELECT count(*) FROM mock_cases") == before + 1
    clash = await call(token, case, {"summary": "something else"}, idempotency_key=key)
    assert clash["outcome"] == "idempotency_conflict"


async def test_internal_risk_score_is_dropped_and_records_are_redacted(owner):
    token = await agent_token()
    out = await call(token, "merchant-payments.get_deposit_status")
    assert out["result"]["status"] == "HELD" and "0.71" not in json.dumps(out)
    await call(
        token,
        "merchant-cases.create_support_case",
        {"summary": "account 000123456789"},
        idempotency_key=uuid4().hex,
    )
    assert (
        await owner.fetchval(
            "SELECT count(*) FROM tool_call_records WHERE redacted_inputs::text LIKE '%000123456789%'"
        )
        == 0
    )


async def test_gateway_requires_an_agent_acting_for_a_user():
    for token in (await user_token(), "nonsense"):
        with pytest.raises(BaseException):  # noqa: B017 - transport wraps it in an exception group
            await mcp(token, lambda c: c.list_tools())


@pytest.mark.req("REG-F01")
@pytest.mark.req("OPS-F02")
async def test_registry_rules():
    admin = await user_token("usr_admin", None)
    definition = {
        "metadata": {
            "name": "x-agent",
            "org_id": "org_demo",
            "owner_team": "a",
            "accountable_user": "b",
            "cost_center": "c",
        },
        "risk": {"tier": "L1"},
        "tools": [],
    }
    path = "/v1/agents/versions"
    assert (
        await post(REGISTRY, path, await user_token(), semver="1", definition=definition)
    ).status_code == 403
    for field in ("owner_team", "cost_center"):
        bad = definition | {"metadata": definition["metadata"] | {field: ""}}
        assert (await post(REGISTRY, path, admin, semver="1", definition=bad)).status_code == 422
    unknown = definition | {"tools": ["no.such_tool"]}
    assert (await post(REGISTRY, path, admin, semver="1", definition=unknown)).status_code == 422
    r = await exchange(await user_token(), agent_version_id="ver_unregistered")
    assert r.status_code == 403


@pytest.mark.req("TOOL-F01")
def test_other_services_cannot_reach_mcp_servers_directly():
    probe = "import socket; socket.create_connection(('{}', 8000), 3)"

    def run(host):
        return subprocess.run(
            [
                "docker",
                "compose",
                "-p",
                "agent-platform-test",
                "exec",
                "-T",
                "identity-service",
                "python",
                "-c",
                probe.format(host),
            ],
            capture_output=True,
        ).returncode

    assert run("mcp-gateway") == 0
    assert run("merchant-devices") != 0


@pytest.mark.req("INFRA-F02")
async def test_seed_is_idempotent(owner):
    # make integration seeds twice before the tests run.
    assert (
        await owner.fetchval(
            "SELECT count(*) FROM agent_versions JOIN agents USING (org_id, agent_id) WHERE org_id='org_demo' AND stage='live' AND name LIKE 'merchant-support%'"
        )
        == 3
    )
    assert (
        await owner.fetchval("SELECT count(*) FROM mock_devices WHERE subtenant_id='mer_maria_bakery'") == 3
    )


@pytest.mark.req("TOOL-F07")
async def test_zz_redis_down_refuses_writes_but_allows_reads():
    compose = ["docker", "compose", "-p", "agent-platform-test"]
    token = await agent_token()
    await asyncio.to_thread(
        subprocess.run, [*compose, "stop", "-t", "1", "redis"], check=True, capture_output=True
    )
    try:
        write = await call(
            token,
            "merchant-cases.create_support_case",
            {"summary": "while down"},
            idempotency_key=uuid4().hex,
        )
        assert write["outcome"] == "unavailable"
        assert (await call(token, "merchant-devices.get_device_health"))["outcome"] == "success"
    finally:
        await asyncio.to_thread(subprocess.run, [*compose, "start", "redis"], check=True, capture_output=True)


@pytest.mark.req("TRUST-F04")
async def test_guardrail_checks_are_logged_without_the_value(owner):
    base, token = url("PORT_GUARDRAIL", 18006), await agent_token()
    body = {
        "checkpoint": "input",
        "agent_version_id": "ver_x",
        "org_id": "org_demo",
        "content": {"text": "acct 000123456789"},
    }
    r = await post(base, "/v1/check", token, **body)
    assert r.json()["content"]["text"] == "acct [ACCOUNT]"
    row = await owner.fetchrow(
        "SELECT action, findings FROM guardrail_events WHERE event_id=$1", r.json()["event_id"]
    )
    assert row["action"] == "mask" and "000123456789" not in row["findings"]
    assert (await post(base, "/v1/check", token, **(body | {"org_id": "org_other"}))).status_code == 403
