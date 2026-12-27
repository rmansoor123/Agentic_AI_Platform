"""A second organization, in the EU, with the same pack: installed without code changes, with its own agents, rules, budget and
keys, and with nothing that crosses over in either direction (PACK-F02, XC-TEN-03, XC-TEN-04, XC-TEN-05, GW-F05, MEM-N02)."""

import asyncio
import json
import os
import subprocess
import sys
import time
from uuid import uuid4

import httpx
import pytest

from tests.integration.test_bakery import CHANNEL, RUNTIME, owner  # noqa: F401
from tests.integration.test_tools import APPROVAL, EVAL_URL, IDENTITY, REGISTRY, call, exchange, post, url

pytestmark = pytest.mark.integration
PROVISIONING, MEMORY = url("PORT_PROVISIONING", 18017), url("PORT_MEMORY", 18012)
CONTEXT, KNOWLEDGE = url("PORT_CONTEXT", 18008), url("PORT_KNOWLEDGE", 18011)
MODEL, AUDIT, FINOPS = url("PORT_MODEL", 18007), url("PORT_AUDIT", 18013), url("PORT_FINOPS", 18014)
BETA, CAFE, DEMO, BAKERY = "org_beta", "mer_beta_cafe", "org_demo", "mer_maria_bakery"
HEALTH = "merchant-devices.get_device_health"


async def sign_in(org, user, subtenant=None, verified=False):
    r = await post(IDENTITY, "/v1/dev/token", org_id=org, user_id=user, subtenant_id=subtenant)
    assert r.status_code == 200, r.text
    token = r.json()["access_token"]
    if verified:
        token = (await post(IDENTITY, "/v1/dev/step-up", token, code="000000")).json()["access_token"]
    return token


async def send(method, base, path, token, body=None):
    async with httpx.AsyncClient(timeout=200) as c:
        return await c.request(method, base + path, json=body, headers={"Authorization": f"Bearer {token}"})


def pack(action, *args, code=0):
    """The same command an administrator uses. It is a process of its own, so nothing here can help it along."""
    out = subprocess.run(
        [sys.executable, "-m", "scripts.pack", action, "merchant", "--org", BETA, *args],
        capture_output=True, text=True, timeout=280, env=os.environ | {"PYTHONPATH": "libs:."},
    )  # fmt: skip
    assert out.returncode == code, out.stdout + out.stderr
    return json.loads(out.stdout) if code == 0 else out.stderr


@pytest.fixture(scope="module")
def beta():
    return pack("install", "--budget", "merchant-support=50")


async def agents_of(org):
    return {
        a["name"]: a
        for a in (await send("GET", REGISTRY, "/v1/agents", await sign_in(org, "usr_admin"))).json()
    }


async def as_agent(org, user, subtenant, name="merchant-support"):
    token = await sign_in(org, user, subtenant)
    r = await exchange(token, agent_version_id=(await agents_of(org))[name]["version_id"])
    return r.json()["access_token"]


async def ask(org, user, subtenant, text, seconds=100):
    """No agent is named: the organization's own default answers."""
    token = await sign_in(org, user, subtenant)
    r = await post(CHANNEL, "/v1/messages", token, text=text, channel="web_chat")
    assert r.status_code == 202, r.text
    ids, answer, event = r.json(), "", None
    async with asyncio.timeout(seconds), httpx.AsyncClient(timeout=seconds) as c:
        headers = {"Authorization": f"Bearer {token}"}
        async with c.stream("GET", f"{CHANNEL}/v1/streams/{ids['session_id']}", headers=headers) as stream:
            async for line in stream.aiter_lines():
                if line.startswith("event: "):
                    event = line[7:]
                elif line.startswith("data: "):
                    answer += json.loads(line[6:]).get("text", "") if event == "token" else ""
                    if event == "done":
                        return answer, ids
    raise AssertionError("stream ended early")


@pytest.mark.req("PACK-F02")
@pytest.mark.req("XC-TEN-03")
async def test_the_pack_works_in_another_organization(beta, owner):  # noqa: F811
    assert beta["status"] == "installed" and {a["status"] for a in beta["agents"].values()} == {"done"}
    assert beta["held_documents"] == [], "a document of our own pack looks like an attack"
    mine, theirs = await agents_of(BETA), await agents_of(DEMO)
    assert set(beta["agents"]) <= set(mine)
    assert not {a["version_id"] for a in mine.values()} & {a["version_id"] for a in theirs.values()}
    version = mine["merchant-support"]["version_id"]
    d = (await send("GET", REGISTRY, f"/v1/versions/{version}", await sign_in(BETA, "usr_admin"))).json()[
        "definition"
    ]
    assert (d["models"]["residency"], d["budgets"]["monthly_usd"]) == ("EU", 50)
    answer, ids = await ask(BETA, "usr_bea", CAFE, "What does error E-204 on my reader mean?")
    assert "pair" in answer.lower(), answer
    rows = await owner.fetch("SELECT model, org_id FROM cost_records WHERE trace_id=$1", ids["trace_id"])
    assert rows and {r["org_id"] for r in rows} == {BETA} and not any("gpt" in r["model"] for r in rows)
    # Installing the same version again changes nothing.
    again = pack("install")
    assert again["status"] == "installed" and not any(a["changed"] for a in again["agents"].values())


@pytest.mark.req("XC-TEN-03")
@pytest.mark.req("MEM-N02")
async def test_nothing_of_one_organization_can_be_read_from_the_other(beta, owner):  # noqa: F811
    """Everything that has an address, tried by the other side's administrator, who may read all of their own."""
    answer, bakery = await ask(DEMO, "usr_maria", BAKERY, "What does error E-204 on my reader mean?")
    secret = f"the spare key is under pot {uuid4().hex[:8]}"
    admin = await sign_in(DEMO, "usr_admin")
    r = await post(
        MEMORY,
        "/v1/memories",
        admin,
        text=secret,
        scope="subtenant",
        scope_id=BAKERY,
        type="semantic",
        subtenant_id=BAKERY,
    )
    assert r.status_code == 201, r.text
    memory = r.json()["memory_id"]
    version = (await agents_of(DEMO))["merchant-support"]["version_id"]
    prv = await owner.fetchval("SELECT run_id FROM provisioning_runs WHERE org_id=$1 LIMIT 1", DEMO)
    request = await owner.fetchval("SELECT request_id FROM approval_requests WHERE org_id=$1 LIMIT 1", DEMO)
    places = [
        (REGISTRY, f"/v1/versions/{version}"), (PROVISIONING, f"/v1/runs/{prv}"), (AUDIT, f"/v1/traces/{bakery['trace_id']}/evidence"),
        (RUNTIME, f"/v1/runs/{bakery['run_id']}"), (CHANNEL, f"/v1/sessions/{bakery['session_id']}/messages"),
    ]  # fmt: skip
    if request:
        places.append((APPROVAL, f"/v1/requests/{request}"))
    outsider, thief = await sign_in(BETA, "usr_admin", verified=True), await sign_in(BETA, "usr_bea", CAFE)
    for base, path in places:
        for token in (outsider, thief):
            r = await send("GET", base, path, token)
            assert r.status_code in (403, 404) or not r.json(), f"{path}: {r.status_code} {r.text[:200]}"
    # Lists: the same call answers both sides, and never with the other's rows.
    ids = {memory, version, prv, bakery["trace_id"], bakery["session_id"], secret, BAKERY, DEMO}
    lists = [
        (REGISTRY, "agents"), (REGISTRY, "tools"), (REGISTRY, "kill-switch"), (REGISTRY, "reviews/pending"), (PROVISIONING, "runs"),
        (PROVISIONING, "intakes"), (PROVISIONING, "packs"), (PROVISIONING, "organization"), (CONTEXT, "prompts"), (KNOWLEDGE, "collections"),
        (EVAL_URL, "datasets"), (EVAL_URL, "experiments"), (MEMORY, "memories"), (AUDIT, "interactions"), (FINOPS, "incidents"),
        (FINOPS, "portfolio"), (FINOPS, "showback"),
    ]  # fmt: skip
    for base, path in lists:
        r = await send("GET", base, f"/v1/{path}", outsider)
        assert r.status_code == 200, f"{path}: {r.status_code} {r.text[:200]}"
        assert not [i for i in ids if i and i in r.text], f"{path} shows another organization"
    # Changes.
    assert (
        await send("PATCH", MEMORY, f"/v1/memories/{memory}", outsider, {"text": "changed by a stranger"})
    ).status_code == 404
    assert (await send("DELETE", MEMORY, f"/v1/memories/{memory}", outsider)).status_code == 404
    assert (await post(REGISTRY, f"/v1/versions/{version}/traffic", outsider, percent=100)).status_code in (
        403,
        404,
    )
    assert (await exchange(thief, agent_version_id=version)).status_code in (403, 404)
    r = await post(
        CHANNEL, "/v1/messages", thief, text="hi", channel="web_chat", session_id=bakery["session_id"]
    )
    assert r.status_code == 404
    # An agent there finds neither the memory nor the devices, even with the same words.
    agent = await as_agent(BETA, "usr_bea", CAFE)
    r = await post(MEMORY, "/v1/memories:search", agent, query=secret)
    assert r.status_code == 200 and secret not in r.text
    seen = json.dumps(await call(agent, HEALTH))
    assert "dev_beta_1" in seen and "dev_flex" not in seen
    # And the rightful administrator does see it.
    maria = await sign_in(DEMO, "usr_maria", BAKERY)
    assert secret in (await send("GET", MEMORY, "/v1/memories", maria)).text
    assert secret not in (await send("GET", MEMORY, "/v1/memories", thief)).text


@pytest.mark.req("XC-TEN-03")
async def test_the_database_itself_keeps_every_table_apart(beta, owner):  # noqa: F811
    tables = [
        r["t"]
        for r in await owner.fetch(
            "SELECT c.oid::regclass::text AS t FROM pg_class c JOIN pg_attribute a ON a.attrelid=c.oid AND a.attname='org_id'"
            " WHERE c.relkind IN ('r','p') AND c.relnamespace='public'::regnamespace"
        )
    ]
    assert len(tables) > 40
    bare = await owner.fetch(
        "SELECT oid::regclass::text AS t FROM pg_class WHERE oid::regclass::text = ANY($1) AND NOT relrowsecurity",
        tables,
    )
    assert not bare
    both = 0
    async with owner.transaction():
        await owner.execute("CREATE ROLE looks_at_everything NOLOGIN")
        await owner.execute("GRANT USAGE ON SCHEMA public TO looks_at_everything")
        await owner.execute("GRANT SELECT ON ALL TABLES IN SCHEMA public TO looks_at_everything")
        for table in tables:
            orgs = await owner.fetchval(
                f"SELECT count(DISTINCT org_id) FROM {table} WHERE org_id IN ('{BETA}','{DEMO}')"
            )
            await owner.execute("SET LOCAL ROLE looks_at_everything")
            await owner.execute("SELECT set_config('app.org_id', $1, true)", BETA)
            seen = {r["org_id"] for r in await owner.fetch(f"SELECT DISTINCT org_id FROM {table}")}
            await owner.execute("RESET ROLE")
            assert seen <= {BETA}, table
            both += orgs == 2
        await owner.execute("DROP OWNED BY looks_at_everything")
        await owner.execute("DROP ROLE looks_at_everything")
    assert both >= 15, "too few tables had rows of both to prove anything"


@pytest.mark.req("XC-TEN-03")
async def test_rules_and_budget_belong_to_one_organization(beta, owner):  # noqa: F811
    admin = await sign_in(BETA, "usr_admin", verified=True)
    assert (
        await send("PATCH", PROVISIONING, "/v1/organization", await sign_in(BETA, "usr_admin"), {})
    ).status_code == 403
    typo = await send(
        "PATCH", PROVISIONING, "/v1/organization", admin, {"denied_tools": ["merchant-devices.no_such"]}
    )
    assert typo.status_code == 422 or typo.json()["code"] == "INVALID_REQUEST"
    beta_agent, demo_agent = await as_agent(BETA, "usr_bea", CAFE), await as_agent(DEMO, "usr_maria", BAKERY)

    async def chat(token):
        r = await post_slow(
            MODEL, "/v1/chat/completions", token, messages=[{"role": "user", "content": "Say hello."}], max_tokens=5,
            metadata={"capability": "classify", "tier": "small", "run_id": f"run_{uuid4().hex}"},
        )  # fmt: skip
        return r.status_code, r.json().get("code")

    try:
        r = await send(
            "PATCH",
            PROVISIONING,
            "/v1/organization",
            admin,
            {"denied_tools": [HEALTH], "monthly_budget_usd": 0},
        )
        assert r.status_code == 200, r.text
        assert (await call(beta_agent, HEALTH)) == {"outcome": "denied", "reasons": ["organization_policy"]}
        assert "dev_flex_1" in json.dumps(await call(demo_agent, HEALTH))
        assert (await chat(beta_agent))[1] == "BUDGET_EXCEEDED"
        assert (await chat(demo_agent))[0] == 200
    finally:
        r = await send(
            "PATCH",
            PROVISIONING,
            "/v1/organization",
            admin,
            {"denied_tools": None, "monthly_budget_usd": None},
        )
    assert (
        "denied_tools" not in r.json()["settings"]
        and r.json()["settings"]["default_agent"] == "merchant-support"
    )
    assert "dev_beta_1" in json.dumps(await call(beta_agent, HEALTH))


async def post_slow(base, path, token, **body):
    return await send("POST", base, path, token, body)


@pytest.mark.req("XC-TEN-05")
@pytest.mark.req("GW-F05")
async def test_an_eu_customer_never_reaches_a_model_in_the_us(beta, owner):  # noqa: F811
    """The model that only runs in the US is in both organizations' lists, so nothing but the rule can keep it away. The judge has
    no other model: in the EU the answer is that none fits, before any provider is called."""
    eu_shop = f"mer_eu_{uuid4().hex[:8]}"
    await owner.execute(
        "INSERT INTO subtenants (org_id, subtenant_id, type, region) VALUES ($1,$2,'merchant','EU')",
        DEMO,
        eu_shop,
    )
    await owner.execute(
        "INSERT INTO users (org_id, user_id, email, roles, subtenant_ids) VALUES ($1,$2,$2,'{merchant_owner}',$3)",
        DEMO, f"usr_{eu_shop}", [eu_shop],
    )  # fmt: skip
    usable = "SELECT count(*) FROM model_catalog WHERE org_id=$1 AND status='active' AND residency='{US}'"
    assert await owner.fetchval(usable, BETA) >= 2

    async def judged(org, user, shop):
        token = await as_agent(org, user, shop, "eval-judge")
        started = time.time()
        r = await post_slow(
            MODEL, "/v1/chat/completions", token, messages=[{"role": "user", "content": "Say hello."}], max_tokens=5,
            metadata={"capability": "judge", "tier": "judge", "run_id": f"run_{uuid4().hex}"},
        )  # fmt: skip
        return r.status_code == 200 or r.json()["detail"], time.time() - started

    refused = "no active model fits this capability, tier, residency and data class"
    # A US customer gets as far as the provider, whether or not that has credit today.
    assert (await judged(DEMO, "usr_maria", BAKERY))[0] in (True, "every model in the fallback chain failed")
    assert (await judged(DEMO, f"usr_{eu_shop}", eu_shop))[0] == refused
    # Stored rows carry the region, and no service can set it to something else.
    db, sid = owner, f"ses_{uuid4().hex}"
    for org, shop, user, region in (
        (BETA, CAFE, "usr_bea", "EU"),
        (DEMO, BAKERY, "usr_maria", "US"),
        (DEMO, eu_shop, f"usr_{eu_shop}", "EU"),
    ):
        tagged = await db.fetchval(
            "INSERT INTO sessions (org_id, session_id, subtenant_id, user_id, channel, agent_name, region)"
            " VALUES ($1,$2,$3,$4,'web_chat','merchant-support','XX') RETURNING region", org, sid + shop, shop, user,
        )  # fmt: skip
        assert tagged == region
    for table in ("memories", "documents", "messages"):
        assert not await db.fetchval(f"SELECT count(*) FROM {table} WHERE org_id=$1 AND region<>'EU'", BETA)


@pytest.mark.req("PACK-F02")
async def test_a_removed_pack_stops_at_once_and_comes_back_without_undoing_an_emergency(beta, owner):  # noqa: F811
    admin = await sign_in(BETA, "usr_admin", verified=True)
    plain = await sign_in(BETA, "usr_admin")
    assert (await post(PROVISIONING, "/v1/packs/merchant/uninstall", plain, reason="a test")).json()[
        "code"
    ] == "STEP_UP_REQUIRED"
    stop = {"level": "agent", "target": "sales-analysis", "reason": "a person stopped this one"}
    assert (await post(REGISTRY, "/v1/kill-switch", admin, active=True, **stop)).status_code == 200
    kept = await owner.fetchval("SELECT count(*) FROM documents WHERE org_id=$1", BETA)
    try:
        pack("uninstall")
        assert not set(await agents_of(BETA)) & set(beta["agents"])
        assert "merchant-support" in await agents_of(DEMO)
        r = await post(
            CHANNEL, "/v1/messages", await sign_in(BETA, "usr_bea", CAFE), text="hello", channel="web_chat"
        )
        assert r.status_code >= 400
        assert await owner.fetchval("SELECT count(*) FROM documents WHERE org_id=$1", BETA) == kept > 10
    finally:
        try:
            back = pack("install")
            running = set(await agents_of(BETA))
        finally:
            started = await post(REGISTRY, "/v1/kill-switch", admin, active=False, **stop)
    assert back["status"] == "installed" and back["agents"]["sales-analysis"]["status"] == "switched off"
    assert set(beta["agents"]) - running == {"sales-analysis"}
    assert started.status_code == 200 and "sales-analysis" in await agents_of(BETA)


@pytest.mark.req("PACK-F02")
async def test_an_older_pack_never_replaces_a_newer_one(beta, owner):  # noqa: F811
    await owner.execute("UPDATE pack_installs SET version='99.0.0' WHERE org_id=$1 AND pack='merchant'", BETA)
    try:
        assert "which is newer" in pack("install", code=1)
    finally:
        await owner.execute(
            "UPDATE pack_installs SET version='0.9.0' WHERE org_id=$1 AND pack='merchant'", BETA
        )
    out = pack("upgrade")
    assert out["status"] == "installed" and out["version"] != "0.9.0"


@pytest.mark.req("XC-TEN-04")
async def test_without_its_keys_an_organization_is_unreadable_for_good(owner):  # noqa: F811
    org, shop, secret = (
        f"org_gone_{uuid4().hex[:8]}",
        "mer_gone",
        "The business is closed on Mondays in winter.",
    )
    await owner.execute("INSERT INTO organizations (org_id, name, region) VALUES ($1,'Leaving','EU')", org)
    await owner.execute(
        "INSERT INTO subtenants (org_id, subtenant_id, type, region) VALUES ($1,$2,'merchant','EU')",
        org,
        shop,
    )
    await owner.execute(
        "INSERT INTO users (org_id, user_id, email, roles) VALUES ($1,'usr_admin','x','{platform_admin}')",
        org,
    )
    await owner.execute(
        "INSERT INTO users (org_id, user_id, email, roles, subtenant_ids) VALUES ($1,'usr_zed','z','{merchant_owner}',$2)",
        org,
        [shop],
    )
    admin, zed = await sign_in(org, "usr_admin", verified=True), await sign_in(org, "usr_zed", shop)
    body = {"text": secret, "scope": "subtenant", "scope_id": shop, "type": "semantic", "subtenant_id": shop}
    r = await post(MEMORY, "/v1/memories", admin, **body)
    assert r.status_code == 201, r.text
    assert secret in (await send("GET", MEMORY, "/v1/memories", zed)).text
    stored = await owner.fetchval("SELECT content FROM memories WHERE org_id=$1", org)
    assert secret not in stored
    destroy = "/v1/organization-keys:destroy"
    reason = {"org_id": org, "reason": "the contract ended"}
    assert (await post(IDENTITY, destroy, await sign_in(org, "usr_admin"), **reason)).json()[
        "code"
    ] == "STEP_UP_REQUIRED"
    assert (await post(IDENTITY, destroy, admin, org_id=DEMO, reason="the wrong one")).status_code == 403
    assert (await post(IDENTITY, destroy, admin, **reason)).status_code == 200
    r = await send("GET", MEMORY, "/v1/memories", zed)
    assert secret not in r.text
    assert not await owner.fetchval(
        "SELECT count(*) FROM tenant_keys WHERE org_id=$1 AND wrapped IS NOT NULL", org
    )
    # Nothing new can be stored either, for this customer or a new one.
    for other in (shop, "mer_gone_2"):
        r = await post(MEMORY, "/v1/memories", admin, **(body | {"subtenant_id": other, "scope_id": other}))
        assert r.status_code in (403, 404), r.text
    assert (
        await owner.fetchval("SELECT count(*) FROM tenant_keys WHERE org_id=$1 AND wrapped IS NOT NULL", DEMO)
        > 0
    )
    assert await owner.fetchval(
        "SELECT count(*) FROM audit_events WHERE org_id=$1 AND kind='organization_keys.destroyed'", org
    ) == 1  # fmt: skip
