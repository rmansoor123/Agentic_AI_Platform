"""Reviews by risk tier, the agent's status and its retirement, on the running stack (M6)."""

from uuid import uuid4

import pytest

from tests.integration.test_bakery import owner  # noqa: F401
from tests.integration.test_isolation import get
from tests.integration.test_tools import REGISTRY, call, exchange, post, user_token
from tests.integration.test_trust import HEALTH, SKIP, acting, admin, deploy, named, propose, verified_admin
from tests.integration.test_versions import attach, traffic

pytestmark = pytest.mark.integration


async def register(definition, semver="1", **extra):
    return await post(
        REGISTRY, "/v1/agents/versions", await verified_admin(), semver=semver, definition=definition, **extra
    )


async def say(version, user, role, decision="approved", **extra):
    path = f"/v1/versions/{version}/reviews"
    return await post(REGISTRY, path, await user_token(user, None), role=role, decision=decision, **extra)


async def status(name, to, token=None):
    path = f"/v1/agents/{name}/status"
    return await post(REGISTRY, path, token or await admin(), status=to, reason="a test of the status rules")


def quiet(name):
    """An agent without tools that act."""
    d = named(name)
    d["risk"]["tier"], d["tools"], d["hitl"] = "L1", [HEALTH], {}
    return d


@pytest.mark.req("TRUST-F27")
@pytest.mark.req("DEV-F11")
async def test_an_l3_agent_reaches_nobody_until_security_and_privacy_approve():
    name = f"t-{uuid4().hex[:8]}"
    refused = await register(named(name), bypass_reason=SKIP)  # a reason replaces evals, never reviews
    assert (refused.status_code, refused.json()["code"]) == (403, "POLICY_DENIED")
    version = (await register(named(name))).json()["version_id"]
    assert (await say(version, "usr_sam", "agent-security")).status_code == 404  # not submitted yet
    r = await post(REGISTRY, f"/v1/versions/{version}/submit", await admin())
    assert r.json()["waiting_for"] == ["agent-security", "agent-privacy"]
    assert (await attach(version, "pass")).status_code == 201

    async def blocked():
        plain = await traffic(version, 100)
        forced = await traffic(version, 100, await verified_admin(), bypass_reason=SKIP)
        return plain.status_code == forced.status_code == 403 and "approval" in forced.text

    assert await blocked()
    assert (await say(version, "usr_sam", "agent-privacy")).status_code == 403  # not Sam's role
    assert (await say(version, "usr_maria", "agent-security")).status_code == 403
    assert (await say(version, "usr_sam", "agent-security", "rejected")).status_code == 422  # say why
    r = await say(version, "usr_sam", "agent-security")
    assert r.json()["waiting_for"] == ["agent-privacy"] and await blocked()
    r = await say(version, "usr_priya", "agent-privacy", "rejected", reason="keeps memories too long")
    assert r.json()["waiting_for"] == ["agent-privacy"] and await blocked()
    r = await say(
        version, "usr_priya", "agent-privacy", "approved_with_conditions", conditions="check in March"
    )
    assert r.json()["waiting_for"] == []
    assert (await traffic(version, 100)).status_code == 200


@pytest.mark.req("DEV-F11")
async def test_an_l1_agent_is_approved_at_once_and_that_is_recorded(owner):  # noqa: F811
    version = (await register(quiet(f"t-{uuid4().hex[:8]}"))).json()["version_id"]
    path = f"/v1/versions/{version}/submit"
    for _ in range(2):  # asking twice records it once
        assert (await post(REGISTRY, path, await admin())).json()["waiting_for"] == []
    rows = await owner.fetch("SELECT reviewer, decision FROM agent_reviews WHERE version_id=$1", version)
    assert [tuple(r) for r in rows] == [("policy", "approved")]
    logged = "SELECT count(*) FROM audit_log WHERE kind='agent_reviews' AND payload->>'version_id'=$1"
    assert await owner.fetchval(logged, version) == 1


@pytest.mark.req("TRUST-F27")
async def test_a_lower_tier_on_paper_does_not_skip_the_review():
    name = f"t-{uuid4().hex[:8]}"
    await deploy(named(name))  # L3
    version = (await register(quiet(name), "2")).json()["version_id"]
    r = await post(REGISTRY, f"/v1/versions/{version}/submit", await admin())
    assert (r.json()["tier"], len(r.json()["waiting_for"])) == ("L3", 2)
    pushy = named(f"t-{uuid4().hex[:8]}")
    pushy["risk"]["tier"] = "L1"
    version = (await register(pushy)).json()["version_id"]
    r = await post(REGISTRY, f"/v1/versions/{version}/submit", await admin())
    assert (r.json()["tier"], r.json()["waiting_for"]) == ("L2", ["agent-security"])


@pytest.mark.req("DEV-F11")
async def test_the_reviewer_sees_the_card_and_the_changes():
    name = f"t-{uuid4().hex[:8]}"
    await deploy(named(name))
    changed = named(name)
    changed["budgets"]["monthly_usd"] = 9000
    version = (await register(changed, "2")).json()["version_id"]
    await post(REGISTRY, f"/v1/versions/{version}/submit", await admin())
    sam = await user_token("usr_sam", None)

    async def queue(token):
        rows = (await get(REGISTRY, "/v1/reviews/pending", token)).json()
        return {r["version_id"]: r for r in rows}

    seen = (await queue(sam))[version]
    assert seen["changes"] == [{"path": "budgets.monthly_usd", "was": 2000, "now": 9000}]
    assert "releasing risk holds" in seen["card"]["must_not"]
    assert {"name": "merchant-devices.push_firmware_update", "tier": "T3"} in seen["card"]["tools"]
    await say(version, "usr_sam", "agent-security")
    assert version not in await queue(sam)  # done for Sam, still waiting for Priya
    assert version in await queue(await user_token("usr_priya", None))
    assert (await get(REGISTRY, "/v1/reviews/pending", await user_token())).status_code == 403


@pytest.mark.req("REG-F03")
async def test_status_moves_forward_only_and_production_must_be_earned():
    name = f"t-{uuid4().hex[:8]}"
    version = await propose(named(name))
    assert (await status(name, "production")).status_code == 409  # still a draft
    assert (await status(name, "pilot")).status_code == 403  # nothing in service
    assert (await traffic(version, 100, await verified_admin(), bypass_reason=SKIP)).status_code == 200
    assert (await status(name, "pilot")).status_code == 409  # the first customers made it a pilot
    r = await status(name, "production")
    assert r.status_code == 403 and "evals" in r.text
    await attach(version, "pass")
    assert (await status(name, "production")).status_code == 200
    assert (await status(name, "pilot")).status_code == 409
    assert (await status(name, "retired")).json()["code"] == "STEP_UP_REQUIRED"


@pytest.mark.req("DEV-F05")
@pytest.mark.req("REG-F03")
async def test_a_retired_agent_is_gone_for_good_and_the_audit_shows_it(owner):  # noqa: F811
    name = f"t-{uuid4().hex[:8]}"
    first, second = await deploy(named(name)), await deploy(named(name), "2")
    token = await acting(second)
    assert (await call(token, HEALTH))["outcome"] == "success"
    for _ in range(2):  # repeating it finishes a retirement that was interrupted
        r = await status(name, "retired", await verified_admin())
        assert r.status_code == 200, r.text
    assert (await call(token, HEALTH))["outcome"] == "denied"
    for version in (first, second):
        assert (await exchange(await user_token(), agent_version_id=version)).status_code == 403
        assert (await traffic(version, 100, await verified_admin(), bypass_reason=SKIP)).status_code == 404
    agents = (await get(REGISTRY, "/v1/agents", await admin())).json()
    assert name not in {a["name"] for a in agents}
    assert (await register(named(name), "3")).status_code == 403
    assert (await status(name, "pilot")).status_code == 409
    left = "SELECT count(*) FROM tool_grants WHERE version_id=ANY($1) AND revoked_at IS NULL"
    assert await owner.fetchval(left, [first, second]) == 0
    logged = await owner.fetch(
        "SELECT payload->>'kind' AS kind FROM audit_log WHERE kind='audit_events' AND payload->'detail'->>'agent'=$1",
        name,
    )
    assert sorted(r["kind"] for r in logged) == ["agent.status", "grants.revoked"]
    revoked = "SELECT count(DISTINCT record_id) FROM audit_log WHERE kind='agent_identities' AND record_id=ANY($1) AND payload->>'status'='revoked'"
    assert await owner.fetchval(revoked, [first, second]) == 2


@pytest.mark.req("DEV-F11")
async def test_the_maker_of_a_version_cannot_review_it(owner):  # noqa: F811
    version = (await register(named(f"t-{uuid4().hex[:8]}"))).json()["version_id"]
    await post(REGISTRY, f"/v1/versions/{version}/submit", await admin())
    await owner.execute("UPDATE agent_versions SET created_by='usr_sam' WHERE version_id=$1", version)
    r = await say(version, "usr_sam", "agent-security")
    assert r.status_code == 403 and "somebody else" in r.text
