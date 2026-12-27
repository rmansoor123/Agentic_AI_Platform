"""Puts what a pack carries into the services that own it. Every step can be repeated."""

import asyncio

import httpx
from common.clients import Services
from common.config import env
from common.errors import PlatformError
from schemas.pack import Pack

Target = tuple[str, str]  # a switch: level and name


def numbers(version: str) -> tuple[int, ...]:
    return tuple(map(int, version.split(".")))


async def register_tools(services: Services, pack: Pack, token: str) -> list[str]:
    """The servers that a security reviewer still has to approve. Without that the registry refuses their tools."""
    waiting = []
    for server in pack.servers():
        try:
            for tool in server["tools"]:
                await services.call("PUT", "REGISTRY", "/v1/tools", token, tool)
        except PlatformError as exc:
            if exc.code != "POLICY_DENIED":
                raise
            waiting.append(server["server_url"])
    return waiting


async def load(services: Services, pack: Pack, token: str) -> list[str]:
    """The documents that wait for a person."""
    held = []
    for prompt in pack.prompts():
        await services.call("POST", "CONTEXT", "/v1/prompts", token, prompt)
    for name, k in pack.manifest.knowledge.items():
        body = {"name": name} | k.model_dump(exclude={"data_class"})
        await services.call("POST", "KNOWLEDGE", "/v1/collections", token, body)
        held += await documents(pack, name, token)
    for dataset in pack.datasets():
        await services.call("POST", "EVAL", "/v1/datasets", token, dataset)
    return held


async def documents(pack: Pack, collection: str, token: str) -> list[str]:
    """The documents that the injection check holds back. Agents do not find them until a person releases them."""
    async with httpx.AsyncClient(timeout=60, headers={"Authorization": f"Bearer {token}"}) as c:

        async def one(doc: dict[str, str]) -> bool:
            form = {k: v for k, v in doc.items() if k != "text"}
            file = (f"{doc['doc_id']}.md", doc["text"].encode(), "text/markdown")
            url = f"{env('KNOWLEDGE_URL')}/v1/collections/{collection}/documents"
            try:
                r = await c.post(url, data=form, files={"file": file})
            except httpx.HTTPError as exc:
                raise PlatformError("UNAVAILABLE", "knowledge unavailable") from exc
            if r.is_error:
                raise PlatformError("UPSTREAM_ERROR", f"{doc['doc_id']} was refused: {r.status_code}")
            return bool(r.json()["quarantined"])

        docs = pack.documents(collection)
        held = await asyncio.gather(*(one(d) for d in docs))
    return [f"{collection}/{d['doc_id']}" for d, h in zip(docs, held, strict=True) if h]


async def existing(services: Services, token: str) -> dict[str, set[str]]:
    found = await services.call("GET", "REGISTRY", "/v1/kill-switch/targets", token)
    return {level: {x["target"] for x in found[level]} for level in ("agent", "tool")}


async def everything(services: Services, pack: Pack, token: str, shared: set[str]) -> list[Target]:
    there = await existing(services, token)
    agents = [("agent", a) for a in pack.manifest.agents if a in there["agent"]]
    return agents + [("tool", n) for t in pack.tools() if (n := t["name"]) in there["tool"] - shared]


async def outdated(services: Services, pack: Pack, token: str) -> list[Target]:
    """Tools on this pack's own servers that the new version no longer has."""
    urls, names = {s.url for s in pack.manifest.servers.values()}, {t["name"] for t in pack.tools()}
    there = await services.call("GET", "REGISTRY", "/v1/tools", token)
    return [("tool", t["name"]) for t in there if t["server_url"] in urls and t["name"] not in names]


async def switches(
    services: Services, token: str, ours: list[Target], wanted: list[Target], reason: str
) -> list[Target]:
    """Makes our switches equal to the wanted ones. A switch that a person set in an emergency is not ours: it stays."""
    keep = [t for t in ours if t in wanted]
    for active, targets in (
        (False, [t for t in ours if t not in wanted]),
        (True, [t for t in wanted if t not in ours]),
    ):
        for level, target in targets:
            body = {"level": level, "target": target, "active": active, "reason": reason}
            try:
                await services.call("POST", "REGISTRY", "/v1/kill-switch", token, body)
            except PlatformError as exc:
                if exc.code not in ("IDEMPOTENCY_CONFLICT", "NOT_FOUND"):
                    raise
                continue
            if active:
                keep.append((level, target))
    return keep
