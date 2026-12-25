import json
import time

import httpx
import pytest

from tests.integration.test_bakery import owner, said, talk  # noqa: F401
from tests.integration.test_tools import agent_token, call, url, user_token

pytestmark = pytest.mark.integration
KNOWLEDGE = url("PORT_KNOWLEDGE", 18011)


async def search(token, query, **extra):
    async with httpx.AsyncClient(timeout=20) as c:
        return await c.post(
            KNOWLEDGE + "/v1/search",
            json={"query": query} | extra,
            headers={"Authorization": f"Bearer {token}"},
        )


async def ingest(admin, doc_id, text, ctype="text/markdown", collection="merchant-docs", **form):
    data = {"doc_id": doc_id, "title": doc_id, "effective_date": "2026-01-01"} | form
    async with httpx.AsyncClient(timeout=30) as c:
        return await c.post(
            f"{KNOWLEDGE}/v1/collections/{collection}/documents",
            data=data,
            files={"file": ("f", text, ctype)},
            headers={"Authorization": f"Bearer {admin}"},
        )


@pytest.mark.req("KNOW-F04")
@pytest.mark.req("KNOW-F07")
@pytest.mark.parametrize("query", ["Flex error E-204", "what does e204 mean"])
async def test_exact_code_comes_first_with_a_citation(query):
    results = (await search(await agent_token(), query)).json()["results"]
    assert {r["citation"]["uri"] for r in results} == {"kb://help-center/kb_e204"}  # and no other code
    assert all(set(r["citation"]) == {"title", "section", "uri", "last_updated"} for r in results)


@pytest.mark.req("KNOW-F04")
async def test_meaning_is_matched_without_shared_words():
    results = (await search(await agent_token(), "gratuity options for customers")).json()["results"]
    assert results[0]["citation"]["uri"] == "kb://help-center/kb_tips"


@pytest.mark.req("KNOW-F05")
async def test_filters_apply_before_ranking():
    results = (await search(await agent_token(), "lector se desconecta", filters={"language": "en"})).json()[
        "results"
    ]
    assert results and not any("kb_es" in r["chunk_id"] for r in results)


@pytest.mark.req("KNOW-F01")
@pytest.mark.req("KNOW-F06")
async def test_restricted_text_is_never_returned(owner):  # noqa: F811
    admin = await user_token("usr_admin", None)
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {admin}"}) as c:
        await c.post(
            KNOWLEDGE + "/v1/collections",
            json={"name": "secret", "sensitivity": "restricted", "owner_team": "r", "cost_center": "r"},
        )
    await ingest(admin, "s1", b"Zebra policy: internal thresholds", collection="secret")
    await ingest(admin, "own", b"Zebra pricing for owners", allowed_roles="merchant_owner")
    await ingest(admin, "other", b"Zebra contract of another merchant", subtenant_id="mer_other")
    try:
        found = lambda r: {x["chunk_id"].split("#")[0] for x in r.json()["results"]}  # noqa: E731
        maria = found(
            await search(await agent_token(), "zebra", collections=["secret", "merchant-docs"], top_k=10)
        )
        leo = found(await search(await agent_token("usr_leo"), "zebra", top_k=10))
        assert "merchant-docs/own" in maria and not maria & {"secret/s1", "merchant-docs/other"}
        assert not leo & {"merchant-docs/own", "secret/s1", "merchant-docs/other"}
        assert (await search(await user_token(), "zebra")).status_code == 403
    finally:
        await owner.execute("DELETE FROM documents WHERE doc_id IN ('s1','own','other')")


@pytest.mark.req("KNOW-F02")
async def test_html_is_chunked_by_section_and_scripts_are_dropped(owner):  # noqa: F811
    admin = await user_token("usr_admin", None)
    html = b"<h1>Guide</h1><script>evil()</script><h2>Quokka setup</h2><p>Plug in the quokka.</p><h2>Other</h2><p>Unrelated.</p>"
    assert (await ingest(admin, "html1", html, "text/html")).json()["chunks_indexed"] == 2
    row = await owner.fetchrow(
        "SELECT context_header, text FROM chunks WHERE doc_id='html1' AND section='Quokka setup'"
    )
    assert row["context_header"] == "html1 > Quokka setup" and "evil" not in row["text"]
    assert (await ingest(admin, "html1", html, "text/html")).json()[
        "chunks_indexed"
    ] == 0  # unchanged: no new embeddings
    await owner.execute("DELETE FROM documents WHERE doc_id='html1'")


@pytest.mark.req("KNOW-F03")
async def test_new_index_version_is_built_beside_the_old_one():
    admin = await user_token("usr_admin", None)
    async with httpx.AsyncClient(timeout=60, headers={"Authorization": f"Bearer {admin}"}) as c:
        out = (await c.post(KNOWLEDGE + "/v1/collections/merchant-docs:reindex")).json()
    assert out["built_version"] == out["active_version"] + 1
    for v in out.values():
        r = (await search(admin, "support hours", collections=["merchant-docs"], index_version=v)).json()[
            "results"
        ]
        assert f"#v{v}." in r[0]["chunk_id"]


@pytest.mark.req("KNOW-F08")
async def test_agent_answers_from_a_cited_article(owner):  # noqa: F811
    out = await call(await agent_token(), "knowledge.search_knowledge", {"query": "E-204"})
    assert out["outcome"] == "success" and out["result"]["results"]
    events, _ = await talk("My reader shows error E-204, what do I do?")
    text, cards = said(events).lower(), [d for e, d in events if e == "card"]
    assert "ten seconds" in text or "10 seconds" in text or "pair" in text, text
    assert any("kb_e204" in c["uri"] for c in cards[0]["citations"]), json.dumps(cards)


async def test_search_is_quick_enough():
    token, times = await agent_token(), []
    for q in ("reader disconnects", "deposit timing", "printer blank", "add staff"):
        t = time.monotonic()
        await search(token, q)
        times.append(time.monotonic() - t)
    print("search seconds", [round(t, 2) for t in times])
    assert sorted(times)[2] < 2  # the 300 ms target is measured in M9
