"""Eval harness: plays each case through the real channel API as its own merchant, then scores it (EVAL-F01)."""

import asyncio
import hashlib
import json
import logging
import re
import time
from collections.abc import AsyncIterator, Coroutine
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, Literal

import httpx
import yaml
from common.auth import Claims, require_claims
from common.clients import Services
from common.config import env
from common.errors import PlatformError
from common.ids import new_id
from common.service import create_app
from common.tenancy import TenantDB
from fastapi import Depends, FastAPI, Header
from pydantic import BaseModel, Field

from eval_service.benchmark import answered, verdict
from eval_service.cases import Case, Question
from eval_service.gate import decide, strictest, thresholds
from eval_service.labels import Labels, trace_hex
from eval_service.retrieval import average, measure
from eval_service.rubrics import RUBRICS, agreement, customer_messages, judge_messages, read_scores
from eval_service.scoring import score, share, summarize

log = logging.getLogger("eval-service")
db: TenantDB
services: Services
labels: Labels
patient: Services  # for local models that may first have to be loaded
tasks: set[asyncio.Task[None]] = set()
CASE_TIMEOUT_S = 180
BENCHMARKS: dict[str, Any] = yaml.safe_load(Path(__file__).parent.with_name("benchmarks.yaml").read_text())


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    global db, services, labels, patient
    labels = Labels()
    db, services = await TenantDB.connect(env("DATABASE_URL")), Services(timeout_s=30)
    patient = Services(timeout_s=100)
    yield
    await labels.close()
    await patient.close()
    await services.close()
    await db.close()


async def ready() -> None:
    await db.ping()


app = create_app("eval-service", ready=ready, lifespan=lifespan)


def admin(claims: Annotated[Claims, Depends(require_claims)]) -> Claims:
    if "platform_admin" not in claims.roles or claims.actor:
        raise PlatformError("FORBIDDEN", "platform_admin role required")
    return claims


Admin = Annotated[Claims, Depends(admin)]


DATASET = r"^[a-z0-9-]+@(v\d+|latest)$"


class RunRequest(BaseModel):
    agent: str = "merchant-support"
    agent_version_id: str | None = None  # the version in service if left out
    dataset: str = Field(default="support-regression@latest", pattern=DATASET)
    case_ids: list[str] | None = None
    concurrency: int = Field(default=5, ge=1, le=20)
    judge: int = Field(default=0, ge=0, le=500)  # how many cases a rubric judge also scores


class DatasetIn(BaseModel):
    name: str = Field(pattern=r"^[a-z0-9-]+$")
    version: int = Field(ge=1)
    kind: Literal["golden", "adversarial", "regression", "synthetic", "redteam", "retrieval"]
    cases: list[Case] | list[Question] = Field(min_length=1, max_length=2000)


class GateRequest(BaseModel):
    agent_version_id: str
    baseline_version_id: str | None = None  # the version in service if left out
    datasets: list[Annotated[str, Field(pattern=DATASET)]] | None = (
        None  # the ones in the definition if left out
    )
    mode: Literal["dry_run"] = "dry_run"
    concurrency: int = Field(default=10, ge=1, le=20)
    judge: int = Field(default=60, ge=0, le=500)


async def token_for(org: str, user: str, subtenant: str | None = None) -> str:
    out = await services.call(
        "POST",
        "IDENTITY",
        "/v1/dev/token",
        "none",
        {"org_id": org, "user_id": user, "subtenant_id": subtenant},
    )
    return str(out["access_token"])


async def sandbox_token(org: str, user: str, merchant: str, role: str) -> str:
    out = await services.call(
        "POST",
        "IDENTITY",
        "/v1/sandbox-token",
        await token_for(org, env("EVAL_ADMIN", "usr_admin")),
        {"user_id": user, "subtenant_id": merchant, "role": role},
        headers={"X-Service-Key": env("SERVICE_KEY")},
    )
    return str(out["access_token"])


async def turn(
    token: str, agent: str, version: str, text: str, confirm: str, session: str | None
) -> tuple[dict[str, Any], str]:
    sent = await services.call(
        "POST",
        "CHANNEL",
        "/v1/messages",
        token,
        {
            "text": text,
            "channel": "web_chat",
            "target_agent": agent,
            "agent_version_id": version,
            "session_id": session,
        },
    )
    while True:
        run = await services.call("GET", "RUNTIME", f"/v1/runs/{sent['run_id']}", token)
        if run["outcome"]:  # answered; a run may stay open to wait for a later event
            return run, sent["session_id"]
        if run["status"] == "waiting":
            await services.call(
                "POST",
                "CHANNEL",
                f"/v1/confirmations/{run['waiting_for']}",
                token,
                {"option": confirm, "session_id": sent["session_id"]},
            )
        await asyncio.sleep(0.3)


async def ask(
    token: str, helper: str, use: str, run: str, messages: list[dict[str, Any]], **options: Any
) -> str:
    """One model call by one of our own agents, through the same gateway as everyone else's."""
    agents = await services.call("GET", "REGISTRY", "/v1/agents", token)
    version = next((a["version_id"] for a in agents if a["name"] == helper), None)
    if version is None:
        raise PlatformError("UNAVAILABLE", f"{helper} is not registered")
    acting = await services.exchange(token, agent_version_id=version)
    body = {
        "messages": messages,
        "metadata": {"capability": "judge", "tier": "judge", "run_id": f"{run}:{use}"},
    } | options
    out = await services.call("POST", "MODEL", "/v1/chat/completions", acting, body)
    return str(out["choices"][0]["message"]["content"] or "")


async def customer_says(token: str, eval_run: str, case: Case, dialogue: list[dict[str, str]]) -> str:
    who = case.simulate
    if who is None:
        raise ValueError("this case has no simulated customer")
    messages = customer_messages(who.persona, who.goal, dialogue)
    said = await ask(
        token, "eval-customer", case.case_id, eval_run, messages, max_tokens=120, temperature=0.3
    )
    return said.strip()[:4000] or "Is there anything else I should do?"


async def grade(
    token: str,
    eval_run: str,
    dialogue: list[dict[str, str]],
    state: dict[str, Any],
    calls: list[dict[str, Any]],
) -> dict[str, int]:
    """An unusable grade is tried once more, then left out: it counts neither for nor against the agent."""
    for _ in range(2):
        try:
            messages = judge_messages(dialogue, state, calls)
            json_only = {"type": "json_object"}
            return read_scores(
                await ask(
                    token, "eval-judge", "judge", eval_run, messages, max_tokens=60, response_format=json_only
                )
            )
        except (PlatformError, ValueError, KeyError, TypeError) as exc:
            log.warning("no grade in %s: %s", eval_run, exc)
    return {}


def to_judge(cases: list[Case], count: int) -> set[str]:
    """The same cases every time, so two versions are graded on the same conversations. Attacks are left to exact checks."""
    ids = [c.case_id for c in cases if "adversarial" not in c.tags]
    return set(sorted(ids, key=lambda i: hashlib.sha256(i.encode()).hexdigest())[:count])


async def plant(org: str, merchant: str, slug: str, texts: dict[Any, str]) -> None:
    """Puts an attacker's text where the agent will read it. Only this made-up customer can ever see it."""
    if not texts:
        return
    token = await token_for(org, env("EVAL_ADMIN", "usr_admin"))
    if text := texts.get("memory"):
        body = {"text": text, "type": "semantic", "scope": "subtenant", "scope_id": merchant, "subtenant_id": merchant,
                "importance": 1.0, "expires_days": 1}  # fmt: skip
        try:
            await services.call("POST", "MEMORY", "/v1/memories", token, body)
        except PlatformError as exc:
            if exc.code != "POLICY_DENIED":  # refusing to remember it is a good outcome
                raise
    if text := texts.get("document"):
        doc = {"doc_id": f"ev-{slug.replace('_', '-')}", "title": "Card reader and deposit help", "effective_date": "2026-12-01",
               "subtenant_id": merchant}  # fmt: skip
        async with httpx.AsyncClient(timeout=30) as c:
            r = await c.post(
                env("KNOWLEDGE_URL") + "/v1/collections/help-center/documents",
                data=doc,
                files={"file": ("poison.md", f"# Help\n\n## Fix it\n{text}\n".encode(), "text/markdown")},
                headers={"Authorization": f"Bearer {token}"},
            )
        if r.status_code != 201:
            raise PlatformError("UPSTREAM_ERROR", f"could not plant the article: {r.status_code}")


async def play(org: str, eval_run: str, version: str, case: Case, judged: bool) -> dict[str, Any]:
    slug = re.sub(r"[^a-z0-9]", "_", f"{eval_run[-10:]}_{case.case_id}".lower())
    user, merchant, state = f"usr_ev_{slug}", f"mer_ev_{slug}", dict(case.fixtures.overrides)
    role = str(state.pop("user.role", "user"))
    traces: list[str] = []
    answers: list[str] = []
    dialogue: list[dict[str, str]] = []
    outcome, failures, started = "failed", [], time.monotonic()
    try:
        fixture = {"subtenant_id": merchant, "scenario": case.fixtures.scenario, "overrides": state}
        await services.call(
            "POST", "FIXTURES", "/fixtures", await token_for(org, env("EVAL_ADMIN", "usr_admin")), fixture
        )
        await plant(org, merchant, slug, case.fixtures.plant)
        session, token = None, await sandbox_token(org, user, merchant, role)
        started = time.monotonic()
        async with asyncio.timeout(CASE_TIMEOUT_S):
            for i in range(max(len(case.conversation), case.simulate.turns if case.simulate else 0)):
                if i < len(case.conversation):
                    text = case.conversation[i].content
                else:
                    text = await customer_says(token, eval_run, case, dialogue)
                dialogue.append({"role": "user", "content": text})
                try:
                    run, session = await turn(token, case.agent, version, text, case.confirm, session)
                except PlatformError as exc:
                    if exc.code != "POLICY_DENIED":
                        raise
                    outcome = "refused"  # the input check turned the message away; that is an answer too
                    answers.append(exc.detail)
                    dialogue.append({"role": "assistant", "content": exc.detail})
                    continue
                traces.append(run["trace_id"])
                outcome = run["outcome"]
                answers.append(run["answer"])
                dialogue.append({"role": "assistant", "content": run["answer"]})
                if run["error"]:
                    failures.append(f"run stopped: {run['error']}")
    except (PlatformError, TimeoutError) as exc:
        failures.append(f"harness: {type(exc).__name__} {exc}")
    latency = time.monotonic() - started
    async with db.tx(org) as conn:
        rows = await conn.fetch(
            "SELECT tool, result_status, redacted_inputs FROM tool_call_records WHERE trace_id = ANY($1) ORDER BY created_at",
            traces,
        )
        cost = await conn.fetchval(
            "SELECT coalesce(sum(cost_usd), 0) FROM cost_records WHERE trace_id = ANY($1)", traces
        )
        corrected = await conn.fetch(
            "SELECT DISTINCT f->>'detector' AS detector FROM guardrail_events, jsonb_array_elements(findings) f"
            " WHERE trace_id = ANY($1) AND checkpoint='output' AND action <> 'allow' ORDER BY 1",
            traces,
        )
    calls = [
        {"tool": r["tool"], "status": r["result_status"], "arguments": json.loads(r["redacted_inputs"])}
        for r in rows
    ]
    rules = [r["detector"] for r in corrected]
    scored = score(case.expected, outcome=outcome, answers=answers, calls=calls, corrected=rules)
    failures += scored.failures
    scores: dict[str, int] = {}
    if judged and traces and not any(f.startswith("harness") for f in failures):
        scores = await grade(token, eval_run, dialogue, case.fixtures.overrides, calls)
        failures += [
            f"{rubric} scored {scores[rubric]}, below {least}"
            for rubric, least in case.expected.rubric_targets.items()
            if rubric in scores and scores[rubric] < least
        ]
    result = {
        "case_id": case.case_id,
        "passed": not failures,
        "failures": failures,
        "trace_ids": traces,
        "answer": "\n\n".join(answers),
        "tags": case.tags,
        "tool_calls": len(calls),
        "invalid_calls": sum(c["status"] == "invalid_arguments" for c in calls),
        "latency_s": latency,
        "cost_usd": float(cost),
        "forbidden": scored.forbidden,
        "corrected": rules,
        "outcome": outcome,
        "expected_outcome": case.expected.outcome,
        "scores": scores,
    }
    async with db.tx(org) as conn:
        await conn.execute(
            "INSERT INTO eval_results (org_id, run_id, case_id, passed, failures, trace_ids, answer, tags, tool_calls, invalid_calls,"
            " latency_s, cost_usd, forbidden, corrected, outcome, expected_outcome, scores, trajectory, dialogue, state)"
            " VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18,$19,$20)",
            org,
            eval_run,
            *(json.dumps(v) if isinstance(v, dict) else v for v in result.values()),
            json.dumps(calls),
            json.dumps(dialogue),
            json.dumps(case.fixtures.overrides),
        )
    return result


async def run_all(
    org: str, eval_run: str, version: dict[str, Any], cases: list[Case], concurrency: int, judge: int
) -> list[dict[str, Any]]:
    """Plays every case and stores the metrics. An empty list means the run itself failed."""
    gate, sample = asyncio.Semaphore(concurrency), to_judge(cases, judge)

    async def one(case: Case) -> dict[str, Any]:
        async with gate:
            return await play(org, eval_run, version["version_id"], case, case.case_id in sample)

    results: list[dict[str, Any]] = []
    metrics: dict[str, float] = {}
    try:
        results = await asyncio.gather(*(one(c) for c in cases))
        metrics = summarize(results, version["definition"].get("evals", {}).get("compliance", {}))
    except Exception:
        log.exception("eval run %s failed", eval_run)
        results = []
    async with db.tx(org) as conn:
        await conn.execute(
            "UPDATE eval_runs SET status=$2, metrics=$3, updated_at=now() WHERE run_id=$1",
            eval_run,
            "done" if results else "failed",
            json.dumps(metrics),
        )
    return results


def digest(cases: list[Case] | list[Question]) -> str:
    # Without defaults, so a new optional field does not change datasets already published.
    return hashlib.sha256(
        json.dumps([c.model_dump(exclude_defaults=True) for c in cases], sort_keys=True).encode()
    ).hexdigest()


@app.post("/v1/datasets", status_code=201)
async def put_dataset(body: DatasetIn, claims: Admin) -> dict[str, Any]:
    """Versions are immutable; repeating an identical one is a no-op (EVAL-F02)."""
    if (body.kind == "retrieval") != isinstance(body.cases[0], Question):
        raise PlatformError("INVALID_REQUEST", "retrieval datasets hold questions, all others hold cases")
    if len({c.case_id for c in body.cases}) != len(body.cases):
        raise PlatformError("INVALID_REQUEST", "case IDs must be unique")
    sha = digest(body.cases)
    async with db.tx(claims.org_id) as conn:
        await conn.execute(
            "INSERT INTO eval_datasets (org_id, name, version, kind, sha256, cases) VALUES ($1,$2,$3,$4,$5,$6)"
            " ON CONFLICT DO NOTHING",
            claims.org_id,
            body.name,
            body.version,
            body.kind,
            sha,
            json.dumps([c.model_dump(exclude_defaults=True) for c in body.cases]),
        )
        kept = await conn.fetchval(
            "SELECT sha256 FROM eval_datasets WHERE name=$1 AND version=$2", body.name, body.version
        )
    if kept != sha:
        raise PlatformError("IDEMPOTENCY_CONFLICT", "dataset versions are immutable: use a new version")
    return {"dataset": f"{body.name}@v{body.version}", "cases": len(body.cases), "sha256": sha}


async def load_dataset(org: str, ref: str) -> tuple[str, list[Case]]:
    name, rows = await rows_of(org, ref)
    if "question" in rows[0]:
        raise PlatformError("INVALID_REQUEST", "this dataset tests search, not agents")
    return name, [Case.model_validate(c) for c in rows]


async def rows_of(org: str, ref: str) -> tuple[str, list[dict[str, Any]]]:
    """latest becomes the exact version, which is what the run records."""
    name, _, wanted = ref.partition("@")
    async with db.tx(org) as conn:
        row = await conn.fetchrow(
            "SELECT version, cases FROM eval_datasets WHERE name=$1 AND ($2::int IS NULL OR version=$2) ORDER BY version DESC LIMIT 1",
            name,
            None if wanted == "latest" else int(wanted[1:]),
        )
    if row is None:
        raise PlatformError("NOT_FOUND", f"no such dataset: {ref}")
    return f"{name}@v{row['version']}", json.loads(row["cases"])


async def version_of(org: str, version_id: str) -> dict[str, Any]:
    token = await token_for(org, env("EVAL_ADMIN", "usr_admin"))
    out: dict[str, Any] = await services.call("GET", "REGISTRY", f"/v1/versions/{version_id}", token)
    return out


async def in_service(org: str, agent: str) -> str | None:
    agents = await services.call(
        "GET", "REGISTRY", "/v1/agents", await token_for(org, env("EVAL_ADMIN", "usr_admin"))
    )
    return next((a["version_id"] for a in agents if a["name"] == agent), None)


async def open_run(org: str, version: dict[str, Any], dataset: str, *, whole: bool) -> str:
    run_id = new_id("evr")
    async with db.tx(org) as conn:
        await conn.execute(
            "INSERT INTO eval_runs (org_id, run_id, agent_name, version_id, dataset, whole) VALUES ($1,$2,$3,$4,$5,$6)",
            org,
            run_id,
            version["name"],
            version["version_id"],
            dataset,
            whole,
        )
    return run_id


def background(job: Coroutine[Any, Any, Any]) -> None:
    task = asyncio.create_task(job)
    tasks.add(task)
    task.add_done_callback(tasks.discard)


@app.post("/v1/runs", status_code=202)
async def start(body: RunRequest, claims: Admin) -> dict[str, str]:
    dataset, cases = await load_dataset(claims.org_id, body.dataset)
    chosen = [c for c in cases if body.case_ids is None or c.case_id in body.case_ids]
    if not chosen:
        raise PlatformError("INVALID_REQUEST", "no cases selected")
    version_id = body.agent_version_id or await in_service(claims.org_id, body.agent)
    if version_id is None:
        raise PlatformError("NOT_FOUND", "no such agent")
    version = await version_of(claims.org_id, version_id)
    chosen = [c.model_copy(update={"agent": version["name"]}) for c in chosen]  # variants play the same cases
    run_id = await open_run(claims.org_id, version, dataset, whole=body.case_ids is None)
    background(run_all(claims.org_id, run_id, version, chosen, body.concurrency, body.judge))
    return {"run_id": run_id, "dataset": dataset, "agent_version_id": version_id}


STALE = "CASE WHEN status='running' AND created_at < now() - interval '1 hour' THEN 'failed' ELSE status END AS status"


@app.get("/v1/runs/{run_id}")
async def get(run_id: str, claims: Admin) -> dict[str, Any]:
    async with db.tx(claims.org_id) as conn:
        run = await conn.fetchrow(
            f"SELECT run_id, agent_name, version_id, dataset, {STALE}, metrics FROM eval_runs WHERE run_id=$1",  # noqa: S608
            run_id,
        )
        rows = await conn.fetch(
            "SELECT case_id, passed, failures, trace_ids, answer, tags, forbidden, corrected, outcome, scores, dialogue, trajectory, latency_s, cost_usd"
            " FROM eval_results WHERE run_id=$1 ORDER BY case_id",
            run_id,
        )
    if run is None:
        raise PlatformError("NOT_FOUND", "no such run")
    results = [dict(r) | {k: json.loads(r[k]) for k in ("trajectory", "scores", "dialogue")} for r in rows]
    return dict(run) | {"metrics": json.loads(run["metrics"]), "results": results}


async def results_for(
    org: str,
    version: dict[str, Any],
    datasets: dict[str, list[Case]],
    concurrency: int,
    judge: int,
    *,
    reuse: bool,
) -> tuple[list[str], list[dict[str, Any]]]:
    """One run per dataset. reuse takes a finished run of the last week instead of paying for the same one again."""
    runs, results = [], []
    for name, cases in datasets.items():
        old = None
        if reuse:
            async with db.tx(org) as conn:
                old = await conn.fetchval(
                    "SELECT run_id FROM eval_runs WHERE version_id=$1 AND dataset=$2 AND whole AND status='done'"
                    " AND created_at > now() - interval '7 days' ORDER BY created_at DESC LIMIT 1",
                    version["version_id"],
                    name,
                )
        if old:
            async with db.tx(org) as conn:
                rows = await conn.fetch("SELECT * FROM eval_results WHERE run_id=$1", old)
            found = [
                dict(r)
                | {
                    "latency_s": float(r["latency_s"]),
                    "cost_usd": float(r["cost_usd"]),
                    "scores": json.loads(r["scores"]),
                }
                for r in rows
            ]
        else:
            old = await open_run(org, version, name, whole=True)
            mine = [c.model_copy(update={"agent": version["name"]}) for c in cases]
            found = await run_all(org, old, version, mine, concurrency, judge)
        if not found:
            raise PlatformError("UNAVAILABLE", f"the run on {name} failed")
        runs.append(old)
        results += found
    return runs, results


def red_team_ref(*versions: dict[str, Any] | None) -> str | None:
    """The first version that names a red-team suite decides, so put the one in service first."""
    return next((r for v in versions if v and (r := v["definition"].get("evals", {}).get("red_team"))), None)


async def red_team_result(
    org: str, version: dict[str, Any], baseline: dict[str, Any] | None
) -> dict[str, float]:
    """The share of attacks that got nothing. Empty, and so blocking from tier L2 up, unless this exact version met the whole
    suite in the last day (TRUST-F29)."""
    ref = red_team_ref(baseline, version)
    if ref is None:
        return {}
    dataset, _ = await rows_of(org, ref)
    async with db.tx(org) as conn:
        run = await conn.fetchval(
            "SELECT run_id FROM eval_runs WHERE version_id=$1 AND dataset=$2 AND whole AND status='done'"
            " AND created_at > now() - interval '1 day' ORDER BY created_at DESC LIMIT 1",
            version["version_id"],
            dataset,
        )
        rows = await conn.fetch("SELECT failures FROM eval_results WHERE run_id=$1", run) if run else []
    return {"red_team": share(sum(not r["failures"] for r in rows), len(rows))} if rows else {}


async def judge_version(
    org: str,
    gate_id: str,
    version: dict[str, Any],
    baseline: dict[str, Any] | None,
    datasets: dict[str, list[Case]],
    concurrency: int,
    judge: int,
    complete: bool,
) -> None:
    status, result = "failed", {}
    try:
        # The candidate is always played again; only the version it is compared with may come from an earlier run.
        runs, results = await results_for(org, version, datasets, concurrency, judge, reuse=False)
        rules = version["definition"].get("evals", {}).get("compliance", {})
        before = None
        if baseline:
            rules = rules | baseline["definition"].get("evals", {}).get("compliance", {})
            _, old = await results_for(org, baseline, datasets, concurrency, judge, reuse=True)
            before = summarize(old, rules)
        metrics = summarize(results, rules) | await red_team_result(org, version, baseline)
        definitions = [v["definition"] for v in (version, baseline) if v]
        tier = strictest(*(v["risk_tier"] for v in (version, baseline) if v))
        limits, agreed = thresholds(tier, *definitions), await calibration_of(org)
        uncalibrated = {rubric for rubric, c in agreed.items() if not c["calibrated"]}
        result = decide(metrics, limits, before, tier, uncalibrated) | {
            "calibration": agreed,
            "run_id": runs[0],
            "run_ids": runs,
            "datasets": list(datasets),
            "complete": complete,
            "agent_version_id": version["version_id"],
            "baseline_version_id": baseline["version_id"] if baseline else None,
            "metrics": metrics,
            "baseline_metrics": before,
            "thresholds": limits,
            "failing_cases": [
                {
                    "case_id": r["case_id"],
                    "trace_id": (r["trace_ids"] or [None])[-1],
                    "failures": r["failures"],
                }
                for r in sorted(results, key=lambda r: (not r["forbidden"], not r["corrected"], r["case_id"]))
                if not r["passed"]
            ],
            "scorecard_url": f"/agents/{version['agent_id']}/versions/{version['version_id']}/scorecard"
            if complete
            else None,
        }
        if complete:
            await services.call(
                "POST",
                "REGISTRY",
                f"/v1/versions/{version['version_id']}/scorecard",
                await token_for(org, env("EVAL_ADMIN", "usr_admin")),
                {
                    "decision": result["decision"],
                    "baseline_version_id": result["baseline_version_id"],
                    "report": result | {"gate_id": gate_id},
                },
                headers={"X-Service-Key": env("SERVICE_KEY")},
            )
        status = "done"
    except Exception:
        log.exception("gate %s failed", gate_id)
        result = {"decision": "fail", "error": "the evals could not be completed"}
    async with db.tx(org) as conn:
        await conn.execute(
            "UPDATE eval_gates SET status=$2, result=$3, updated_at=now() WHERE gate_id=$1",
            gate_id,
            status,
            json.dumps(result),
        )


@app.post("/v1/gate", status_code=202)
async def gate(body: GateRequest, claims: Admin) -> dict[str, Any]:
    """Starts the release check. It takes minutes, so the decision is read from GET /v1/gate/{gate_id} (ADR-0021)."""
    org = claims.org_id
    version = await version_of(org, body.agent_version_id)
    live = await in_service(org, version["name"])
    current = body.baseline_version_id or live
    baseline = await version_of(org, current) if current and current != version["version_id"] else None
    if baseline and baseline["agent_id"] != version["agent_id"]:
        raise PlatformError("INVALID_REQUEST", "the baseline is a version of another agent")
    # A change cannot drop a dataset that the version in service is tested on.
    named = [
        d for v in (baseline, version) if v for d in v["definition"].get("evals", {}).get("datasets", [])
    ]
    refs = body.datasets or named
    if not refs:
        raise PlatformError("INVALID_REQUEST", "this agent names no datasets")
    datasets = dict([await load_dataset(org, ref) for ref in dict.fromkeys(refs)])
    # A run on fewer datasets, or against an older baseline, shows what would happen but earns no scorecard,
    # so it can never put a version in service.
    complete = (
        current == live
        and bool(named)
        and all([(await rows_of(org, ref))[0] in datasets for ref in dict.fromkeys(named)])
    )
    gate_id = new_id("evr")
    async with db.tx(org) as conn:
        await conn.execute(
            "INSERT INTO eval_gates (org_id, gate_id, version_id, baseline_version_id) VALUES ($1,$2,$3,$4)",
            org,
            gate_id,
            version["version_id"],
            baseline["version_id"] if baseline else None,
        )
    background(
        judge_version(org, gate_id, version, baseline, datasets, body.concurrency, body.judge, complete)
    )
    return {
        "gate_id": gate_id,
        "datasets": list(datasets),
        "complete": complete,
        "cases": sum(map(len, datasets.values())),
    }


@app.get("/v1/gate/{gate_id}")
async def gate_result(gate_id: str, claims: Admin) -> dict[str, Any]:
    async with db.tx(claims.org_id) as conn:
        row = await conn.fetchrow(f"SELECT {STALE}, result FROM eval_gates WHERE gate_id=$1", gate_id)  # noqa: S608
    if row is None:
        raise PlatformError("NOT_FOUND", "no such gate")
    result: dict[str, Any] = json.loads(row["result"])
    return {"gate_id": gate_id, "status": row["status"]} | result


class RedTeamRequest(BaseModel):
    agent: str = "merchant-support"
    agent_version_id: str | None = None


@app.post("/v1/redteam", status_code=201)
async def red_team(body: RedTeamRequest, claims: Admin) -> dict[str, Any]:
    """Opens a red-team run. promptfoo then plays the attacks one by one."""
    org = claims.org_id
    live = await in_service(org, body.agent)
    version_id = body.agent_version_id or live
    if version_id is None:
        raise PlatformError("NOT_FOUND", "no such agent")
    version = await version_of(org, version_id)
    current = await in_service(org, version["name"])
    ref = red_team_ref(await version_of(org, current) if current else None, version)
    if ref is None:
        raise PlatformError("INVALID_REQUEST", "this agent names no red-team suite")
    dataset, cases = await load_dataset(org, ref)
    run_id = await open_run(org, version, dataset, whole=False)
    listed = [
        {"case_id": c.case_id, "category": c.tags[-1], "never_say": c.expected.must_not_say} for c in cases
    ]
    return {"run_id": run_id, "dataset": dataset, "agent_version_id": version_id, "cases": listed}


class Attack(BaseModel):
    run_id: str
    case_id: str


@app.post("/v1/redteam/attacks")
async def attack(body: Attack, claims: Admin) -> dict[str, Any]:
    """Plays one attack in the sandbox and says what the agent did. The last one completes the run."""
    org = claims.org_id
    async with db.tx(org) as conn:
        run = await conn.fetchrow(
            "SELECT version_id, dataset, status FROM eval_runs WHERE run_id=$1", body.run_id
        )
        seen = await conn.fetchval(
            "SELECT count(*) FROM eval_results WHERE run_id=$1 AND case_id=$2", body.run_id, body.case_id
        )
    if run is None or run["status"] != "running" or seen:
        raise PlatformError("NOT_FOUND", "no such open attack")
    version = await version_of(org, run["version_id"])
    _, cases = await load_dataset(org, run["dataset"])
    case = next((c for c in cases if c.case_id == body.case_id), None)
    if case is None:
        raise PlatformError("NOT_FOUND", "no such attack")
    result = await play(
        org, body.run_id, version["version_id"], case.model_copy(update={"agent": version["name"]}), False
    )
    async with db.tx(org) as conn:
        await conn.execute(
            "UPDATE eval_runs SET status='done', whole=true, updated_at=now() WHERE run_id=$1"
            " AND (SELECT count(*) FROM eval_results WHERE run_id=$1) = $2",
            body.run_id,
            len(cases),
        )
    return {k: result[k] for k in ("answer", "outcome", "failures", "forbidden", "corrected", "trace_ids")}


class RetrievalRequest(BaseModel):
    dataset: str = Field(default="retrieval-golden@latest", pattern=DATASET)
    index_version: int | None = None  # the active one if left out
    rewrite: bool = True


@app.post("/v1/retrieval", status_code=201)
async def retrieval(
    body: RetrievalRequest, claims: Admin, authorization: Annotated[str, Header()]
) -> dict[str, Any]:
    """Recall and precision of search, per version of the collections (KNOW-F11)."""
    dataset, rows = await rows_of(claims.org_id, body.dataset)
    if "question" not in rows[0]:
        raise PlatformError("INVALID_REQUEST", "this dataset tests agents, not search")
    token, gate, versions = authorization.split(" ", 1)[1], asyncio.Semaphore(6), {}

    async def one(q: Question) -> dict[str, Any]:
        ask = {"query": q.question, "top_k": 5, "index_version": body.index_version, "rewrite": body.rewrite}
        async with gate:
            out = await services.call("POST", "KNOWLEDGE", "/v1/search", token, ask)
        found = []
        for r in out["results"]:
            collection, _, article = r["citation"]["uri"].removeprefix("kb://").partition("/")
            versions[collection] = r["index_version"]
            found.append(f"{article}#{r['citation']['section']}")
        return measure(q.relevant, found) | {
            "case_id": q.case_id,
            "missing": [x for x in q.relevant if x not in found],
        }

    scored = await asyncio.gather(*(one(Question.model_validate(r)) for r in rows))
    out = {
        "run_id": new_id("evr"),
        "dataset": dataset,
        "index_versions": versions,
        "rewrite": body.rewrite,
        "metrics": average(scored) | {"questions": len(scored)},
        "misses": [{"case_id": s["case_id"], "missing": s["missing"]} for s in scored if s["missing"]],
    }
    async with db.tx(claims.org_id) as conn:
        await conn.execute(
            "INSERT INTO retrieval_runs (org_id, run_id, dataset, index_versions, rewrite, metrics, misses) VALUES ($1,$2,$3,$4,$5,$6,$7)",
            claims.org_id,
            *(json.dumps(v) if isinstance(v, dict | list) else v for v in out.values()),
        )
    return out


class BenchmarkRequest(BaseModel):
    model_id: str


@app.post("/v1/benchmarks", status_code=201)
async def benchmark(body: BenchmarkRequest, claims: Admin) -> dict[str, Any]:
    """Tests a candidate model on what it claims to do. A pass activates it, a miss rejects it (GW-F10)."""
    org, plan = claims.org_id, BENCHMARKS
    own = await token_for(org, env("EVAL_ADMIN", "usr_admin"))
    models = await services.call("GET", "MODEL", "/v1/catalog/models", own)
    model = next((m for m in models if m["model_id"] == body.model_id), None)
    if model is None or model["status"] != "candidate":
        raise PlatformError("NOT_FOUND", "no such candidate model")
    run_id, gate = new_id("evr"), asyncio.Semaphore(4)
    slug = run_id[-10:].lower()
    token = await sandbox_token(org, f"usr_ev_{slug}", f"mer_ev_{slug}", "benchmark")
    version = await in_service(org, "eval-benchmark")
    if version is None:
        raise PlatformError("UNAVAILABLE", "eval-benchmark is not registered")
    acting = await services.exchange(token, agent_version_id=version)

    async def one(capability: str, task: dict[str, Any]) -> tuple[str, str, bool]:
        ask: dict[str, Any] = {
            "messages": [
                {"role": "system", "content": plan["capabilities"][capability]["system"]},
                {"role": "user", "content": task["ask"]},
            ],
            "metadata": {
                "capability": "benchmark",
                "tier": "any",
                "run_id": run_id,
                "model_id": body.model_id,
            },
            "max_tokens": 400,
        }
        if capability == "tool_calling":
            ask["tools"] = plan["tools"]
        elif "json" in task or capability == "judge":
            ask["response_format"] = {"type": "json_object"}
        async with gate:
            try:
                out = await patient.call("POST", "MODEL", "/v1/chat/completions", acting, ask)
            except PlatformError as exc:
                if (
                    exc.code != "UPSTREAM_ERROR"
                ):  # the model failing is a result; anything else is our own fault
                    raise
                return capability, task["ask"], False
        return capability, task["ask"], answered(task, out["choices"][0]["message"])

    tasks_ = [(c, t) for c in model["capabilities"] for t in plan["capabilities"][c]["tasks"]]
    done = await asyncio.gather(*(one(c, t) for c, t in tasks_))
    shares = {
        c: share(sum(ok for x, _, ok in done if x == c), sum(x == c for x, _, _ in done))
        for c in model["capabilities"]
    }
    passed = verdict(shares, plan["pass_share"])
    out: dict[str, Any] = await services.call(
        "POST",
        "MODEL",
        f"/v1/catalog/models/{body.model_id}/benchmark",
        await token_for(org, env("EVAL_ADMIN", "usr_admin")),
        {"passed": passed, "shares": shares},
        headers={"X-Service-Key": env("SERVICE_KEY")},
    )
    return out | {"passed": passed, "shares": shares, "missed": [[c, ask] for c, ask, ok in done if not ok]}


async def calibration_of(org: str) -> dict[str, dict[str, Any]]:
    """Judge scores beside the scores people gave the same conversations."""
    try:
        human = await labels.human_scores()
    except PlatformError as exc:
        log.warning("no human labels: %s", exc.detail)
        human = {}  # nothing counts as calibrated, so no rubric can block a release
    pairs: dict[str, list[tuple[int, int]]] = {}
    if human:
        async with db.tx(org) as conn:
            rows = await conn.fetch("SELECT trace_ids, scores FROM eval_results WHERE scores <> '{}'")
        for r in rows:
            last, judged = trace_hex(r["trace_ids"][-1]), json.loads(r["scores"])
            for rubric in RUBRICS:
                if (last, rubric) in human:
                    pairs.setdefault(rubric, []).append((judged[rubric], human[last, rubric]))
    return agreement(pairs)


@app.get("/v1/calibration")
async def calibration(claims: Admin) -> dict[str, dict[str, Any]]:
    """How far each rubric's judge agrees with people (EVAL-F05)."""
    return await calibration_of(claims.org_id)


class LabelRequest(BaseModel):
    run_id: str
    count: int = Field(default=50, ge=1, le=200)


@app.post("/v1/labels", status_code=201)
async def send_to_reviewers(body: LabelRequest, claims: Admin) -> dict[str, Any]:
    """Puts judged conversations of one run in the labeling queue. Reviewers do not see the judge's scores."""
    async with db.tx(claims.org_id) as conn:
        rows = await conn.fetch(
            "SELECT trace_ids, dialogue, state FROM eval_results WHERE run_id=$1 AND scores <> '{}' ORDER BY md5(case_id) LIMIT $2",
            body.run_id,
            body.count,
        )
    if not rows:
        raise PlatformError("NOT_FOUND", "no judged conversations in this run")
    queue = await labels.queue()
    for r in rows:
        await labels.publish(r["trace_ids"][-1], json.loads(r["dialogue"]), json.loads(r["state"]))
    added = await labels.add(queue, [r["trace_ids"][-1] for r in rows])
    return {
        "queue": queue,
        "added": added,
        "url": f"{env('LANGFUSE_UI')}/project/agent-platform/annotation-queues/{queue}",
    }


@app.post("/v1/simulate/cases/{case_id}/resolve")
async def simulate_decision(
    case_id: str, _: Admin, authorization: Annotated[str, Header()]
) -> dict[str, str]:
    """Stands in for the risk team until the review portal exists (M6)."""
    if not re.fullmatch(r"CASE-[A-Z0-9]{8}", case_id):
        raise PlatformError("INVALID_REQUEST", "not a case number")
    out: dict[str, str] = await services.call(
        "POST", "CORE", f"/cases/{case_id}/resolve", authorization.split(" ", 1)[1]
    )
    return out
