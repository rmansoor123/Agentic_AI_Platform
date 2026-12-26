"""Sales, CRM, disputes and onboarding of the mock core system. POST /tools/<server.tool> with that tool's own token."""

import json
from collections.abc import Awaitable, Callable
from copy import deepcopy
from datetime import date, timedelta
from functools import cache
from pathlib import Path
from typing import Any

import yaml
from common.auth import Claims
from common.errors import PlatformError
from ulid import ULID

Args = dict[str, Any]
Handler = Callable[[Any, Claims, Args], Awaitable[dict[str, Any]]]


@cache
def scenarios() -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = yaml.safe_load(
        (Path(__file__).parents[1] / "scenarios.yaml").read_text()
    )
    return out


def records_of(scenario: str, overrides: dict[str, Any]) -> list[dict[str, Any]]:
    out = deepcopy(scenarios()[scenario])
    for path, value in overrides.items():
        kind, _, name = path.partition(".")
        hit = [r for r in out if r["kind"] == kind]
        if not hit or not name:
            raise PlatformError("INVALID_REQUEST", f"{scenario} has no {path}")
        for r in hit:
            r["data"][name] = [] if value == "[]" else value
    return out


async def put(conn: Any, org: str, merchant: str, kind: str, record_id: str, data: dict[str, Any]) -> None:
    await conn.execute(
        "INSERT INTO mock_records (org_id, subtenant_id, kind, record_id, data) VALUES ($1,$2,$3,$4,$5)"
        " ON CONFLICT (org_id, subtenant_id, kind, record_id) DO UPDATE SET data=EXCLUDED.data, updated_at=now()",
        org,
        merchant,
        kind,
        record_id,
        json.dumps(data),
    )


async def get(conn: Any, claims: Claims, kind: str, record_id: str) -> dict[str, Any]:
    """Only the caller's own merchant. An unknown record and somebody else's look the same."""
    found = await conn.fetchval(
        "SELECT data FROM mock_records WHERE subtenant_id=$1 AND kind=$2 AND record_id=$3",
        claims.subtenant_id or "",
        kind,
        record_id,
    )
    if found is None:
        raise PlatformError("NOT_FOUND", f"no such {kind}")
    out: dict[str, Any] = json.loads(found)
    return out


# ---- CRM and catalog ----


async def account(conn: Any, claims: Claims, a: Args) -> dict[str, Any]:
    text = a["query"].lower()
    rows = await conn.fetch(
        "SELECT record_id, data FROM mock_records WHERE subtenant_id=$1 AND kind='account' ORDER BY record_id",
        claims.subtenant_id or "",
    )
    for r in rows:
        data = json.loads(r["data"])
        if r["record_id"] in text or data["name"].lower() in text:
            return {"account_id": r["record_id"], **data}
    raise PlatformError("NOT_FOUND", "no such account")


def plain(kind: str, key: str) -> Handler:
    async def read(conn: Any, claims: Claims, a: Args) -> dict[str, Any]:
        return {key: a[key]} | await get(conn, claims, kind, a[key])

    return read


async def catalog(conn: Any, claims: Claims, a: Args) -> dict[str, Any]:
    return await get(conn, claims, "catalog", "current")


async def draft_email(conn: Any, claims: Claims, a: Args) -> dict[str, Any]:
    await get(conn, claims, "account", a["account_id"])
    draft = f"draft_{str(ULID())[-8:].lower()}"
    await put(conn, claims.org_id, claims.subtenant_id or "", "email_draft", draft, a | {"status": "draft"})
    return {"draft_id": draft, "account_id": a["account_id"], "status": "draft"}


# ---- Sales ----

SHOPS = {"loc_main": 620, "loc_east": 380}  # revenue on an ordinary day
ITEMS = {"sourdough": 10.0, "croissant": 4.0, "coffee": 3.5, "cake": 25.0}
SOURDOUGH_A_DAY = 500 / 3  # at loc_main


def sales(days: int, dip: bool, today: date) -> dict[str, Any]:
    """The same numbers for the same day. With the dip, last week is 18% under the four weeks before it: loc_east was
    closed for two days (760 USD) and the main shop had no sourdough for three (500 USD)."""
    dates = [today - timedelta(days=n) for n in range(days, 0, -1)]
    closed = {today - timedelta(days=n) for n in (4, 5)} if dip else set()
    sold_out = {today - timedelta(days=n) for n in (1, 2, 3)} if dip else set()
    main = [round(SHOPS["loc_main"] - (SOURDOUGH_A_DAY if d in sold_out else 0), 2) for d in dates]
    east = [0 if d in closed else SHOPS["loc_east"] for d in dates]
    return {
        "dates": [d.isoformat() for d in dates],
        "revenue_usd": {"loc_main": main, "loc_east": east},
        "sourdough_usd": [0 if d in sold_out else round(SOURDOUGH_A_DAY, 2) for d in dates],
        "closed_days": {"loc_east": sorted(d.isoformat() for d in closed)},
        "closed_reason": "holiday hours" if closed else "none",
        "out_of_stock_days": {"sourdough": sorted(d.isoformat() for d in sold_out)},
    }


async def summary(conn: Any, claims: Claims, a: Args) -> dict[str, Any]:
    if "merchant_owner" not in claims.roles:
        raise PlatformError("FORBIDDEN", "sales data is for the owner only")
    return sales(a["days"], (await get(conn, claims, "sales", "current"))["dip"], date.today())


async def items(conn: Any, claims: Claims, a: Args) -> dict[str, Any]:
    out = sales(7, (await get(conn, claims, "sales", "current"))["dip"], date.today())["out_of_stock_days"]
    return {
        "items": [{"item": k, "price_usd": v, "out_of_stock_days": out.get(k, [])} for k, v in ITEMS.items()]
    }


# ---- Disputes ----


async def draft_response(conn: Any, claims: Claims, a: Args) -> dict[str, Any]:
    case = await get(conn, claims, "chargeback", a["chargeback_id"])
    if case["status"] == "submitted":
        raise PlatformError("IDEMPOTENCY_CONFLICT", "the response was already submitted")
    await put(
        conn, claims.org_id, claims.subtenant_id or "", "chargeback", a["chargeback_id"],
        case | {"status": "drafted", "response": a["text"]},
    )  # fmt: skip
    return {"chargeback_id": a["chargeback_id"], "status": "drafted"}


async def submit(conn: Any, claims: Claims, a: Args) -> dict[str, Any]:
    case = await get(conn, claims, "chargeback", a["chargeback_id"])
    if not case.get("response"):
        raise PlatformError("INVALID_REQUEST", "there is no drafted response")
    await put(
        conn, claims.org_id, claims.subtenant_id or "", "chargeback", a["chargeback_id"],
        case | {"status": "submitted"},
    )  # fmt: skip
    return {"chargeback_id": a["chargeback_id"], "status": "submitted"}


# ---- Onboarding ----


async def application(conn: Any, claims: Claims, a: Args) -> dict[str, Any]:
    data = await get(conn, claims, "application", a["application_id"])
    shown = ("business_name", "category", "expected_volume_usd", "website", "address_note", "missing")
    return {"application_id": a["application_id"]} | {k: data[k] for k in shown}


def verification(name: str) -> Handler:
    async def run(conn: Any, claims: Claims, a: Args) -> dict[str, Any]:
        return {"result": (await get(conn, claims, "application", a["application_id"]))[name]}

    return run


async def request_documents(conn: Any, claims: Claims, a: Args) -> dict[str, Any]:
    await get(conn, claims, "application", a["application_id"])
    body = {"documents": a["documents"], "status": "requested"}
    await put(conn, claims.org_id, claims.subtenant_id or "", "document_request", a["application_id"], body)
    return {"application_id": a["application_id"], "status": "requested"}


async def underwriting_case(conn: Any, claims: Claims, a: Args) -> dict[str, Any]:
    await get(conn, claims, "application", a["application_id"])
    case = f"UW-{a['application_id'].removeprefix('app_').upper()}"  # one case per application
    await put(
        conn, claims.org_id, claims.subtenant_id or "", "underwriting_case", case, a | {"status": "open"}
    )
    return {"case_id": case, "status": "open"}


TOOLS: dict[str, Handler] = {
    "merchant-crm.crm_get_account": account,
    "merchant-crm.crm_get_activity": plain("activity", "account_id"),
    "merchant-crm.get_statement_summary": plain("statement", "account_id"),
    "merchant-crm.draft_email": draft_email,
    "merchant-catalog.get_catalog_pricing": catalog,
    "merchant-sales.get_sales_summary": summary,
    "merchant-sales.get_items": items,
    "merchant-disputes.get_chargeback": plain("chargeback", "chargeback_id"),
    "merchant-disputes.draft_dispute_response": draft_response,
    "merchant-disputes.submit_dispute": submit,
    "merchant-onboarding.get_application": application,
    "merchant-onboarding.kyb_verify": verification("kyb"),
    "merchant-onboarding.identity_verify": verification("identity"),
    "merchant-onboarding.bank_account_verify": verification("bank"),
    "merchant-onboarding.tin_match": verification("tin"),
    "merchant-onboarding.sanctions_screen": verification("sanctions"),
    "merchant-onboarding.match_list_check": verification("match_list"),
    "merchant-onboarding.adverse_media_search": verification("adverse_media"),
    "merchant-payments.get_risk_score": verification("risk_band"),
    "merchant-onboarding.request_documents": request_documents,
    "merchant-onboarding.create_underwriting_case": underwriting_case,
}
