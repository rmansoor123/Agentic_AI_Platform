"""Search quality and model onboarding, against the real index and models."""

import httpx
import pytest

from tests.integration.test_isolation import get
from tests.integration.test_tools import post, url, user_token
from tests.integration.test_trust import admin
from tests.integration.test_versions import EVAL

pytestmark = pytest.mark.integration
MODEL = url("PORT_MODEL", 18007)


@pytest.mark.req("KNOW-F09")
@pytest.mark.req("KNOW-F11")
async def test_splitting_the_question_finds_more():
    raw, split = [await long_post("/v1/retrieval", rewrite=r) for r in (False, True)]
    assert split["metrics"]["questions"] == 100 and split["dataset"] == "retrieval-golden@v1"
    assert split["metrics"]["recall_at_5"] >= 0.85, split["misses"]
    # With so few articles the top five nearly always hold the answer, so the gain shows in the top three.
    assert split["metrics"]["recall_at_3"] > raw["metrics"]["recall_at_3"], (raw["metrics"], split["metrics"])
    assert split["metrics"]["recall_at_5"] >= raw["metrics"]["recall_at_5"], (
        raw["metrics"],
        split["metrics"],
    )
    assert set(split["index_versions"]) >= {"help-center", "support-runbooks", "merchant-docs"}


async def long_post(path, **body):
    async with httpx.AsyncClient(timeout=180) as c:
        r = await c.post(EVAL + path, json=body, headers={"Authorization": f"Bearer {await admin()}"})
    assert r.status_code == 201, r.text
    return r.json()


NEW = {
    "model_id": "llama-guard3-8b", "provider": "ollama", "provider_version": "sha256:0123456789ab", "tier": "small",
    "capabilities": ["classify"], "residency": ["US"], "allowed_uses": ["internal", "merchant_confidential"], "priority": 1,
}  # fmt: skip


async def propose(**changes):
    return await post(MODEL, "/v1/catalog/models", await admin(), **(NEW | changes))


async def status(model):
    rows = (await get(MODEL, "/v1/catalog/models", await admin())).json()
    return next((r["status"] for r in rows if r["model_id"] == model), None)


@pytest.mark.req("GW-F10")
async def test_a_model_is_unused_until_its_benchmark_passes():
    good = {"model_id": "gpt-5.4-nano-2026-03-17", "provider": "openai", "provider_version": "gpt-5.4-nano-2026-03-17",
            "tier": "trial", "capabilities": ["classify", "extract"]}  # fmt: skip
    assert (
        await propose(**(good | {"provider_version": "gpt-5.4-nano"}))
    ).status_code == 422  # not one exact release
    assert (await propose(model_id="not-configured")).status_code == 422
    assert (await post(MODEL, "/v1/catalog/models", await user_token(), **NEW)).status_code == 403
    for body in (good, {}):
        r = await propose(**body)
        assert (r.status_code, r.json()["status"]) == (201, "candidate"), r.text
    r = await post(
        MODEL, f"/v1/catalog/models/{good['model_id']}/benchmark", await admin(), passed=True, shares={}
    )
    assert r.status_code in (403, 422)  # a person cannot report a pass
    assert await status(good["model_id"]) == "candidate"

    passed = await long_post("/v1/benchmarks", model_id=good["model_id"])
    assert passed["status"] == "active" == await status(good["model_id"]), passed
    # A safety classifier cannot sort messages by topic, whatever its catalog entry claims.
    failed = await long_post("/v1/benchmarks", model_id=NEW["model_id"])
    assert failed["status"] == "rejected" == await status(NEW["model_id"]), failed
    assert (await post(EVAL, "/v1/benchmarks", await admin(), model_id=NEW["model_id"])).status_code == 404
