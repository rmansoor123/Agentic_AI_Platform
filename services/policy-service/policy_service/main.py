"""Policy decisions: asks OPA, records every answer. Any failure is an error, never an allow."""

import asyncio
import json
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any

import httpx
from common.auth import Claims, claims_for, require_claims
from common.config import env
from common.errors import PlatformError
from common.ids import new_id
from common.service import create_app
from common.tenancy import TenantDB, settings_of
from fastapi import Depends, FastAPI
from pydantic import BaseModel, Field
from telemetry.redaction import redact

db: TenantDB
opa: httpx.AsyncClient


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    global db, opa
    db = await TenantDB.connect(env("DATABASE_URL"))
    opa = httpx.AsyncClient(base_url=env("OPA_URL"), timeout=2)
    yield
    await opa.aclose()
    await db.close()


async def ready() -> None:
    await db.ping()
    (await opa.get("/health")).raise_for_status()


app = create_app("policy-service", ready=ready, lifespan=lifespan)


def package(action: dict[str, Any]) -> str:
    return "tools" if action.get("type") == "tool_call" else "access"


class DecideRequest(BaseModel):
    subject: dict[str, Any]
    action: dict[str, Any]
    context: dict[str, Any]
    trace_id: str | None = None


class Decision(BaseModel):
    outcome: str
    reasons: list[str]
    policy_version: str
    decision_id: str


@app.post("/v1/decide")
async def decide(
    body: DecideRequest,
    claims: Annotated[Claims, Depends(claims_for("knowledge.search_knowledge", agents=True))],
) -> Decision:
    if body.subject.get("org_id") != claims.org_id:
        raise PlatformError("FORBIDDEN", "subject belongs to another organization")
    async with db.tx(claims.org_id) as conn:
        chosen = await settings_of(conn, claims.org_id)
    # Always set here, so a caller cannot leave the organization's own rules out or change them.
    own = {k: chosen.get(k, []) for k in ("denied_tools", "confirm_tools")}
    asked = body.model_dump(exclude={"trace_id"})
    asked["context"] = asked["context"] | {"organization": own}
    try:
        r = await opa.post(
            f"/v1/data/platform/{package(body.action)}/decision",
            json={"input": asked},
        )
        r.raise_for_status()
        result = r.json()["result"]
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        raise PlatformError("UNAVAILABLE", "no policy decision available") from exc
    decision = Decision(decision_id=new_id("pdc"), **result)
    async with db.tx(claims.org_id) as conn:
        await conn.execute(
            "INSERT INTO policy_decisions (org_id, decision_id, trace_id, subject, action, outcome, reasons,"
            " policy_version, context) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)",
            claims.org_id,
            decision.decision_id,
            body.trace_id,
            redact(json.dumps(body.subject)),
            redact(json.dumps(body.action)),
            decision.outcome,
            decision.reasons,
            decision.policy_version,
            redact(json.dumps(body.context)),
        )
    return decision


class Evaluate(BaseModel):
    package: str = Field(pattern=r"^platform\.[a-z_]+\.[a-z_]+$", max_length=100)
    input: dict[str, Any]
    trace_id: str | None = None


@app.post("/v1/evaluate")
async def evaluate(body: Evaluate, claims: Annotated[Claims, Depends(require_claims)]) -> dict[str, Any]:
    """Business rules of a pack, for one step of an agent. The answer is recorded like every other decision."""
    if not claims.actor:
        raise PlatformError("FORBIDDEN", "only an agent acting for a user can ask")
    try:
        r = await opa.post(f"/v1/data/{body.package.replace('.', '/')}/decision", json={"input": body.input})
        r.raise_for_status()
        result: dict[str, Any] = r.json()["result"]
        outcome, reasons = str(result["outcome"]), [str(x) for x in result["reasons"]]
    except (httpx.HTTPError, KeyError, TypeError, ValueError) as exc:
        raise PlatformError("UNAVAILABLE", "no policy decision available") from exc
    async with db.tx(claims.org_id) as conn:
        await conn.execute(
            "INSERT INTO policy_decisions (org_id, decision_id, trace_id, subject, action, outcome, reasons,"
            " policy_version, context) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)",
            claims.org_id,
            new_id("pdc"),
            body.trace_id,
            json.dumps({"agent_version_id": claims.actor, "subtenant_id": claims.subtenant_id}),
            redact(json.dumps({"type": "business_rule", "package": body.package, "input": body.input})),
            outcome,
            reasons,
            str(result.get("version", body.package)),
            "{}",
        )
    return result


class DefinitionCheck(BaseModel):
    definition: dict[str, Any]
    tool_tiers: dict[str, str]


@app.post("/v1/definitions:check")
async def check_definition(
    body: DefinitionCheck, claims: Annotated[Claims, Depends(require_claims)]
) -> dict[str, Any]:
    """The safety rules an agent definition must meet before anyone can apply it (DEV-F02)."""
    if claims.actor:
        raise PlatformError("FORBIDDEN", "agents do not define agents")
    try:
        r = await opa.post("/v1/data/platform/definitions/decision", json={"input": body.model_dump()})
        r.raise_for_status()
        result: dict[str, Any] = r.json()["result"]
    except (httpx.HTTPError, KeyError, ValueError) as exc:
        raise PlatformError("UNAVAILABLE", "no policy decision available") from exc
    return result


# A trial policy runs inside the live policy engine, so it may compute but not reach out or look around.
FORBIDDEN = re.compile(r"\b(http\.send|net\.|opa\.|rego\.(parse|metadata)|data\.)")


class Simulate(BaseModel):
    rego: str = Field(max_length=100_000)
    limit: int = Field(default=500, ge=1, le=2000)


@app.post("/v1/simulate")
async def simulate(body: Simulate, claims: Annotated[Claims, Depends(require_claims)]) -> dict[str, Any]:
    """What would this policy have decided? Runs it on recorded decisions and returns only the differences (TRUST-F09)."""
    if "platform_admin" not in claims.roles or claims.actor:
        raise PlatformError("FORBIDDEN", "platform_admin role required")
    found = re.search(r"^package platform\.(tools|access)\s*$", body.rego, re.M)
    if found is None or FORBIDDEN.search(body.rego):
        raise PlatformError(
            "INVALID_REQUEST",
            "start with package platform.tools or platform.access, and use no network or data calls",
        )
    kind, name = found[1], f"trial_{new_id('pdc').lower()}"
    async with db.tx(claims.org_id) as conn:
        rows = await conn.fetch(
            "SELECT decision_id, subject, action, context, outcome FROM policy_decisions"
            " WHERE context <> '{}' AND (action->>'type' = 'tool_call') = $1 ORDER BY created_at DESC LIMIT $2",
            kind == "tools",
            body.limit,
        )
    module = body.rego.replace(found[0], f"package {name}.{kind}", 1)
    r = await opa.put(f"/v1/policies/{name}", content=module, headers={"Content-Type": "text/plain"})
    if r.status_code != 200:
        raise PlatformError("INVALID_REQUEST", "the policy does not compile")
    gate = asyncio.Semaphore(20)

    async def trial(row: Any) -> dict[str, Any] | None:
        given = {k: json.loads(row[k]) for k in ("subject", "action", "context")}
        async with gate:
            out = (await opa.post(f"/v1/data/{name}/{kind}/decision", json={"input": given})).json()
        now = out.get("result", {}).get("outcome", "deny")  # no answer means deny, as in production
        if now == row["outcome"]:
            return None
        what = given["action"].get("tool") or given["action"]["type"]
        return {"decision_id": row["decision_id"], "tool": what, "was": row["outcome"], "now": now}

    try:
        results = await asyncio.gather(*(trial(row) for row in rows))
    except httpx.HTTPError as exc:
        raise PlatformError("UNAVAILABLE", "the trial could not be completed") from exc
    finally:
        await opa.delete(f"/v1/policies/{name}")
    return {"checked": len(rows), "changed": [x for x in results if x]}
