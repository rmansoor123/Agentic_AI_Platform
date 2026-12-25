"""Simulated merchant systems. Every query is scoped to the merchant named in the token."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal

from common.auth import Claims, require_claims
from common.config import env
from common.errors import PlatformError
from common.service import create_app
from common.tenancy import TenantDB
from fastapi import Depends, FastAPI
from pydantic import BaseModel
from ulid import ULID

db: TenantDB
CURRENT_FIRMWARE = "4.3"


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    global db
    db = await TenantDB.connect(env("DATABASE_URL"))
    yield
    await db.close()


async def ready() -> None:
    await db.ping()


app = create_app("mock-domain-apis", ready=ready, lifespan=lifespan)
Caller = Annotated[Claims, Depends(require_claims)]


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
async def devices(claims: Caller) -> dict[str, Any]:
    async with db.tx(claims.org_id) as conn:
        rows = await conn.fetch(
            "SELECT * FROM mock_devices WHERE subtenant_id=$1 ORDER BY device_id", claims.subtenant_id
        )
    return {"devices": [health(dict(r)) for r in rows]}


@app.post("/devices/{device_id}/restart")
async def restart(device_id: str, claims: Caller) -> dict[str, Any]:
    d = await one(
        claims, "SELECT device_id FROM mock_devices WHERE subtenant_id=$1 AND device_id=$2", device_id
    )
    return d | {"status": "restarted"}


@app.post("/devices/{device_id}/firmware")
async def firmware(device_id: str, claims: Caller) -> dict[str, Any]:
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
async def deposit(claims: Caller) -> dict[str, Any]:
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
        "internal_risk_score": float(d["internal_risk_score"] or 0),
    }


class CaseIn(BaseModel):
    kind: Literal["support", "risk"]
    summary: str


@app.post("/cases")
async def create_case(body: CaseIn, claims: Caller) -> dict[str, Any]:
    async with db.tx(claims.org_id) as conn:
        case_id = f"CASE-{str(ULID())[-8:]}"
        await conn.execute(
            "INSERT INTO mock_cases (org_id, subtenant_id, case_id, kind, summary) VALUES ($1,$2,$3,$4,$5)",
            claims.org_id,
            claims.subtenant_id,
            case_id,
            body.kind,
            body.summary,
        )
    return {"case_id": case_id, "kind": body.kind, "status": "open", "expected_response": "1 business day"}
