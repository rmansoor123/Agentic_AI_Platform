"""Collections, ingestion and hybrid search. Permissions and filters apply inside the query, before ranking."""

import asyncio
import hashlib
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date
from itertools import zip_longest
from typing import Annotated, Any, Literal

from common.auth import Claims, claims_for, require_claims
from common.clients import Services
from common.config import env
from common.errors import PlatformError
from common.service import create_app
from common.tenancy import TenantDB
from fastapi import Depends, FastAPI, File, Form, Header, UploadFile
from pydantic import BaseModel, Field
from telemetry.setup import span

from knowledge_service.rerank import Reranker
from knowledge_service.text import chunk, codes, split_query, to_markdown

db: TenantDB
services: Services
reranker: Reranker
CANDIDATES = 20


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    global db, services, reranker
    reranker = Reranker(env("RERANK_DIR"))
    db, services = await TenantDB.connect(env("DATABASE_URL")), Services(timeout_s=30)
    yield
    await services.close()
    await db.close()


async def ready() -> None:
    await db.ping()


app = create_app("knowledge-service", ready=ready, lifespan=lifespan)
Caller = Annotated[Claims, Depends(require_claims)]
Auth = Annotated[str, Header()]


def admin(claims: Caller) -> Claims:
    if "platform_admin" not in claims.roles or claims.actor:
        raise PlatformError("FORBIDDEN", "platform_admin role required")
    return claims


Admin = Annotated[Claims, Depends(admin)]


async def embed(texts: list[str], token: str) -> tuple[list[str], str]:
    out = await services.call("POST", "MODEL", "/v1/embeddings", token, {"input": texts})
    return [json.dumps(d["embedding"]) for d in out["data"]], out["model"]


class CollectionIn(BaseModel):
    name: str = Field(pattern=r"^[a-z0-9-]+$")
    sensitivity: Literal["public", "internal", "restricted"]
    owner_team: str = Field(min_length=1)
    cost_center: str = Field(min_length=1)


@app.post("/v1/collections", status_code=201)
async def put_collection(c: CollectionIn, claims: Admin) -> dict[str, str]:
    async with db.tx(claims.org_id) as conn:
        await conn.execute(
            "INSERT INTO collections (org_id, name, sensitivity, owner_team, cost_center) VALUES ($1,$2,$3,$4,$5)"
            " ON CONFLICT (org_id, name) DO UPDATE SET sensitivity=$3, owner_team=$4, cost_center=$5, updated_at=now()",
            claims.org_id,
            c.name,
            c.sensitivity,
            c.owner_team,
            c.cost_center,
        )
    return {"name": c.name}


@app.get("/v1/collections")
async def collections(claims: Admin) -> list[dict[str, Any]]:
    """The knowledge catalog: who owns each collection, how much is in it and how fresh it is."""
    async with db.tx(claims.org_id) as conn:
        rows = await conn.fetch(
            "SELECT c.name, c.sensitivity, c.owner_team, c.active_version AS embedding_version,"
            " count(d.doc_id) FILTER (WHERE d.status='current') AS documents, max(d.updated_at) AS last_updated"
            " FROM collections c LEFT JOIN documents d ON (d.org_id, d.collection) = (c.org_id, c.name)"
            " GROUP BY c.org_id, c.name ORDER BY c.name"
        )
    return [dict(r) for r in rows]


async def index(
    conn: Any, org: str, collection: str, doc_id: str, title: str, content: str, version: int, token: str
) -> int:
    parts = chunk(title, content)
    if not parts:
        raise PlatformError("INVALID_REQUEST", "the document has no text")
    vectors, model = await embed([f"{p.header}\n{p.text}" for p in parts], token)
    await conn.execute(
        "DELETE FROM chunks WHERE collection=$1 AND doc_id=$2 AND index_version=$3",
        collection,
        doc_id,
        version,
    )
    await conn.executemany(
        "INSERT INTO chunks (org_id, collection, doc_id, chunk_id, index_version, embedding_model, section, context_header, text, embedding, tsv)"
        " VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10::text::vector,"
        " setweight(to_tsvector('english', $8), 'A') || to_tsvector('english', $9) || setweight(to_tsvector('simple', $11), 'A'))",
        [
            (
                org,
                collection,
                doc_id,
                f"{collection}/{doc_id}#v{version}.{i}",
                version,
                model,
                p.section,
                p.header,
                p.text,
                v,
                codes(p.header + " " + p.text),
            )
            for i, (p, v) in enumerate(zip(parts, vectors, strict=True))
        ],
    )
    return len(parts)


@app.post("/v1/collections/{name}/documents", status_code=201)
async def ingest(
    name: str,
    claims: Admin,
    authorization: Auth,
    file: Annotated[UploadFile, File()],
    doc_id: Annotated[str, Form(pattern=r"^[a-z0-9_-]+$")],
    title: Annotated[str, Form(min_length=1)],
    effective_date: Annotated[date, Form()],
    metadata: Annotated[str, Form()] = "{}",
    status: Annotated[Literal["current", "archived"], Form()] = "current",
    allowed_roles: Annotated[str, Form()] = "",
    subtenant_id: Annotated[str | None, Form()] = None,
) -> dict[str, Any]:
    raw = await file.read()
    try:
        content, meta = (
            await asyncio.to_thread(to_markdown, raw, file.content_type or "text/markdown"),
            json.loads(metadata),
        )
    except Exception as exc:
        raise PlatformError("INVALID_REQUEST", "the document or its metadata could not be read") from exc
    screened = await services.call("POST", "GUARDRAIL", "/v1/check", authorization.split(" ", 1)[1], {
        "checkpoint": "ingest", "agent_version_id": "admin", "org_id": claims.org_id,
        "content": {"data": [title, *(p for p in content.split("\n\n") if p.strip())]},
        "context": {"language": meta.get("language", "en")},
    })  # fmt: skip
    suspect = screened["action"] == "block"
    digest = hashlib.sha256(json.dumps([title, content]).encode()).hexdigest()
    async with db.tx(claims.org_id) as conn:
        version = await conn.fetchval("SELECT active_version FROM collections WHERE name=$1", name)
        if version is None:
            raise PlatformError("NOT_FOUND", "no such collection")
        before = await conn.fetchrow(
            "SELECT content_hash, reviewed_by FROM documents WHERE collection=$1 AND doc_id=$2", name, doc_id
        )
        old, reviewer = (before["content_hash"], before["reviewed_by"]) if before else (None, None)
        if old != digest:
            reviewer = None  # a release covers the exact text that was reviewed
        suspect = suspect and reviewer is None
        roles = [r for r in allowed_roles.split(",") if r]
        await conn.execute(
            "INSERT INTO documents (org_id, collection, doc_id, title, source_uri, content, content_hash, metadata, status, effective_date,"
            " allowed_roles, subtenant_id, quarantined, quarantine_findings, reviewed_by) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15) ON CONFLICT (org_id, collection, doc_id) DO UPDATE SET"
            " title=$4, source_uri=$5, content=$6, content_hash=$7, metadata=$8, status=$9, effective_date=$10, allowed_roles=$11, subtenant_id=$12,"
            " quarantined=$13, quarantine_findings=$14, reviewed_by=$15, updated_at=now()",
            claims.org_id,
            name,
            doc_id,
            title,
            f"kb://{name}/{doc_id}",
            content,
            digest,
            json.dumps(meta),
            status,
            effective_date,
            roles,
            subtenant_id,
            suspect,
            json.dumps(screened["findings"]) if suspect else None,
            reviewer,
        )
        count = 0
        if old != digest:
            count = await index(
                conn, claims.org_id, name, doc_id, title, content, version, authorization.split(" ", 1)[1]
            )
    return {"doc_id": doc_id, "chunks_indexed": count, "quarantined": suspect}


@app.get("/v1/quarantine")
async def quarantine(claims: Admin) -> list[dict[str, Any]]:
    async with db.tx(claims.org_id) as conn:
        rows = await conn.fetch(
            "SELECT collection, doc_id, title, content, quarantine_findings, updated_at FROM documents WHERE quarantined"
        )
    return [dict(r) | {"quarantine_findings": json.loads(r["quarantine_findings"])} for r in rows]


@app.post("/v1/collections/{name}/documents/{doc_id}:release")
async def release(name: str, doc_id: str, claims: Admin) -> dict[str, str]:
    """A person read it and found it harmless. Changing the text later puts it through the check again."""
    async with db.tx(claims.org_id) as conn:
        done = await conn.fetchval(
            "UPDATE documents SET quarantined=false, reviewed_by=$3, updated_at=now()"
            " WHERE collection=$1 AND doc_id=$2 AND quarantined RETURNING 1",
            name,
            doc_id,
            claims.sub,
        )
    if not done:
        raise PlatformError("NOT_FOUND", "no such quarantined document")
    return {"doc_id": doc_id, "status": "released"}


@app.post("/v1/collections/{name}:reindex")
async def reindex(name: str, claims: Admin, authorization: Auth, activate: bool = False) -> dict[str, int]:
    """Build the next index version beside the current one. Queries keep using the old one until activate=true."""
    async with db.tx(claims.org_id) as conn:
        active = await conn.fetchval("SELECT active_version FROM collections WHERE name=$1 FOR UPDATE", name)
        if active is None:
            raise PlatformError("NOT_FOUND", "no such collection")
        target = active + 1
        for d in await conn.fetch("SELECT doc_id, title, content FROM documents WHERE collection=$1", name):
            await index(
                conn,
                claims.org_id,
                name,
                d["doc_id"],
                d["title"],
                d["content"],
                target,
                authorization.split(" ", 1)[1],
            )
        if activate:
            await conn.execute(
                "UPDATE collections SET active_version=$2, updated_at=now() WHERE name=$1", name, target
            )
            await conn.execute("DELETE FROM chunks WHERE collection=$1 AND index_version < $2", name, active)
    return {"active_version": target if activate else active, "built_version": target}


class Search(BaseModel):
    query: str = Field(min_length=1, max_length=1000)
    collections: list[str] | None = None
    filters: dict[str, str] = {}
    top_k: int = Field(default=4, ge=1, le=10)
    index_version: int | None = None
    rewrite: bool = True


SQL = """
WITH allowed AS (
  SELECT c.*, d.title, d.source_uri, d.effective_date FROM chunks c
  JOIN documents d USING (org_id, collection, doc_id) JOIN collections k ON (k.org_id, k.name) = (c.org_id, c.collection)
  WHERE c.collection = ANY($1) AND c.index_version = coalesce($2, k.active_version) AND d.status = $3 AND NOT d.quarantined
    AND (d.allowed_roles = '{}' OR d.allowed_roles && $4) AND (d.subtenant_id IS NULL OR d.subtenant_id = $5)
    AND NOT EXISTS (SELECT 1 FROM jsonb_each_text($6::jsonb) f WHERE d.metadata ? f.key AND d.metadata ->> f.key <> f.value)
), by_vector AS (
  SELECT chunk_id, row_number() OVER (ORDER BY embedding <=> $7::text::vector) AS rank FROM allowed ORDER BY rank LIMIT 20
), by_words AS (
  SELECT chunk_id, row_number() OVER (ORDER BY ts_rank_cd(tsv, q) DESC) AS rank FROM allowed,
    (SELECT to_tsquery('simple', $9) || replace(plainto_tsquery('english', $8)::text, '&', '|')::tsquery AS q) t
  WHERE tsv @@ q ORDER BY rank LIMIT 20
)
SELECT a.chunk_id, a.index_version, a.collection, a.doc_id, a.title, a.section, a.source_uri, a.effective_date, a.context_header, a.text,
  coalesce(1.0 / (60 + v.rank), 0) + coalesce(1.0 / (60 + w.rank), 0) AS fused,
  a.tsv @@ to_tsquery('simple', $9) AS exact_code
FROM allowed a LEFT JOIN by_vector v USING (chunk_id) LEFT JOIN by_words w USING (chunk_id)
WHERE v.rank IS NOT NULL OR w.rank IS NOT NULL ORDER BY fused DESC LIMIT 20
"""


@app.post("/v1/search")
async def search(
    body: Search,
    claims: Annotated[Claims, Depends(claims_for("knowledge.search_knowledge", agents=True))],
    authorization: Auth,
) -> dict[str, Any]:
    token = authorization.split(" ", 1)[1]
    if claims.actor:
        version = await services.call("GET", "REGISTRY", f"/v1/versions/{claims.actor}", token)
        knowledge = version["definition"].get("knowledge", {})
        permitted, filters = knowledge.get("collections", []), body.filters | knowledge.get("filters", {})
    elif "platform_admin" in claims.roles:
        async with db.tx(claims.org_id) as conn:
            permitted = [r["name"] for r in await conn.fetch("SELECT name FROM collections")]
        filters = dict(body.filters)
    else:
        raise PlatformError("FORBIDDEN", "search is available to agents and administrators")
    names = body.collections or permitted
    if claims.actor:
        names = await services.permitted(token, claims, "knowledge_read", names, permitted)
        if not names:
            return {"queries": [], "results": []}
    status = filters.pop("status", "current")
    queries = split_query(body.query) if body.rewrite else [body.query]
    with span(
        "retrieval", "knowledge", **{"collections": names, "query": body.query, "rewritten": queries}
    ) as s:
        vectors, _ = await embed(queries, token)

        async def one(query: str, vector: str) -> list[dict[str, Any]]:
            wanted = codes(query).split()
            async with db.tx(claims.org_id) as conn:
                rows = [
                    dict(r)
                    for r in await conn.fetch(
                        SQL,
                        names,
                        body.index_version,
                        status,
                        claims.roles,
                        claims.subtenant_id,
                        json.dumps(filters),
                        vector,
                        query,
                        " | ".join(wanted) or "codenone",
                    )
                ]
            if rows:
                texts = [f"{r['context_header']}\n{r['text']}" for r in rows]
                for r, score in zip(
                    rows, await asyncio.to_thread(reranker.scores, query, texts), strict=True
                ):
                    r["score"] = float(score)
            # An exact error-code match outranks anything that merely reads similarly.
            rows.sort(key=lambda r: (r["exact_code"], r["score"]), reverse=True)
            if wanted and rows and rows[0]["exact_code"]:
                rows = [
                    r for r in rows if r["exact_code"]
                ]  # an article about another code would only mislead
            return rows

        found = await asyncio.gather(*(one(q, v) for q, v in zip(queries, vectors, strict=True)))
        # Each question gets its best result before any gets its second.
        first: dict[str, dict[str, Any]] = {}
        for r in (r for rank in zip_longest(*found) for r in rank if r):
            first.setdefault(r["chunk_id"], r)
        rows = list(first.values())[: body.top_k]
        s.set_attribute("results", [r["chunk_id"] for r in rows])
    return {
        "queries": queries,
        "results": [
            {
                "chunk_id": r["chunk_id"],
                "index_version": r["index_version"],
                "text": r["text"],
                "score": round(r["score"], 3),
                "citation": {
                    "title": r["title"],
                    "section": r["section"],
                    "uri": r["source_uri"],
                    "last_updated": r["effective_date"].isoformat(),
                },
            }
            for r in rows
        ],
    }


class Rerank(BaseModel):
    query: str = Field(min_length=1, max_length=4000)
    texts: list[str] = Field(max_length=50)


@app.post("/v1/rerank")
async def rerank(body: Rerank, _: Caller) -> dict[str, list[float]]:
    return {"scores": await asyncio.to_thread(reranker.scores, body.query, body.texts) if body.texts else []}
