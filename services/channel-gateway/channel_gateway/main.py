"""Where users reach agents: builds the envelope, screens input, starts runs, streams answers."""

import base64
import hashlib
import hmac
import json
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from common.auth import Claims, require_claims, verify
from common.clients import Services
from common.config import env
from common.errors import PlatformError
from common.ids import new_id
from common.service import create_app
from common.tenancy import TenantDB, owned_session
from common.vault import seal, unseal_rows
from fastapi import Depends, FastAPI, Header, Request
from fastapi.responses import Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from redis.asyncio import Redis
from schemas.envelope import Envelope
from telemetry.setup import request_trace, span

db: TenantDB
services: Services
redis: Redis
CAPABILITIES = {
    "clover_device": {"cards": True, "confirmations": True, "voice": False, "markdown": False},
    "web_chat": {"cards": True, "confirmations": True, "voice": False, "markdown": True},
    "merchant_dashboard": {"cards": True, "confirmations": True, "voice": False, "markdown": True},
    "crm_sidebar": {"cards": True, "confirmations": True, "voice": False, "markdown": True},
    "portal": {"cards": True, "confirmations": True, "voice": False, "markdown": True},
    "sms": {"cards": False, "confirmations": True, "voice": False, "markdown": False},
}
Channel = Literal["clover_device", "web_chat", "merchant_dashboard", "crm_sidebar", "portal", "sms"]


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    global db, services, redis
    db, services = await TenantDB.connect(env("DATABASE_URL")), Services(timeout_s=20)
    redis = Redis.from_url(env("REDIS_URL"), decode_responses=True, socket_timeout=30)
    yield
    await redis.aclose()
    await services.close()
    await db.close()


async def ready() -> None:
    await db.ping()
    await redis.ping()


app = create_app("channel-gateway", ready=ready, lifespan=lifespan)


def user(claims: Annotated[Claims, Depends(require_claims)]) -> Claims:
    if claims.actor:
        raise PlatformError("FORBIDDEN", "channels are for people, not agents")
    return claims


User = Annotated[Claims, Depends(user)]
Auth = Annotated[str, Header()]


class SignIn(BaseModel):
    org_id: str
    user_id: str
    subtenant_id: str | None = None


@app.post("/v1/dev/token")
async def sign_in(body: SignIn) -> dict[str, Any]:
    """Demo sign-in, passed to identity-service, which refuses it unless dev mode is on."""
    out: dict[str, Any] = await services.call("POST", "IDENTITY", "/v1/dev/token", "none", body.model_dump())
    return out


async def delegate(token: str, agent_name: str, session_id: str = "") -> tuple[str, str]:
    """The version that serves this conversation. A session always lands on the same side of a canary split."""
    agents = await services.call("GET", "REGISTRY", "/v1/agents", token)
    found = next((a for a in agents if a["name"] == agent_name), None)
    if found is None:
        raise PlatformError("NOT_FOUND", "this assistant is not available right now")
    version, canary = found["version_id"], found["canary"]
    if (
        canary
        and session_id
        and int(hashlib.sha256(session_id.encode()).hexdigest(), 16) % 100 < canary["percent"]
    ):
        version = canary["version_id"]
    return await services.exchange(token, agent_version_id=version), version


async def session_of(claims: Claims, session_id: str) -> dict[str, Any]:
    async with db.tx(claims.org_id) as conn:
        return await owned_session(conn, session_id, claims.sub, claims.subtenant_id)


async def history(claims: Claims, session_id: str) -> list[dict[str, Any]]:
    async with db.tx(claims.org_id) as conn:
        rows = await conn.fetch(
            "SELECT role, content FROM messages WHERE session_id=$1 ORDER BY created_at DESC, message_id DESC LIMIT 6",
            session_id,
        )
        return await unseal_rows(conn, reversed(rows), "content")


class MessageIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    channel: Channel
    target_agent: str = "merchant-support"
    session_id: str | None = None
    agent_version_id: str | None = None  # evals only: test exactly this version
    locale: str = "en-US"


@app.post("/v1/messages", status_code=202)
async def message(body: MessageIn, claims: User, authorization: Auth) -> dict[str, str]:
    token = authorization.split(" ", 1)[1]
    trace_id = new_id("trc")
    with request_trace(trace_id), span("channel", body.channel):
        if body.session_id:
            await session_of(claims, body.session_id)
        session_id = body.session_id or new_id("ses")
        if body.agent_version_id and not claims.dry_run:
            raise PlatformError("FORBIDDEN", "only a dry run can choose a version")
        if body.agent_version_id:
            version = body.agent_version_id
            delegated = await services.exchange(token, agent_version_id=version)
        else:
            delegated, version = await delegate(token, body.target_agent, session_id)
        # Screened before it is stored or passed on. If the check cannot run, the message is refused.
        checked = await services.call(
            "POST",
            "GUARDRAIL",
            "/v1/check",
            delegated,
            {
                "checkpoint": "input",
                "agent_version_id": version,
                "trace_id": trace_id,
                "org_id": claims.org_id,
                "content": {"text": body.text},
            },
        )
        if checked["action"] in ("block", "escalate"):
            raise PlatformError(
                "POLICY_DENIED",
                "I can't act on a request like that. I can help with your card readers and deposits.",
            )
        text = checked["content"]["text"]
        envelope = Envelope.model_validate(
            {
                "request_id": new_id("req"),
                "session_id": session_id,
                "trace_id": trace_id,
                "org_id": claims.org_id,
                "subtenant_id": claims.subtenant_id,
                "channel": body.channel,
                "content": {"text": text},
                "locale": body.locale,
                "actor": {
                    "user_id": claims.sub,
                    "roles": claims.roles,
                    "auth_strength": "device_session" if body.channel == "clover_device" else "session",
                },
                "capabilities": CAPABILITIES[body.channel],
                "target_agent": body.target_agent,
                "trigger": {"type": "message"},
                "received_at": datetime.now(UTC),
            }
        )
        async with db.tx(claims.org_id) as conn:
            await conn.execute(
                "INSERT INTO sessions (org_id, session_id, subtenant_id, user_id, channel, agent_name) VALUES ($1,$2,$3,$4,$5,$6)"
                " ON CONFLICT (org_id, session_id) DO UPDATE SET updated_at=now()",
                claims.org_id,
                session_id,
                claims.subtenant_id,
                claims.sub,
                body.channel,
                body.target_agent,
            )
            await conn.execute(
                "INSERT INTO messages (org_id, message_id, session_id, trace_id, role, content) VALUES ($1,$2,$3,$4,'user',$5)",
                claims.org_id,
                new_id("msg"),
                session_id,
                trace_id,
                await seal(conn, claims.org_id, claims.subtenant_id, text),
            )
        run = await services.call(
            "POST",
            "RUNTIME",
            "/v1/runs",
            delegated,
            {"envelope": envelope.model_dump(mode="json")},
        )
    return {
        "session_id": session_id,
        "run_id": run["run_id"],
        "trace_id": trace_id,
        "stream_url": f"/v1/streams/{session_id}",
    }


def render(item: dict[str, str], can: dict[str, bool]) -> dict[str, str]:
    """Agents send cards. A channel that cannot show them gets the same content as text (CHAN-F04)."""
    if can.get("cards", True) or item["event"] not in ("card", "confirmation_request"):
        return item
    d = json.loads(item["data"])
    lines = [d.get("title", ""), d.get("body", "")]
    lines += [f"{c['title']}: {c['uri']}" for c in d.get("citations", [])]
    if item["event"] == "confirmation_request":
        lines.append("Reply YES to go ahead or NO to stop.")
    text = {"text": "\n".join(x for x in lines if x)}
    if item["event"] == "confirmation_request":
        text |= {"request_id": d["request_id"], "expires_at": d["expires_at"]}
    return {"event": "text", "data": json.dumps(text)}


@app.get("/v1/streams/{session_id}")
async def stream(session_id: str, claims: User, request: Request, after: str = "0") -> StreamingResponse:
    channel = (await session_of(claims, session_id))["channel"]

    async def events() -> AsyncIterator[str]:
        last = after
        while not await request.is_disconnected():
            batch: Any = await redis.xread(
                {f"stream:{claims.org_id}:{session_id}": last}, block=5_000, count=50
            )
            if not batch:
                yield ": keep-alive\n\n"
            for _, entries in batch or []:
                for last, item in entries:  # noqa: B020 - last is the resume point
                    item = render(item, CAPABILITIES.get(channel, {}))
                    yield f"id: {last}\nevent: {item['event']}\ndata: {item['data']}\n\n"

    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})


class Answer(BaseModel):
    option: Literal["approved", "rejected"]
    session_id: str


@app.post("/v1/confirmations/{request_id}", status_code=202)
async def confirmation(request_id: str, body: Answer, claims: User, authorization: Auth) -> dict[str, str]:
    token = authorization.split(" ", 1)[1]
    await session_of(claims, body.session_id)
    async with db.tx(claims.org_id) as conn:
        # The version that asked gets the answer, even if another one went live in between.
        version = await conn.fetchval(
            "SELECT version_id FROM runs WHERE waiting_for=$1 AND session_id=$2", request_id, body.session_id
        )
    if version is None:
        raise PlatformError("NOT_FOUND", "nothing is waiting for this answer")
    await services.call(
        "POST", "APPROVAL", f"/v1/requests/{request_id}:decide", token, {"decision": body.option}
    )
    delegated = await services.exchange(token, agent_version_id=version)
    out: dict[str, str] = await services.call(
        "POST", "RUNTIME", "/v1/runs:resume", delegated, {"request_id": request_id}
    )
    return out


@app.get("/v1/confirmations")
async def open_confirmations(claims: User) -> list[dict[str, Any]]:
    """What waits for this person's yes or no, also when an event started the agent and no page was open."""
    async with db.tx(claims.org_id) as conn:
        rows = await conn.fetch(
            "SELECT r.session_id, r.waiting_for, s.agent_name FROM runs r JOIN sessions s USING (org_id, session_id)"
            " WHERE r.user_id=$1 AND r.subtenant_id IS NOT DISTINCT FROM $2 AND r.status='waiting' AND r.waiting_for LIKE 'apr_%'"
            " ORDER BY r.updated_at DESC LIMIT 20",
            claims.sub,
            claims.subtenant_id,
        )
    out = []
    for r in rows:
        past: Any = await redis.xrevrange(f"stream:{claims.org_id}:{r['session_id']}", count=50)
        for _, item in past:
            asked = json.loads(item["data"]) if item["event"] == "confirmation_request" else {}
            if asked.get("request_id") == r["waiting_for"]:
                if datetime.fromisoformat(asked["expires_at"]) > datetime.now(UTC):
                    out.append(asked | {"session_id": r["session_id"], "agent": r["agent_name"]})
                break
    return out


class Feedback(BaseModel):
    trace_id: str
    type: Literal["thumbs", "correction"]
    value: str = Field(max_length=2000)


@app.post("/v1/feedback", status_code=201)
async def feedback(body: Feedback, claims: User, authorization: Auth) -> dict[str, str]:
    delegated, version = await delegate(authorization.split(" ", 1)[1], "merchant-support")
    checked = await services.call(
        "POST",
        "GUARDRAIL",
        "/v1/check",
        delegated,
        {
            "checkpoint": "input",
            "agent_version_id": version,
            "org_id": claims.org_id,
            "content": {"text": body.value},
        },
    )
    event_id = new_id("evr")
    async with db.tx(claims.org_id) as conn:
        owned = await conn.fetchval(
            "SELECT 1 FROM runs WHERE trace_id=$1 AND user_id=$2 AND subtenant_id IS NOT DISTINCT FROM $3",
            body.trace_id,
            claims.sub,
            claims.subtenant_id,
        )
        if not owned:
            raise PlatformError("NOT_FOUND", "no such conversation")
        await conn.execute(
            "INSERT INTO feedback_events (org_id, event_id, trace_id, user_id, type, value, thumb) VALUES ($1,$2,$3,$4,$5,$6,$7)",
            claims.org_id,
            event_id,
            body.trace_id,
            claims.sub,
            body.type,
            await seal(conn, claims.org_id, claims.subtenant_id, checked["content"]["text"]),
            body.value if body.type == "thumbs" and body.value in ("up", "down") else None,
        )
    return {"event_id": event_id}


@app.get("/v1/sessions/{session_id}/messages")
async def messages(session_id: str, claims: User) -> list[dict[str, Any]]:
    await session_of(claims, session_id)
    return json.loads(json.dumps(await history(claims, session_id)))  # type: ignore[no-any-return]


class Notification(BaseModel):
    channel: Literal["sms", "email", "crm_sidebar"]
    body: str = Field(min_length=1, max_length=8000)
    run_id: str
    idempotency_key: str
    subject_key: str | None = Field(
        None, max_length=120
    )  # one message per user about this, whichever run sends it


@app.post("/v1/notifications", status_code=201)
async def notify(
    body: Notification, claims: Annotated[Claims, Depends(require_claims)], authorization: Auth
) -> dict[str, str]:
    """Agents only, to their own user, on channels their definition lists. Delivery is a mock inbox (CHAN-F08)."""
    if not claims.actor:
        raise PlatformError("FORBIDDEN", "only an agent can send notifications")
    if body.channel == "sms" and len(body.body) > 480:
        raise PlatformError("INVALID_REQUEST", "a text message holds up to 480 characters")
    version = await services.call(
        "GET", "REGISTRY", f"/v1/versions/{claims.actor}", authorization.split(" ", 1)[1]
    )
    if body.channel not in version["definition"].get("channels", {}).get("notifications", []):
        raise PlatformError("POLICY_DENIED", f"this agent may not send {body.channel}")
    async with db.tx(claims.org_id) as conn:
        owned = await conn.fetchval(
            "SELECT 1 FROM runs WHERE run_id=$1 AND user_id=$2 AND version_id=$3 AND subtenant_id IS NOT DISTINCT FROM $4",
            body.run_id,
            claims.sub,
            claims.actor,
            claims.subtenant_id,
        )
        if not owned:
            raise PlatformError("NOT_FOUND", "no such run")
        await conn.execute(
            "INSERT INTO notifications (org_id, notification_id, subtenant_id, user_id, channel, body, run_id, idempotency_key, subject_key)"
            " VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9) ON CONFLICT DO NOTHING",
            claims.org_id, new_id("ntf"), claims.subtenant_id, claims.sub, body.channel,
            await seal(conn, claims.org_id, claims.subtenant_id, body.body), body.run_id, body.idempotency_key, body.subject_key,
        )  # fmt: skip
    return {"status": "sent"}


@app.get("/v1/notifications")
async def inbox(claims: User) -> list[dict[str, Any]]:
    async with db.tx(claims.org_id) as conn:
        rows = await conn.fetch(
            "SELECT channel, body, created_at FROM notifications WHERE user_id=$1 AND subtenant_id IS NOT DISTINCT FROM $2"
            " ORDER BY created_at DESC LIMIT 20",
            claims.sub,
            claims.subtenant_id,
        )
        return await unseal_rows(conn, rows, "body")


@app.get("/v1/reviews/{queue}")
async def review_queue(queue: str, claims: User, authorization: Auth) -> list[dict[str, Any]]:
    """For reviewers. approval-service checks that this person reviews this queue."""
    if not re.fullmatch(r"[a-z-]+", queue):
        raise PlatformError("NOT_FOUND", "no such queue")
    out: list[dict[str, Any]] = await services.call(
        "GET", "APPROVAL", f"/v1/queues/{queue}", authorization.split(" ", 1)[1]
    )
    return out


class Review(BaseModel):
    decision: Literal["approved", "rejected"]
    note: str | None = Field(default=None, max_length=500)


@app.post("/v1/reviews/{request_id}")
async def review(request_id: str, body: Review, claims: User, authorization: Auth) -> dict[str, str]:
    if not re.fullmatch(r"apr_[0-9A-Z]{26}", request_id):
        raise PlatformError("NOT_FOUND", "no such request")
    token = authorization.split(" ", 1)[1]
    out = await services.call(
        "POST", "APPROVAL", f"/v1/requests/{request_id}:decide", token, body.model_dump()
    )
    return {"request_id": request_id, "status": out["status"]}


@app.get("/v1/agents/{name}/versions")
async def agent_versions(name: str, _: User, authorization: Auth) -> list[dict[str, Any]]:
    """For the agent page. registry-service checks that this person is an administrator."""
    if not re.fullmatch(r"[a-z][a-z0-9-]{1,60}", name):
        raise PlatformError("NOT_FOUND", "no such agent")
    out: list[dict[str, Any]] = await services.call(
        "GET", "REGISTRY", f"/v1/agents/{name}/versions", authorization.split(" ", 1)[1]
    )
    return out


def fallback() -> dict[str, Any]:
    """Help that needs no other service. Read once at start from the pack that this deployment serves (CHAN-F10)."""
    pack = Path(env("PACK_DIR", "packs/merchant"))
    out: dict[str, Any] = yaml.safe_load((pack / "degraded.yaml").read_text())
    for article in out["articles"]:
        _, head, text = (pack / "knowledge" / article.pop("file")).read_text().split("---\n", 2)
        sections = re.split(r"^## (.+)\n", text, flags=re.M)[1:]
        article["title"] = yaml.safe_load(head)["title"]
        article["sections"] = [
            {"title": t, "text": s.strip()} for t, s in zip(sections[::2], sections[1::2], strict=True)
        ]
    return out


HELP = fallback()


@app.get("/v1/help")
async def help_without_the_assistant() -> dict[str, Any]:
    """Public help text and the support number. Pages load it at the start, so they have it when something fails."""
    return HELP


# ---- Events and schedules start agents (CHAN-F06, ORCH-F09). Only workflow-worker calls these. ----


def worker(x_service_key: Annotated[str, Header()]) -> None:
    if not hmac.compare_digest(x_service_key.encode(), env("WORKER_KEY").encode()):
        raise PlatformError("UNAUTHENTICATED", "invalid service key")


class DomainEvent(BaseModel):
    org_id: str
    name: str
    key: str = Field(max_length=200)
    user_id: str | None = None
    subtenant_id: str | None = None
    data: dict[str, Any] = {}


@app.post("/v1/triggers:match", dependencies=[Depends(worker)])
async def match(event: DomainEvent) -> list[dict[str, Any]]:
    """The agents in service whose definition names this event."""
    async with db.tx(event.org_id) as conn:
        rows = await conn.fetch(
            "SELECT a.name AS agent, coalesce((e->>'offset_minutes')::int, 0) AS offset_minutes FROM agents a"
            " JOIN agent_versions v USING (org_id, agent_id), LATERAL jsonb_array_elements(coalesce(v.definition->'triggers'->'events','[]')) e"
            " WHERE v.stage='live' AND a.status<>'retired' AND e->>'topic'='domain.events' AND e->>'name'=$1 ORDER BY 1",
            event.name,
        )
    return [dict(r) for r in rows]


@app.post("/v1/triggers:schedules", dependencies=[Depends(worker)])
async def schedules() -> list[dict[str, str]]:
    return await db.scheduled_agents()


class Triggered(BaseModel):
    event: DomainEvent
    agent: str
    trigger_id: str


@app.post("/v1/triggers:start", status_code=202, dependencies=[Depends(worker)])
async def start_from_event(body: Triggered) -> dict[str, str]:
    """Safe to repeat: the session's ID comes from the trigger, and a session that has a run is not started again."""
    e, scheduled = body.event, body.event.name == "schedule"
    acting = await services.trigger_token(
        org_id=e.org_id, agent=body.agent, event=None if scheduled else e.name, user_id=e.user_id, subtenant_id=e.subtenant_id
    )  # fmt: skip
    claims = verify(acting["access_token"], env("JWT_PUBLIC_KEY"))
    digest = hashlib.sha256(f"{body.trigger_id}:{body.agent}".encode()).digest()
    session_id = "ses_" + base64.b32encode(digest).decode()[:26]
    # Facts only. Longer text would be instructions from outside that no check has seen.
    data = {
        k: v
        for k, v in e.data.items()
        if isinstance(v, int | float) or (isinstance(v, str) and len(v) <= 200)
    }
    trace_id = new_id("trc")
    with request_trace(trace_id), span("channel", "event"):
        version = await services.call(
            "GET", "REGISTRY", f"/v1/versions/{claims.actor}", acting["access_token"]
        )
        channel = next(
            (s for s in version["definition"]["channels"]["surfaces"] if s in CAPABILITIES), "web_chat"
        )
        async with db.tx(e.org_id) as conn:
            await conn.execute(
                "INSERT INTO sessions (org_id, session_id, subtenant_id, user_id, channel, agent_name) VALUES ($1,$2,$3,$4,$5,$6)"
                " ON CONFLICT DO NOTHING",
                e.org_id, session_id, e.subtenant_id, claims.sub, channel, body.agent,
            )  # fmt: skip
            running = await conn.fetchval("SELECT run_id FROM runs WHERE session_id=$1 LIMIT 1", session_id)
        if running:
            return {"run_id": running, "session_id": session_id}
        envelope = Envelope.model_validate(
            {
                "request_id": new_id("req"), "session_id": session_id, "trace_id": trace_id, "org_id": e.org_id,
                "subtenant_id": e.subtenant_id, "channel": channel, "content": {"text": ""},
                "actor": {"user_id": claims.sub, "roles": claims.roles, "auth_strength": "none"},
                "capabilities": CAPABILITIES[channel], "target_agent": body.agent, "received_at": datetime.now(UTC),
                "trigger": {
                    "type": "schedule" if scheduled else "event", "topic": "domain.events", "name": e.name,
                    "data": data | {"key": e.key},
                },
            }
        )  # fmt: skip
        run = await services.call(
            "POST",
            "RUNTIME",
            "/v1/runs",
            acting["access_token"],
            {"envelope": envelope.model_dump(mode="json")},
        )
    return {"run_id": run["run_id"], "session_id": session_id}


# What the portal pages may reach. The service behind each path checks what this person may do.
PORTAL = [
    ("GET", r"kill-switch(/targets)?", "REGISTRY"),
    ("POST", r"kill-switch", "REGISTRY"),
    ("GET", r"interactions", "AUDIT"),
    ("GET", r"traces/trc_[0-9A-Z]{26}/evidence", "AUDIT"),
    ("GET", r"verify", "AUDIT"),
    ("GET", r"incidents", "FINOPS"),
    ("GET", r"showback|portfolio", "FINOPS"),
    ("GET", r"memories/proposed", "MEMORY"),
    ("POST", r"memories/mem_[0-9A-Z]{26}/review", "MEMORY"),
    ("GET", r"experiments", "EVAL"),
    ("POST", r"experiments(/exp_[0-9A-Z]{26}/finish)?", "EVAL"),
    ("GET", r"candidates", "EVAL"),
    ("POST", r"candidates/evr_[0-9A-Z]{26}", "EVAL"),
]


@app.api_route("/v1/portal/{path:path}", methods=["GET", "POST"])
async def portal(path: str, request: Request, _: User, authorization: Auth) -> Response:
    found = next((s for m, p, s in PORTAL if m == request.method and re.fullmatch(p, path)), None)
    if found is None:
        raise PlatformError("NOT_FOUND", "no such page")
    try:
        body = json.loads(await request.body()) if request.method == "POST" else None
    except ValueError as exc:
        raise PlatformError("INVALID_REQUEST", "the request is not JSON") from exc
    token = authorization.split(" ", 1)[1]
    r = await services.fetch(
        request.method, found, f"/v1/{path}", token, body, params=dict(request.query_params)
    )
    keep = {k: r.headers[k] for k in ("content-type", "content-disposition") if k in r.headers}
    return Response(r.content, r.status_code, keep)


app.mount("/demo", StaticFiles(directory="apps/demo-channels", html=True))
