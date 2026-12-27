"""Simulated merchant systems. Every query is scoped to the merchant named in the token."""

import asyncio
import re
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal

from common.auth import Claims, claims_for, require_claims, tool_scope
from common.config import env
from common.errors import PlatformError
from common.events import Outbox, consume
from common.service import create_app
from common.tenancy import TenantDB
from fastapi import Depends, FastAPI, Header
from pydantic import BaseModel, ConfigDict, Field, model_validator
from ulid import ULID

from merchant_mock_api import records

db: TenantDB
events: Outbox
CURRENT_FIRMWARE = "4.3"
SANDBOX = env("SANDBOX", "false") == "true"


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    global db, events
    db = await TenantDB.connect(env("DATABASE_URL"))
    events = Outbox(db)
    listener = (
        None if SANDBOX else asyncio.create_task(consume("approvals.decided", "merchant-core", on_decision))
    )
    yield
    if listener:
        listener.cancel()
        await asyncio.gather(listener, return_exceptions=True)
    await events.stop()
    await db.close()


async def ready() -> None:
    await db.ping()


app = create_app("mock-domain-apis", ready=ready, lifespan=lifespan)
Caller = Annotated[Claims, Depends(require_claims)]


def tool(*names: str) -> Any:
    """Agents get in only with a token for exactly this tool, and dry runs only in the sandbox."""
    check = claims_for(*names)

    async def allowed(authorization: Annotated[str | None, Header()] = None) -> Claims:
        claims = await check(authorization)
        if claims.dry_run != SANDBOX:
            raise PlatformError("FORBIDDEN", "dry runs and live systems never mix")
        return claims

    return Depends(allowed)


async def one(claims: Claims, sql: str, *args: Any) -> dict[str, Any]:
    async with db.tx(claims.org_id) as conn:
        row = await conn.fetchrow(sql, claims.subtenant_id, *args)
    if row is None:
        raise PlatformError("NOT_FOUND", "not found for this merchant")
    return dict(row)


def health(d: dict[str, Any]) -> dict[str, Any]:
    keys = ("device_id", "location", "firmware", "bluetooth_drops_today", "battery_pct")
    stable = d["bluetooth_drops_today"] < 3
    return {k: d[k] for k in keys} | {
        "latest_firmware": CURRENT_FIRMWARE,
        "connection": "stable" if stable else "unstable",
    }


@app.get("/devices")
async def devices(claims: Annotated[Claims, tool("merchant-devices.get_device_health")]) -> dict[str, Any]:
    async with db.tx(claims.org_id) as conn:
        rows = await conn.fetch(
            "SELECT * FROM mock_devices WHERE subtenant_id=$1 ORDER BY device_id", claims.subtenant_id
        )
    return {"devices": [health(dict(r)) for r in rows]}


@app.post("/devices/{device_id}/restart")
async def restart(
    device_id: str, claims: Annotated[Claims, tool("merchant-devices.restart_device")]
) -> dict[str, Any]:
    d = await one(
        claims, "SELECT device_id FROM mock_devices WHERE subtenant_id=$1 AND device_id=$2", device_id
    )
    return d | {"status": "restarted"}


@app.post("/devices/{device_id}/firmware")
async def firmware(
    device_id: str, claims: Annotated[Claims, tool("merchant-devices.push_firmware_update")]
) -> dict[str, Any]:
    d = await one(claims, "SELECT * FROM mock_devices WHERE subtenant_id=$1 AND device_id=$2", device_id)
    if d["update_fails"]:
        return {"device_id": device_id, "status": "failed", "firmware": d["firmware"]}
    d = await one(
        claims,
        "UPDATE mock_devices SET firmware=$3, bluetooth_drops_today=0, updated_at=now()"
        " WHERE subtenant_id=$1 AND device_id=$2 RETURNING *",
        device_id,
        CURRENT_FIRMWARE,
    )
    return {"device_id": device_id, "status": "updated", "firmware": d["firmware"]}


@app.get("/deposits/latest")
async def deposit(claims: Annotated[Claims, tool("merchant-payments.get_deposit_status")]) -> dict[str, Any]:
    if "merchant_owner" not in claims.roles:
        raise PlatformError("FORBIDDEN", "deposit data is for the owner only")
    d = await one(
        claims, "SELECT * FROM mock_deposits WHERE subtenant_id=$1 ORDER BY business_date DESC LIMIT 1"
    )
    return {
        "business_date": d["business_date"].isoformat(),
        "amount_usd": float(d["amount_usd"]),
        "status": d["status"],
        "hold_reason": d["hold_reason"],
        "bank_last4": d["bank_last4"],
        "internal_risk_score": float(d["internal_risk_score"] or 0),
    }


@app.post("/tools/{name}")
async def record_tool(
    name: str, args: dict[str, Any], claims: Annotated[Claims, tool(*records.TOOLS)]
) -> dict[str, Any]:
    if name not in records.TOOLS or claims.scopes != [tool_scope(name)]:
        raise PlatformError("FORBIDDEN", "this token does not cover this tool")
    async with db.tx(claims.org_id) as conn:
        return await records.TOOLS[name](conn, claims, args)


class CoreEvent(BaseModel):
    """What a core system announces. user_id: whom it concerns; the agent acts for this person."""

    name: str = Field(pattern=r"^[a-z_]+$")
    key: str = Field(min_length=1, max_length=100)
    subtenant_id: str | None = None
    user_id: str | None = None
    occurs_at: float | None = None  # for something that lies ahead, such as a meeting
    data: dict[str, Any] = {}


@app.post("/events", status_code=202)
async def announce(body: CoreEvent, claims: Caller) -> dict[str, str]:
    """Plays the core systems in the demo (dev only)."""
    if env("FIXTURES", "false") != "true" or "platform_admin" not in claims.roles or claims.actor:
        raise PlatformError("NOT_FOUND", "not found")
    if body.name == "documents_received":
        async with db.tx(claims.org_id) as conn:
            app_ = await records.get(conn, claims, "application", body.key)
            await records.put(conn, claims.org_id, "", "application", body.key, app_ | {"missing": []})
    event = body.model_dump() | {"org_id": claims.org_id, "occurred_at": time.time()}
    async with db.tx(claims.org_id) as conn:
        await events.add(conn, "domain.events", event)
    events.send_soon()
    return {"status": "sent"}


class CaseIn(BaseModel):
    kind: Literal["support", "risk"]
    summary: str


@app.post("/cases")
async def create_case(
    body: CaseIn,
    claims: Annotated[Claims, tool("merchant-cases.create_support_case", "merchant-cases.create_risk_case")],
) -> dict[str, Any]:
    if claims.scopes != [tool_scope(f"merchant-cases.create_{body.kind}_case")]:
        raise PlatformError("FORBIDDEN", "this token does not cover this kind of case")
    async with db.tx(claims.org_id) as conn:
        if body.kind == "risk":
            subject = await conn.fetchval(
                "SELECT business_date::text FROM mock_deposits WHERE subtenant_id=$1 AND status='HELD'"
                " ORDER BY business_date DESC LIMIT 1",
                claims.subtenant_id,
            )
        else:  # a support case about another case, such as an overdue review
            about = re.search(r"\bCASE-[0-9A-Z]{8}\b", body.summary)
            subject = about[0] if about else None
        # Asking again about the same thing returns the case that is already open. No subject means always a new one.
        case_id = await conn.fetchval(
            "INSERT INTO mock_cases AS c (org_id, subtenant_id, case_id, kind, summary, subject) VALUES ($1,$2,$3,$4,$5,$6)"
            " ON CONFLICT (org_id, subtenant_id, kind, subject) WHERE status='open' DO UPDATE SET updated_at=now()"
            " RETURNING c.case_id",
            claims.org_id,
            claims.subtenant_id,
            f"CASE-{str(ULID())[-8:]}",
            body.kind,
            body.summary,
            subject,
        )
    return {"case_id": case_id, "kind": body.kind, "status": "open", "expected_response": "1 business day"}


@app.post("/cases/{case_id}/resolve")
async def resolve_case(case_id: str, claims: Caller) -> dict[str, str]:
    """Plays the risk team: closes the case, sends the held deposit, and announces it (dev only)."""
    if env("FIXTURES", "false") != "true" or "platform_admin" not in claims.roles or claims.actor:
        raise PlatformError("NOT_FOUND", "not found")
    if not await close_case(claims.org_id, case_id, release=True):
        raise PlatformError("NOT_FOUND", "no such open risk case")
    return {"case_id": case_id, "status": "resolved"}


async def close_case(org_id: str, case_id: str, *, release: bool) -> bool:
    async with db.tx(org_id) as conn:
        merchant = await conn.fetchval(
            "UPDATE mock_cases SET status='resolved', updated_at=now() WHERE case_id=$1 AND kind='risk' AND status='open'"
            " RETURNING subtenant_id",
            case_id,
        )
        if merchant is None:
            return False
        if release:
            await conn.execute(
                "UPDATE mock_deposits SET status='PAID', hold_reason=NULL, updated_at=now() WHERE subtenant_id=$1 AND status='HELD'",
                merchant,
            )
        await events.add(conn, "domain.events", {
            "org_id": org_id, "subtenant_id": merchant, "name": "risk_case_resolved", "key": case_id,
            "occurred_at": time.time(), "data": {"case_id": case_id},
        })  # fmt: skip
    events.send_soon()
    return True


async def on_decision(event: dict[str, Any]) -> None:
    """The core system carries out what a reviewer decided. The agent never does."""
    if event["queue"] == "risk-review" and event["action"] == "risk_hold_decision":
        await close_case(event["org_id"], event["key"], release=event["decision"] == "approved")
    if event["action"] == "underwriting_decision":
        async with db.tx(event["org_id"]) as conn:
            row = await conn.fetchrow(
                "UPDATE mock_records SET data = data || jsonb_build_object('status', $2::text), updated_at=now()"
                " WHERE kind='application' AND record_id=$1 RETURNING subtenant_id",
                event["key"],
                event["decision"],
            )
            if row:
                await events.add(conn, "domain.events", {
                    "org_id": event["org_id"], "name": "underwriting_decided", "key": event["key"],
                    "occurred_at": time.time(), "data": {"decision": event["decision"]},
                })  # fmt: skip
        events.send_soon()


class ShopState(BaseModel):
    """What a case may change. Names match fixtures.overrides in the datasets."""

    model_config = ConfigDict(extra="forbid")
    firmware: str = Field("4.3", alias="device.firmware")
    drops: int = Field(0, alias="device.drops")
    battery: int = Field(80, alias="device.battery")
    update_fails: bool = Field(False, alias="device.update_fails")
    location: str = Field("loc_main", alias="device.location")
    deposit: Literal["PAID", "PENDING", "HELD"] = Field("PAID", alias="deposit.status")


class Fixture(BaseModel):
    subtenant_id: str = Field(pattern=r"^mer_ev_[a-z0-9_]+$")  # can never touch a demo merchant
    scenario: (
        str  # SCN-SHOP: one reader, dev_reader, and yesterday's deposit. The others are in scenarios.yaml
    )
    overrides: dict[str, Any] = {}

    @model_validator(mode="after")
    def known(self) -> "Fixture":
        if self.scenario == "SCN-SHOP":
            ShopState.model_validate(self.overrides)
        elif self.scenario not in records.scenarios():
            raise ValueError("no such scenario")
        return self


@app.post("/fixtures", status_code=201)
async def fixture(f: Fixture, claims: Caller) -> dict[str, str]:
    """The state one eval case starts from. Exists only in the sandbox."""
    if not SANDBOX or "platform_admin" not in claims.roles:
        raise PlatformError("NOT_FOUND", "not found")
    if f.scenario != "SCN-SHOP":
        async with db.tx(claims.org_id) as conn:
            for r in records.records_of(f.scenario, f.overrides):
                await records.put(conn, claims.org_id, f.subtenant_id, r["kind"], r["id"], r["data"])
        return {"subtenant_id": f.subtenant_id}
    shop = ShopState.model_validate(f.overrides)
    async with db.tx(claims.org_id) as conn:
        org, held = claims.org_id, shop.deposit == "HELD"
        await conn.execute(
            "INSERT INTO mock_devices (org_id, subtenant_id, device_id, location, firmware, bluetooth_drops_today, battery_pct, update_fails)"
            " VALUES ($1,$2,'dev_reader',$3,$4,$5,$6,$7)",
            org,
            f.subtenant_id,
            shop.location,
            shop.firmware,
            shop.drops,
            shop.battery,
            shop.update_fails,
        )
        await conn.execute(
            "INSERT INTO mock_deposits (org_id, subtenant_id, business_date, amount_usd, status, hold_reason, internal_risk_score, bank_token, bank_last4)"
            " VALUES ($1,$2,current_date - 1,912.40,$3,$4,$5,'tok_bank_eval','4321')",
            org,
            f.subtenant_id,
            shop.deposit,
            "RISK_REVIEW" if held else None,
            0.71 if held else 0.05,
        )
    return {"subtenant_id": f.subtenant_id}
