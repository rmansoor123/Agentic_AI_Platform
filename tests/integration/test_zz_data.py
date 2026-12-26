"""Who can read what in the database, and how customer data is forgotten (M3). Runs last: the scan covers every test."""

import asyncio
import os
from uuid import uuid4

import asyncpg
import pytest
import yaml
from common.vault import SEALED, seal

from scripts.migrate import RIGHTS, matrix
from scripts.scan_pii import SSN, database, leaks, plant, scan
from tests.integration.test_bakery import CHANNEL, owner, stored, talk  # noqa: F401
from tests.integration.test_decisions import DEFINITION
from tests.integration.test_isolation import get
from tests.integration.test_memory import MEMORY, add, clean, learned, search  # noqa: F401
from tests.integration.test_tools import IDENTITY, PG, REGISTRY, agent_token, post, user_token
from tests.integration.test_trust import SKIP, acting, admin, verified_admin

pytestmark = pytest.mark.integration


@pytest.mark.req("XC-SEC-03")
async def test_each_login_has_exactly_the_documented_rights(owner):  # noqa: F811
    rows = await owner.fetch(
        "SELECT grantee, table_schema AS s, table_name AS t, privilege_type AS p FROM information_schema.role_table_grants"
        " WHERE table_schema IN ('public','checkpoints','sandbox') AND (grantee LIKE 'svc\\_%' OR grantee IN ('platform_app','PUBLIC'))"
    )
    has = {(r["grantee"], r["t"] if r["s"] == "public" else f"{r['s']}.*", r["p"]) for r in rows}
    wanted = {
        (f"svc_{service}", target, RIGHTS[x])
        for service, rights in matrix().items()
        for target, letters in rights.items()
        if letters != "X"
        for x in letters
    }
    assert has == wanted
    risky = "SELECT rolname FROM pg_roles WHERE (rolname LIKE 'svc\\_%' OR rolname='platform_app') AND (rolsuper OR rolbypassrls)"
    assert await owner.fetch(risky) == []
    assert not await owner.fetchval("SELECT rolcanlogin FROM pg_roles WHERE rolname='platform_app'")


@pytest.mark.req("XC-SEC-03")
async def test_a_stolen_login_opens_only_its_own_tables():
    async def try_(service, sql):
        c = await asyncpg.connect(f"postgresql://svc_{service}:{os.environ[f'DB_PW_{service.upper()}']}@{PG}")
        try:
            async with c.transaction():
                await c.execute("SELECT set_config('app.org_id', 'org_demo', true)")
                return await c.fetch(sql)
        finally:
            await c.close()

    assert await try_("identity", "SELECT 1 FROM users")
    for service, sql in (
        ("guardrail", "SELECT 1 FROM messages"),
        ("mcp", "SELECT 1 FROM users"),
        ("eval", "SELECT 1 FROM users"),
        ("finops", "SELECT 1 FROM tenant_keys"),
        ("policy", "DELETE FROM policy_decisions"),
        ("channel", "SELECT * FROM purge_expired()"),
        ("memory", "SELECT 1 FROM checkpoints.checkpoints"),
    ):
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await try_(service, sql)
    # Services that grade or audit conversations may read messages and wrapped keys. Without TENANT_KEK, which is not in
    # the database, a stolen login of theirs still sees only sealed text.
    for service in ("eval", "audit"):
        seen = await try_(
            service,
            "SELECT content FROM messages m JOIN runs r USING (org_id, trace_id) WHERE r.user_id='usr_maria'",
        )
        assert seen and all(SEALED.fullmatch(r["content"]) for r in seen)


@pytest.mark.req("MEM-F08")
async def test_an_agent_reads_only_the_memory_types_in_its_definition(clean):  # noqa: F811
    for kind in ("procedural", "semantic"):
        await add(f"Ask before calling about ovens ({kind})", type=kind)
    definition = yaml.safe_load(DEFINITION)
    definition["metadata"]["name"] = f"t-{uuid4().hex[:8]}"
    found = {}
    for semver, types in (("1", ["semantic"]), ("2", ["semantic", "procedural"])):
        definition["memory"]["types"] = types
        r = await post(
            REGISTRY,
            "/v1/agents/versions",
            await verified_admin(),
            semver=semver,
            definition=definition,
            bypass_reason=SKIP,
        )
        token = await acting(r.json()["version_id"])
        found[semver] = await search(token, "calling about ovens", types=["semantic", "procedural"])
    assert "procedural" not in "".join(found["1"]) and "semantic" in "".join(found["1"])
    assert "procedural" in "".join(found["2"])


@pytest.mark.req("MEM-F09")
async def test_forgetting_a_person_also_stops_what_is_still_being_learned(clean):  # noqa: F811
    await add("Maria prefers text messages")
    await add("Closed on Mondays", scope="subtenant", scope_id="mer_maria_bakery")
    await clean.execute("UPDATE memories SET source_user='usr_maria' WHERE scope='subtenant'")
    await add("Leo prefers email", scope_id="usr_leo")
    _, ids = await talk("Hi. Our bakery is closed on Sundays.")
    r = await post(MEMORY, "/v1/memories:forget", await user_token(), user_id="usr_maria")
    assert r.status_code == 200 and r.json()["deleted"] >= 2
    await learned(clean, ids)
    assert await stored(clean, "SELECT content FROM memories") == ["Leo prefers email"]
    assert (
        await post(MEMORY, "/v1/memories:forget", await user_token(), user_id="usr_leo")
    ).status_code == 403
    entry = "SELECT count(*) FROM audit_log WHERE kind='audit_events' AND payload->>'kind'='memory.forgotten'"
    assert await clean.fetchval(entry) >= 1


async def until_gone(db, sql, *args):
    async with asyncio.timeout(45):
        while await db.fetchval(sql, *args):  # noqa: ASYNC110
            await asyncio.sleep(1)


@pytest.mark.req("MEM-F09")
async def test_expired_memories_are_deleted_and_others_kept(clean):  # noqa: F811
    old, new = await add("Old note about flour"), await add("New note about sugar")
    await clean.execute("UPDATE memories SET expires_at=now() - interval '1 second' WHERE memory_id=$1", old)
    await clean.execute("UPDATE memories SET expires_at=now() + interval '1 day' WHERE memory_id=$1", new)
    assert await search(await agent_token(), "note") == ["New note about sugar"]
    await until_gone(clean, "SELECT count(*) FROM memories WHERE memory_id=$1", old)
    assert await clean.fetchval("SELECT count(*) FROM memories WHERE memory_id=$1", new) == 1


@pytest.mark.req("MEM-F09")
@pytest.mark.req("TRUST-F23")
async def test_destroying_a_merchants_key_makes_their_data_unreadable(clean):  # noqa: F811
    shop, user, secret = f"mer_{uuid4().hex[:8]}", f"usr_{uuid4().hex[:8]}", f"flour{uuid4().hex[:8]}"
    await clean.execute(
        "INSERT INTO subtenants (org_id, subtenant_id, type, region) VALUES ('org_demo',$1,'merchant','US')",
        shop,
    )
    await clean.execute(
        "INSERT INTO users (org_id, user_id, email, roles, subtenant_ids) VALUES ('org_demo',$1,$1,'{merchant_owner}',$2)",
        user,
        [shop],
    )
    person = await user_token(user, shop)
    ids = (await post(CHANNEL, "/v1/messages", person, text=f"asdf {secret}", channel="web_chat")).json()
    path = f"/v1/sessions/{ids['session_id']}/messages"
    async with asyncio.timeout(60):
        while len((await get(CHANNEL, path, person)).json()) < 2:  # noqa: ASYNC110
            await asyncio.sleep(0.5)
    await add(f"Buys {secret}", scope_id=user, subtenant=shop)
    assert (
        secret in (await get(CHANNEL, path, person)).text
        and secret in (await get(MEMORY, "/v1/memories", person)).text
    )
    raw = "SELECT content FROM messages WHERE session_id=$1 AND role='user'"
    kept = await clean.fetchval(raw, ids["session_id"])
    assert secret not in kept and await stored(clean, raw, ids["session_id"]) == [f"asdf {secret}"]

    boss, request = await admin(), {"subtenant_id": shop, "reason": "the merchant left"}
    r = await post(IDENTITY, "/v1/tenant-keys:destroy", boss, **request)
    assert (r.status_code, r.json()["code"]) == (403, "STEP_UP_REQUIRED")
    assert (await post(IDENTITY, "/v1/tenant-keys:destroy", person, **request)).status_code == 403
    boss = (await post(IDENTITY, "/v1/dev/step-up", boss, code="000000")).json()["access_token"]
    assert (await post(IDENTITY, "/v1/tenant-keys:destroy", boss, **request)).status_code == 200

    assert (await get(CHANNEL, path, person)).status_code == 404
    assert await clean.fetchval(raw, ids["session_id"]) == kept  # still there, but nothing can open it
    r = await post(CHANNEL, "/v1/messages", person, text="hello again", channel="web_chat")
    assert r.status_code == 403
    await until_gone(clean, "SELECT count(*) FROM memories WHERE subtenant_id=$1", shop)
    await until_gone(
        clean, "SELECT count(*) FROM checkpoints.checkpoints WHERE thread_id=$1", f"org_demo:{ids['run_id']}"
    )
    assert (
        await get(CHANNEL, "/v1/notifications", await user_token())
    ).status_code == 200  # others are unaffected


@pytest.mark.req("TRUST-F21")
@pytest.mark.req("XC-SEC-01")
async def test_made_up_private_numbers_are_in_no_store():
    assert await scan(await plant()) == []


@pytest.mark.req("XC-SEC-01")
async def test_the_scan_finds_a_number_hidden_inside_sealed_text(owner):  # noqa: F811
    assert list(leaks(await database("platform"))) == []
    async with owner.transaction():
        sealed = await seal(owner, "org_demo", "mer_maria_bakery", f"my number is {SSN}")
        await owner.execute(
            "INSERT INTO feedback_events (org_id, event_id, trace_id, user_id, type, value)"
            " VALUES ('org_demo','evr_leak','trc_leak','usr_maria','correction',$1)",
            sealed,
        )
    try:
        assert len(list(leaks(await database("platform")))) == 1
    finally:
        await owner.execute("DELETE FROM feedback_events WHERE event_id='evr_leak'")
