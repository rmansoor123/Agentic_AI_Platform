"""Provisioning: from an agent definition to a running agent, and back to it when something was changed by hand.

Most layers read the definition itself on every call (budget, guardrails, memory, channels, targets), so there is
nothing to copy that could drift. What is stored apart from it, the identity and the tool grants, is kept equal here."""

import asyncio
import hashlib
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any

from common.auth import Claims, require_claims
from common.clients import Services
from common.config import env
from common.errors import PlatformError
from common.ids import new_id
from common.service import create_app
from common.tenancy import TenantDB
from fastapi import Depends, FastAPI, Header
from pydantic import BaseModel, Field, model_validator
from schemas.definition import MAX_BYTES, Problem, check, json_schema, line_of, parse

from provisioning_service.validate import Catalog, references

log = logging.getLogger("provisioning-service")
WATCH_S = 60
db: TenantDB
services: Services


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    global db, services
    db, services = await TenantDB.connect(env("DATABASE_URL")), Services()
    watcher = asyncio.create_task(watch())
    yield
    watcher.cancel()
    await services.close()
    await db.close()


async def ready() -> None:
    await db.ping()


app = create_app("provisioning-service", ready=ready, lifespan=lifespan)


def admin(claims: Annotated[Claims, Depends(require_claims)]) -> Claims:
    if "platform_admin" not in claims.roles or claims.actor:
        raise PlatformError("FORBIDDEN", "platform_admin role required")
    return claims


Admin = Annotated[Claims, Depends(admin)]
Auth = Annotated[str, Header()]


class DefinitionIn(BaseModel):
    """The YAML text, for errors with line numbers, or the parsed document."""

    text: str | None = Field(default=None, max_length=MAX_BYTES)
    definition: dict[str, Any] | None = None

    @model_validator(mode="after")
    def one(self) -> "DefinitionIn":
        if (self.text is None) == (self.definition is None):
            raise ValueError("send either text or definition")
        return self


class Verdict(BaseModel):
    valid: bool
    problems: list[Problem]
    policy_version: str | None = None  # empty when the document did not get as far as the safety rules


async def catalog(token: str) -> Catalog:
    """If any list is missing, there is no verdict: an unchecked definition must not look valid."""
    tools, prompts, collections, datasets, models = await asyncio.gather(
        *(
            services.call("GET", service, path, token)
            for service, path in (
                ("REGISTRY", "/v1/tools"),
                ("CONTEXT", "/v1/prompts"),
                ("KNOWLEDGE", "/v1/collections"),
                ("EVAL", "/v1/datasets"),
                ("MODEL", "/v1/catalog/models"),
            )
        )
    )
    return Catalog(
        tools={t["name"]: t["risk_tier"] for t in tools},
        prompts={p["prompt"] for p in prompts if p["status"] == "approved"},
        collections={c["name"] for c in collections},
        datasets={d["dataset"] for d in datasets},
        models=models,
    )


async def judge(definition: dict[str, Any], org_id: str, token: str) -> tuple[list[Problem], str | None]:
    """Shape first: the later checks read fields that the first one guarantees."""
    if problems := check(definition):
        return problems, None
    if definition["metadata"]["org_id"] != org_id:
        return [Problem(path="metadata.org_id", message="belongs to another organization")], None
    known = await catalog(token)
    body = {"definition": definition, "tool_tiers": known.tools}
    verdict = await services.call("POST", "POLICY", "/v1/definitions:check", token, body)
    refused = [Problem(path=v["path"], message=v["msg"], rule=v["rule"]) for v in verdict["violations"]]
    if verdict["allowed"] is not True and not refused:
        raise PlatformError("UNAVAILABLE", "the safety rules gave no clear answer")
    return refused + references(definition, known), verdict["policy_version"]


async def verdict_on(body: DefinitionIn, claims: Claims, token: str) -> tuple[Verdict, dict[str, Any] | None]:
    lines: dict[str, int] = {}
    problems: list[Problem] = []
    definition, policy = body.definition, None
    if body.text is not None:
        definition, lines, problems = parse(body.text)
    if definition is not None and not problems:
        problems, policy = await judge(definition, claims.org_id, token)
    if lines:
        problems = [p.model_copy(update={"line": p.line or line_of(p.path, lines)}) for p in problems]
    problems.sort(key=lambda p: (p.line or 0, p.path, p.message))
    return Verdict(valid=not problems, problems=problems, policy_version=policy), definition


@app.post("/v1/definitions:validate")
async def validate(body: DefinitionIn, claims: Admin, authorization: Auth) -> Verdict:
    """Every problem at once, each with its place. Changes nothing."""
    return (await verdict_on(body, claims, authorization.split(" ", 1)[1]))[0]


# ---- Apply and reconcile (DEV-F03, DEV-F04, ADR-0031) ----


class Apply(DefinitionIn):
    semver: str | None = Field(default=None, min_length=1, max_length=40)  # made from the content if left out
    bypass_reason: str | None = Field(default=None, min_length=10, max_length=500)  # instead of evals


async def save(org: str, run: dict[str, Any]) -> None:
    async with db.tx(org) as conn:
        await conn.execute(
            "INSERT INTO provisioning_runs (org_id, run_id, agent, version_id, semver, reason, status, steps, error, started_by)"
            " VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10) ON CONFLICT (org_id, run_id) DO UPDATE SET version_id=EXCLUDED.version_id,"
            " status=EXCLUDED.status, steps=EXCLUDED.steps, error=EXCLUDED.error, updated_at=now()",
            org,
            run["run_id"],
            run["agent"],
            run["version_id"],
            run["semver"],
            run["reason"],
            run["status"],
            json.dumps(run["steps"]),
            run["error"],
            run["started_by"],
        )


def new_run(agent: str, reason: str, by: str, semver: str | None = None) -> dict[str, Any]:
    return {
        "run_id": new_id("prv"), "agent": agent, "version_id": None, "semver": semver, "reason": reason,
        "status": "running", "steps": [], "error": None, "started_by": by,
    }  # fmt: skip


def step(run: dict[str, Any], name: str, state: str, detail: str = "") -> None:
    run["steps"].append({"step": name, "state": state, "detail": detail})


def differences(found: dict[str, Any]) -> str:
    return "; ".join(f"{k}: {', '.join(found[k])}" for k in ("restored", "corrected", "removed") if found[k])


async def roll_out(run: dict[str, Any], body: Apply, definition: dict[str, Any], token: str) -> None:
    """Each step does nothing if it was done before, so applying again continues where a run stopped."""
    registry, name = "REGISTRY", run["agent"]
    made = await services.call(
        "POST",
        registry,
        "/v1/agents/versions",
        token,
        {"semver": run["semver"], "definition": definition},
    )
    version = run["version_id"] = made["version_id"]
    step(run, "version", "ready", f"{version}, semver {run['semver']}")
    who = await services.call("POST", "IDENTITY", "/v1/agent-identities", token, {"version_id": version})
    if who["status"] != "active":
        raise PlatformError("POLICY_DENIED", "the identity of this version was revoked, and that is final")
    step(run, "identity", "ready", "its own, not shared with another version")
    [grants] = await services.call("POST", registry, "/v1/grants:reconcile", token, {"version_id": version})
    step(run, "tool grants", "repaired" if differences(grants) else "ready", differences(grants))
    for layer, detail in layers(definition):
        step(run, layer, "ready", detail)
    waiting = (await services.call("POST", registry, f"/v1/versions/{version}/submit", token))["waiting_for"]
    if waiting:
        step(run, "review", "waiting", f"needs approval by {', '.join(waiting)}")
        run["status"] = "waiting_for_review"
        return
    step(run, "review", "ready", "approved")
    known = await services.call("GET", registry, f"/v1/agents/{name}/versions", token)
    mine = next(v for v in known if v["version_id"] == version)
    in_service = max((v for v in known if v["live_at"]), key=lambda v: v["live_at"], default=None)
    if in_service is None or in_service["version_id"] != version:
        if mine["decision"] != "pass" and not body.bypass_reason:
            step(run, "evals", "waiting", "no passed scorecard yet")
            run["status"] = "waiting_for_evals"
            return
        why = None if mine["decision"] == "pass" else body.bypass_reason
        await services.call(
            "POST", registry, f"/v1/versions/{version}/traffic", token, {"percent": 100, "bypass_reason": why}
        )
        step(run, "evals", "skipped" if why else "ready", why or "passed")
    step(run, "in service", "ready", "new conversations go to this version")
    run["status"] = "done"


def layers(d: dict[str, Any]) -> list[tuple[str, str]]:
    """What the other services take from the definition itself. The checks before this made sure that all of it exists."""

    def some(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False) if value else "none"

    return [
        ("prompts", some((d.get("instructions") or {}).get("prompts"))),
        ("models and budget", some(d.get("budgets"))),
        ("memory policy", some((d.get("memory") or {}).get("types"))),
        ("knowledge policy", some((d.get("knowledge") or {}).get("collections"))),
        ("guardrail profile", some(d["risk"].get("guardrail_profile"))),
        ("dashboards and targets", some(d.get("slos"))),
        ("channels", some((d.get("channels") or {}).get("surfaces"))),
    ]


@app.post("/v1/definitions:apply")
async def apply(body: Apply, claims: Admin, authorization: Auth) -> dict[str, Any]:
    """Sets up everything a definition asks for. It stops where a person or the evals must decide, and says so."""
    token = authorization.split(" ", 1)[1]
    if body.bypass_reason and not claims.recently_verified():
        raise PlatformError("STEP_UP_REQUIRED", "confirm your identity again to skip the evals")
    verdict, definition = await verdict_on(body, claims, token)
    if definition is None or not verdict.valid:
        return {"run_id": None, "status": "invalid", "steps": []} | verdict.model_dump()
    content = hashlib.sha256(json.dumps(definition, sort_keys=True).encode()).hexdigest()
    run = new_run(definition["metadata"]["name"], "apply", claims.sub, body.semver or f"c-{content[:12]}")
    await save(claims.org_id, run)
    try:
        await roll_out(run, body, definition, token)
    except PlatformError as exc:
        run |= {"status": "failed", "error": f"{exc.code}: {exc.detail}"}
    except Exception:
        log.exception("applying %s failed", run["agent"])
        run |= {"status": "failed", "error": "unexpected error; see the log of provisioning-service"}
    await save(claims.org_id, run)
    return run | {"problems": []}


COLUMNS = (
    "run_id, agent, version_id, semver, reason, status, steps, error, started_by, created_at, updated_at"
)


@app.get("/v1/runs/{run_id}")
async def one_run(run_id: str, claims: Admin) -> dict[str, Any]:
    async with db.tx(claims.org_id) as conn:
        row = await conn.fetchrow(f"SELECT {COLUMNS} FROM provisioning_runs WHERE run_id=$1", run_id)  # noqa: S608
    if row is None:
        raise PlatformError("NOT_FOUND", "no such run")
    return dict(row) | {"steps": json.loads(row["steps"])}


@app.get("/v1/runs")
async def runs(claims: Admin, agent: str | None = None) -> list[dict[str, Any]]:
    async with db.tx(claims.org_id) as conn:
        rows = await conn.fetch(
            f"SELECT {COLUMNS} FROM provisioning_runs WHERE $1::text IS NULL OR agent=$1 ORDER BY created_at DESC LIMIT 100",  # noqa: S608
            agent,
        )
    return [dict(r) | {"steps": json.loads(r["steps"])} for r in rows]


async def repair(org: str, token: str, by: str) -> list[dict[str, Any]]:
    """Compares every version that serves somebody with its definition. Only a difference leaves a record."""
    out = []
    for found in await services.call("POST", "REGISTRY", "/v1/grants:reconcile", token, {}):
        run = new_run(found["agent"], "drift", by)
        run["version_id"] = found["version_id"]
        if found["no_identity"]:
            await services.call(
                "POST", "IDENTITY", "/v1/agent-identities", token, {"version_id": found["version_id"]}
            )
            step(run, "identity", "repaired", "it was missing")
        if differences(found):
            step(run, "tool grants", "repaired", differences(found))
        if run["steps"]:
            run["status"] = "done"
            await save(org, run)
            out.append(run)
    return out


@app.post("/v1/reconcile")
async def reconcile_now(claims: Admin, authorization: Auth) -> list[dict[str, Any]]:
    """The same as the check every minute, at once. Returns what was put right."""
    return await repair(claims.org_id, authorization.split(" ", 1)[1], claims.sub)


async def watch() -> None:
    while True:
        await asyncio.sleep(WATCH_S)
        try:
            orgs = await db.all_orgs()
        except Exception:
            log.exception("could not list the organizations")
            continue
        for org in orgs:
            who = {"org_id": org, "user_id": env("PROVISIONING_ADMIN", "usr_admin")}
            try:
                token = (await services.call("POST", "IDENTITY", "/v1/dev/token", "none", who))[
                    "access_token"
                ]
                await repair(org, token, "provisioning-service")
            except PlatformError as exc:
                if exc.code != "UNAUTHENTICATED":  # an organization without an administrator has no agents
                    log.warning("could not compare the agents of %s: %s", org, exc.detail)
            except Exception:
                log.exception("could not compare the agents of %s", org)


@app.get("/v1/definitions/schema")
async def schema(_: Admin) -> dict[str, Any]:
    """The JSON Schema, so an editor can check a definition while it is written."""
    return json_schema()
