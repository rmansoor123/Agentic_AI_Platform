"""Provisioning: from an agent definition to a running agent, and back to it when something was changed by hand.

Most layers read the definition itself on every call (budget, guardrails, memory, channels, targets), so there is
nothing to copy that could drift. What is stored apart from it, the identity and the tool grants, is kept equal here."""

import asyncio
import hashlib
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal

import yaml
from common.audit import note
from common.auth import Claims, require_claims
from common.clients import Services
from common.config import env
from common.embedding import as_vector
from common.errors import PlatformError
from common.ids import new_id
from common.service import create_app
from common.tenancy import TenantDB, settings_of
from fastapi import Depends, FastAPI, Header
from pydantic import BaseModel, ConfigDict, Field, model_validator
from schemas.definition import MAX_BYTES, Problem, check, json_schema, line_of, parse
from schemas.pack import OPEN_CLASSES, Pack, for_org, packs
from schemas.templates import TEMPLATES, Answers, build

from provisioning_service import content
from provisioning_service.intake import Idea, alike, score, tier, vectors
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
        if (definition.get("triggers") or {}).get("schedules"):
            person = definition["metadata"]["accountable_user"]
            async with db.tx(claims.org_id) as conn:
                known = await conn.fetchval("SELECT 1 FROM users WHERE email=$1", person)
            if not known:
                said = f"an agent that starts by the clock acts for its accountable person, and {person} has no account here"
                problems.append(Problem(path="metadata.accountable_user", message=said))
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


@app.get("/v1/templates")
async def templates(_: Admin) -> list[dict[str, Any]]:
    return [{"template": k} | {x: t[x] for x in ("title", "about", "needs")} for k, t in TEMPLATES.items()]


@app.post("/v1/templates/{name}/build")
async def from_template(name: str, body: Answers, claims: Admin, authorization: Auth) -> dict[str, Any]:
    """A definition, its prompt and first eval cases. Nothing is stored."""
    if name not in TEMPLATES:
        raise PlatformError("NOT_FOUND", "no such template")
    out = build(name, body)
    out["definition"]["metadata"]["org_id"] = claims.org_id
    text = yaml.safe_dump(out["definition"], sort_keys=False, allow_unicode=True, width=120)
    return out | {"yaml": text, "notes": await hidden_from(out["definition"], authorization.split(" ", 1)[1])}


async def hidden_from(definition: dict[str, Any], token: str) -> list[str]:
    """Results the agent will get with parts left out, because it may not see that kind of data. Allowed, but easy to miss."""
    may = {*OPEN_CLASSES, *definition["risk"].get("data_classes", [])}
    names = {t if isinstance(t, str) else next(iter(t)) for t in definition.get("tools", [])}
    out = []
    for t in await services.call("GET", "REGISTRY", "/v1/tools", token):
        lost: dict[str, list[str]] = {}
        for name, kind in t["field_classes"].items():
            if t["name"] in names and kind not in may:
                lost.setdefault(kind, []).append(name)
        out += [
            f"{t['name']}: it will not see {', '.join(sorted(fields))}, which is {kind.replace('_', ' ')} data"
            for kind, fields in sorted(lost.items())
        ]
    return out


class Draft(DefinitionIn):
    prompts: list[dict[str, str]] = Field(default=[], max_length=20)
    dataset: dict[str, Any] | None = None


@app.post("/v1/drafts")
async def draft(body: Draft, claims: Admin, authorization: Auth) -> dict[str, Any]:
    """Registers a version that serves nobody, so it can be tried in the playground. Applying the same definition later
    puts exactly this version in service."""
    token = authorization.split(" ", 1)[1]
    if body.definition is None:
        definition, _, problems = parse(body.text or "")
        if definition is None or problems:
            return {"valid": False, "problems": [p.model_dump() for p in problems]}
    else:
        definition = body.definition
    for p in body.prompts:
        await services.call("POST", "CONTEXT", "/v1/prompts", token, p)
    if body.dataset:
        await services.call("POST", "EVAL", "/v1/datasets", token, body.dataset)
    verdict, _ = await verdict_on(DefinitionIn(definition=definition), claims, token)
    if not verdict.valid:
        return verdict.model_dump()
    new = {"semver": semver_of(definition), "definition": definition}
    made = await services.call("POST", "REGISTRY", "/v1/agents/versions", token, new)
    return verdict.model_dump() | {
        "version_id": made["version_id"],
        "semver": new["semver"],
        "notes": await hidden_from(definition, token),
    }


def semver_of(definition: dict[str, Any]) -> str:
    return "c-" + hashlib.sha256(json.dumps(definition, sort_keys=True).encode()).hexdigest()[:12]


# ---- Ideas for new agents ----


async def jobs_of_agents(token: str) -> list[dict[str, Any]]:
    """What each agent in service is for."""

    async def one(a: dict[str, Any]) -> dict[str, Any]:
        d = (await services.call("GET", "REGISTRY", f"/v1/versions/{a['version_id']}", token))["definition"]
        purpose = d.get("purpose", {})
        return {
            "kind": "agent",
            "name": a["name"],
            "text": f"{purpose.get('goal', '')}. {', '.join(purpose.get('in_scope', []))}",
        }

    agents = await services.call("GET", "REGISTRY", "/v1/agents", token)
    return list(await asyncio.gather(*(one(a) for a in agents if a["version_id"])))


@app.post("/v1/intakes", status_code=201)
async def submit_idea(body: Idea, claims: Admin, authorization: Auth) -> dict[str, Any]:
    existing = await jobs_of_agents(authorization.split(" ", 1)[1])
    mine, *theirs = await asyncio.to_thread(
        vectors, [f"{body.title}. {body.problem}", *(e.pop("text") for e in existing)]
    )
    async with db.tx(claims.org_id) as conn:
        rows = await conn.fetch(
            "SELECT intake_id, title, vector::text AS vector FROM agent_intakes WHERE status<>'declined' LIMIT 500"
        )
        others = [e | {"vector": v} for e, v in zip(existing, theirs, strict=True)] + [
            {
                "kind": "idea",
                "name": r["title"],
                "intake_id": r["intake_id"],
                "vector": json.loads(r["vector"]),
            }
            for r in rows
        ]
        similar, points, new = alike(mine, others), score(body), new_id("int")
        await conn.execute(
            "INSERT INTO agent_intakes (org_id, intake_id, title, problem, answers, score, tier, similar_to, vector, submitted_by)"
            " VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9::vector,$10)",
            claims.org_id, new, body.title, body.problem, json.dumps(body.model_dump() | {"score": points}), points["total"], tier(body),
            json.dumps(similar), as_vector(mine), claims.sub,
        )  # fmt: skip
    return {"intake_id": new, "score": points, "tier": tier(body), "similar_to": similar}


@app.get("/v1/intakes")
async def ideas(claims: Admin) -> list[dict[str, Any]]:
    async with db.tx(claims.org_id) as conn:
        rows = await conn.fetch(
            "SELECT intake_id, title, problem, answers, score, tier, similar_to, status, note, submitted_by, created_at"
            " FROM agent_intakes ORDER BY status<>'new', score DESC, created_at DESC LIMIT 200"
        )
    return [
        dict(r)
        | {
            "answers": json.loads(r["answers"]),
            "similar_to": json.loads(r["similar_to"]),
            "score": float(r["score"]),
        }
        for r in rows
    ]


class IdeaDecision(BaseModel):
    status: Literal["accepted", "declined"]
    note: str = Field(min_length=3, max_length=500)


@app.post("/v1/intakes/{intake_id}")
async def decide_idea(intake_id: str, body: IdeaDecision, claims: Admin) -> dict[str, str]:
    async with db.tx(claims.org_id) as conn:
        done = await conn.fetchval(
            "UPDATE agent_intakes SET status=$2, note=$3, decided_by=$4, updated_at=now() WHERE intake_id=$1 AND status='new' RETURNING 1",
            intake_id, body.status, body.note, claims.sub,
        )  # fmt: skip
    if not done:
        raise PlatformError("NOT_FOUND", "no such open idea")
    return {"intake_id": intake_id, "status": body.status}


@app.post("/v1/definitions:apply")
async def apply(body: Apply, claims: Admin, authorization: Auth) -> dict[str, Any]:
    """Sets up everything a definition asks for. It stops where a person or the evals must decide, and says so."""
    token = authorization.split(" ", 1)[1]
    if body.bypass_reason and not claims.recently_verified():
        raise PlatformError("STEP_UP_REQUIRED", "confirm your identity again to skip the evals")
    verdict, definition = await verdict_on(body, claims, token)
    if definition is None or not verdict.valid:
        return {"run_id": None, "status": "invalid", "steps": []} | verdict.model_dump()
    run = await applied(definition, body, claims, token, "apply")
    return run | {"problems": []}


async def applied(
    definition: dict[str, Any], body: Apply, claims: Claims, token: str, reason: str
) -> dict[str, Any]:
    run = new_run(definition["metadata"]["name"], reason, claims.sub, body.semver or semver_of(definition))
    await save(claims.org_id, run)
    try:
        await roll_out(run, body, definition, token)
    except PlatformError as exc:
        run |= {"status": "failed", "error": f"{exc.code}: {exc.detail}"}
    except Exception:
        log.exception("applying %s failed", run["agent"])
        run |= {"status": "failed", "error": "unexpected error; see the log of provisioning-service"}
    await save(claims.org_id, run)
    return run


# ---- Packs and the organization's own settings (PACK-F02, XC-TEN-03, ADR-0036) ----


@app.get("/v1/packs")
async def list_packs(claims: Admin) -> list[dict[str, Any]]:
    async with db.tx(claims.org_id) as conn:
        rows = {r["pack"]: r for r in await conn.fetch("SELECT * FROM pack_installs")}
    out = []
    for name, p in packs().items():
        row, m = rows.get(name), p.manifest
        out.append(
            {
                "pack": name, "title": m.title, "about": m.about, "version": p.version, "agents": sorted(m.agents),
                "servers": sorted(m.servers), "collections": sorted(m.knowledge), "policies": m.policies,
                "status": row["status"] if row else "not installed", "installed_version": row["version"] if row else None,
                "result": json.loads(row["result"]) if row else {},
            }
        )  # fmt: skip
    return out


@app.get("/v1/packs/{name}/servers")
async def servers_of(name: str, claims: Annotated[Claims, Depends(require_claims)]) -> list[dict[str, Any]]:
    """The exact text a security reviewer approves, before anything of the pack is registered."""
    if not {"platform_admin", "reviewer:agent-security"} & set(claims.roles) or claims.actor:
        raise PlatformError("FORBIDDEN", "only for administrators and security reviewers")
    return the_pack(name).servers()


BASE = "platform"


def the_pack(name: str) -> Pack:
    if name not in packs():
        raise PlatformError("NOT_FOUND", "no such pack")
    return packs()[name]


class Install(BaseModel):
    monthly_usd: dict[
        str, float
    ] = {}  # by agent, where the pack's own budget does not fit; kept for upgrades
    bypass_reason: str | None = Field(default=None, min_length=10, max_length=500)  # instead of evals


def stepped_up(claims: Claims, why: str) -> None:
    if not claims.recently_verified():
        raise PlatformError("STEP_UP_REQUIRED", f"confirm your identity again to {why}")


@app.post("/v1/packs/{name}/install")
async def install(name: str, body: Install, claims: Admin, authorization: Auth) -> dict[str, Any]:
    """Installs or upgrades. It goes as far as it can, says who must approve what, and continues when called again."""
    pack, token = the_pack(name), authorization.split(" ", 1)[1]
    if body.bypass_reason:
        stepped_up(claims, "skip the evals")
    async with db.tx(claims.org_id) as conn:
        before = await conn.fetchrow("SELECT * FROM pack_installs WHERE pack=$1", name)
        region = await conn.fetchval("SELECT region FROM organizations WHERE org_id=$1", claims.org_id)
        base = await conn.fetchval("SELECT 1 FROM pack_installs WHERE pack=$1 AND status='installed'", BASE)
    if name != BASE and not base:
        raise PlatformError("INVALID_REQUEST", f"install the pack {BASE} first: the others build on it")
    if before and content.numbers(before["version"]) > content.numbers(pack.version):
        raise PlatformError(
            "IDEMPOTENCY_CONFLICT", f"version {before['version']} is installed, which is newer"
        )
    choices = (json.loads(before["choices"]) if before else {}) | body.monthly_usd
    if odd := sorted(choices.keys() - pack.manifest.agents.keys()):
        raise PlatformError("INVALID_REQUEST", f"this pack has no agent {', '.join(odd)}")
    ours = [tuple(x) for x in json.loads(before["switched_off"])] if before else []
    result: dict[str, Any] = {
        "servers_to_approve": await content.register_tools(services, pack, token),
        "held_documents": [],
        "agents": {},
    }
    if not result["servers_to_approve"]:
        result["held_documents"] = await content.load(services, pack, token)
        off = await content.outdated(services, pack, token) if before else []
        earlier = {
            *(json.loads(before["result"]).get("agents", {}) if before else {}),
            *(n for lv, n in ours if lv == "agent"),
        }
        off += [("agent", a) for a in sorted(earlier - pack.manifest.agents.keys())]
        ours = await content.switches(
            services, token, ours, off, f"no longer part of the pack {name} {pack.version}"
        )
        for d in pack.agents():
            agent = d["metadata"]["name"]
            wanted = for_org(d, claims.org_id, region, choices.get(agent))
            result["agents"][agent] = await one_agent(
                wanted, body.bypass_reason, claims, token, talks=name != BASE
            )
    states = {a["status"] for a in result["agents"].values()}
    done = not result["servers_to_approve"] and states <= {"done", "switched off", "not possible here"}
    status = "installed" if done else "waiting"
    await record(claims, pack, status, choices, ours, result)
    if done and pack.manifest.default_agent:
        async with db.tx(claims.org_id) as conn:
            await conn.execute(
                "UPDATE organizations SET settings = jsonb_build_object('default_agent', $2::text) || settings, updated_at=now()"
                " WHERE org_id=$1", claims.org_id, pack.manifest.default_agent,
            )  # fmt: skip
    return {"pack": name, "version": pack.version, "status": status} | result


async def one_agent(
    d: dict[str, Any], why: str | None, claims: Claims, token: str, talks: bool
) -> dict[str, Any]:
    """The agents of the base pack only grade others. They talk to nobody, so they have no channels, memory or targets to check."""
    name = d["metadata"]["name"]
    try:
        versions = await services.call("GET", "REGISTRY", f"/v1/agents/{name}/versions", token)
    except PlatformError as exc:
        if exc.code != "NOT_FOUND":
            raise
        versions = []
    if live := max((v for v in versions if v["live_at"]), key=lambda v: v["live_at"], default=None):
        try:
            now = await services.call("GET", "REGISTRY", f"/v1/versions/{live['version_id']}", token)
        except PlatformError as exc:
            if exc.code != "NOT_FOUND":
                raise
            return {
                "status": "switched off",
                "changed": False,
                "detail": "a person stopped it, and only a person can start it",
            }
        if now["definition"] == d:
            return {"status": "done", "version_id": live["version_id"], "changed": False}
    found, _ = await judge(d, claims.org_id, token) if talks else ([], None)
    if found:  # for example, no model for this job in the organization's region
        return {"status": "not possible here", "problems": [f"{p.path}: {p.message}" for p in found]}
    run = await applied(d, Apply(definition=d, bypass_reason=why), claims, token, "pack")
    last = run["steps"][-1] if run["steps"] else {"detail": ""}
    return {
        "status": run["status"], "version_id": run["version_id"], "changed": True,
        "detail": run["error"] or last["detail"],
    }  # fmt: skip


async def record(
    claims: Claims,
    pack: Pack,
    status: str,
    choices: dict[str, float],
    ours: list[tuple[str, str]],
    result: dict[str, Any],
) -> None:
    async with db.tx(claims.org_id) as conn:
        await conn.execute(
            "INSERT INTO pack_installs (org_id, pack, version, status, choices, switched_off, result, changed_by)"
            " VALUES ($1,$2,$3,$4,$5,$6,$7,$8) ON CONFLICT (org_id, pack) DO UPDATE SET version=$3, status=$4, choices=$5,"
            " switched_off=$6, result=$7, changed_by=$8, updated_at=now()",
            claims.org_id, pack.name, pack.version, status, json.dumps(choices), json.dumps(ours), json.dumps(result), claims.sub,
        )  # fmt: skip
        await note(conn, claims, f"pack.{status}", {"pack": pack.name, "version": pack.version})


class Uninstall(BaseModel):
    reason: str = Field(min_length=3, max_length=300)


@app.post("/v1/packs/{name}/uninstall")
async def uninstall(name: str, body: Uninstall, claims: Admin, authorization: Auth) -> dict[str, Any]:
    """Its agents and tools stop from the next call. Conversations, knowledge and memories stay, and installing it again
    brings everything back. To delete the data as well, destroy the keys."""
    pack, token = the_pack(name), authorization.split(" ", 1)[1]
    if name == BASE:
        raise PlatformError("INVALID_REQUEST", "every other pack builds on this one")
    stepped_up(claims, "remove a pack")
    async with db.tx(claims.org_id) as conn:
        before = await conn.fetchrow(
            "SELECT * FROM pack_installs WHERE pack=$1 AND status<>'uninstalled'", name
        )
        rest = await conn.fetch(
            "SELECT pack FROM pack_installs WHERE pack<>$1 AND status<>'uninstalled'", name
        )
        chosen = await settings_of(conn, claims.org_id)
    if before is None:
        raise PlatformError("NOT_FOUND", "this pack is not installed")
    shared = {t["name"] for r in rest if r["pack"] in packs() for t in packs()[r["pack"]].tools()}
    off = await content.everything(services, pack, token, shared)
    ours = [tuple(x) for x in json.loads(before["switched_off"])]
    ours = await content.switches(services, token, ours, [*ours, *off], f"pack {name} removed: {body.reason}")
    if chosen.get("default_agent") in pack.manifest.agents:
        async with db.tx(claims.org_id) as conn:
            await conn.execute(
                "UPDATE organizations SET settings = settings - 'default_agent', updated_at=now() WHERE org_id=$1",
                claims.org_id,
            )
    await record(claims, pack, "uninstalled", json.loads(before["choices"]), ours, {"reason": body.reason})
    return {"pack": name, "status": "uninstalled", "switched_off": ours}


class Settings(BaseModel):
    """Only what is sent changes; null takes a setting away. The tool lists make the rules stricter, never looser."""

    model_config = ConfigDict(extra="forbid")
    default_agent: str | None = None
    monthly_budget_usd: float | None = Field(default=None, ge=0)
    denied_tools: list[str] | None = None
    confirm_tools: list[str] | None = None


@app.get("/v1/organization")
async def organization(claims: Admin) -> dict[str, Any]:
    async with db.tx(claims.org_id) as conn:
        row = await conn.fetchrow(
            "SELECT org_id, name, region, settings FROM organizations WHERE org_id=$1", claims.org_id
        )
    return dict(row) | {"settings": json.loads(row["settings"])}


@app.patch("/v1/organization")
async def change_organization(body: Settings, claims: Admin, authorization: Auth) -> dict[str, Any]:
    stepped_up(claims, "change the organization's rules")
    sent = body.model_dump(exclude_unset=True)
    known = {
        t["name"] for t in await services.call("GET", "REGISTRY", "/v1/tools", authorization.split(" ", 1)[1])
    }
    if odd := sorted(
        {*(body.denied_tools or []), *(body.confirm_tools or [])} - known
    ):  # a typo must not look like a rule
        raise PlatformError("INVALID_REQUEST", f"no such tool: {', '.join(odd)}")
    async with db.tx(claims.org_id) as conn:
        await conn.execute(
            "UPDATE organizations SET settings = jsonb_strip_nulls(settings || $2::jsonb), updated_at=now() WHERE org_id=$1",
            claims.org_id,
            json.dumps(sent),
        )
        await note(conn, claims, "organization.settings", sent)
    return await organization(claims)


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
            try:
                out = await services.call(
                    "POST",
                    "IDENTITY",
                    "/v1/service-token",
                    "none",
                    {"org_id": org},
                    headers={"X-Service-Key": env("SERVICE_KEY")},
                )
                token = out["access_token"]
                await repair(org, token, "provisioning-service")
            except PlatformError as exc:
                log.warning("could not compare the agents of %s: %s", org, exc.detail)
            except Exception:
                log.exception("could not compare the agents of %s", org)


@app.get("/v1/definitions/schema")
async def schema(_: Admin) -> dict[str, Any]:
    """The JSON Schema, so an editor can check a definition while it is written."""
    return json_schema()
