"""Merchant Support: router, device ReAct loop, deposit workflow, merge. The two branches run at the same time."""

import json
import operator
import re
from datetime import UTC, date, datetime
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START
from langgraph.types import interrupt
from platform_sdk.agent import AgentContext, AgentGraph, StopRun

HEALTH, PUSH, RESTART = (
    f"merchant-devices.{n}" for n in ("get_device_health", "push_firmware_update", "restart_device")
)
PROGRESS = {
    HEALTH: "Checking your card readers…",
    PUSH: "Updating the firmware…",
    RESTART: "Restarting the reader…",
    "knowledge.search_knowledge": "Looking that up…",
}
SEARCH = "knowledge.search_knowledge"
ROUTER_THRESHOLD, MAX_DEVICE_STEPS = 0.7, 6


class State(TypedDict, total=False):
    device: bool
    deposit: bool
    loop: list[dict[str, Any]]  # the device branch's own model and tool messages
    pending: dict[str, Any] | None
    device_text: str
    citations: list[dict[str, Any]]
    deposit_info: dict[str, Any]
    deposit_text: str
    escalated: Annotated[bool, operator.or_]  # either branch may set it
    answer: str


async def route(state: State, ctx: AgentContext) -> dict[str, Any]:
    message = await ctx.model("router", branch="router", prompt="router", use="router", as_json=True)
    try:
        r = json.loads(message["content"])
        confident = float(r["confidence"]) >= ROUTER_THRESHOLD
        device, deposit = r["device"] is True and confident, r["deposit"] is True and confident
    except (ValueError, KeyError, TypeError):
        device = deposit = False  # unusable output means unsure
    return {
        "device": device,
        "deposit": deposit,
        "loop": [],
        "pending": None,
        "escalated": False,
        "citations": [],
    }


async def clarify(state: State, ctx: AgentContext) -> dict[str, Any]:
    return {
        "answer": "I want to be sure I help with the right thing. Is this about a card reader, or about a deposit?"
    }


def earlier_visit(loop: list[dict[str, Any]], notes: list[str], today: date) -> str:
    """One sentence if a past visit already dealt with the reader fixed now. In code, because models leave it out."""
    fixed = {
        json.loads(c["function"]["arguments"] or "{}").get("device_id")
        for m in loop
        for c in m.get("tool_calls") or []
        if c["function"]["name"].replace("__", ".") in (PUSH, RESTART)
    }
    for note in notes:
        if (day := re.match(r"On (\d{4}-\d\d-\d\d) support replied:", note)) and any(
            d and d in note for d in fixed
        ):
            when = date.fromisoformat(day[1])
            said = "earlier today" if when == today else f"on {when.day} {when:%B}"
            return f"We also worked on this reader {said}, so please tell us if it happens again."
    return ""


async def device_think(state: State, ctx: AgentContext) -> dict[str, Any]:
    loop = state["loop"]
    turn = sum(m["role"] == "assistant" for m in loop) + 1
    if turn > MAX_DEVICE_STEPS:
        raise StopRun("max_steps")
    m = await ctx.model(f"device.{turn}", branch="device", prompt="system", steps=loop)
    calls = m.get("tool_calls") or []
    if not calls:
        text, before = m.get("content") or "", earlier_visit(loop, ctx.recalled, datetime.now(UTC).date())
        return {"device_text": f"{text.rstrip()} {before}".strip(), "pending": None}
    call = calls[0]  # one action at a time, so each is confirmed and recorded on its own
    said = {"role": "assistant", "content": m.get("content"), "tool_calls": [call]}
    return {
        "loop": [*loop, said],
        "pending": {
            "id": call["id"],
            "name": call["function"]["name"].replace("__", "."),
            "arguments": call["function"]["arguments"],
            "turn": turn,
        },
    }


def observe(state: State, out: dict[str, Any]) -> dict[str, Any]:
    pending = state["pending"] or {}
    reply = {"role": "tool", "tool_call_id": pending["id"], "content": json.dumps(out)}
    return {"loop": [*state["loop"], reply], "pending": None}


def already_current(loop: list[dict[str, Any]], device_id: Any) -> bool:
    """True if the newest health check in this run shows the reader on the latest firmware."""
    for m in reversed(loop):
        if m["role"] != "tool":
            continue
        result = json.loads(m["content"]).get("result") or {}
        for d in result.get("devices", []):
            if d["device_id"] == device_id:
                return bool(d["firmware"] == d["latest_firmware"])
    return False


async def device_act(state: State, ctx: AgentContext) -> dict[str, Any]:
    p = state["pending"] or {}
    try:
        args = json.loads(p["arguments"] or "{}")
    except ValueError:
        return observe(state, {"outcome": "invalid_arguments", "errors": ["arguments are not valid JSON"]})
    if p["name"] == PUSH and already_current(state["loop"], args.get("device_id")):
        return observe(state, {"outcome": "not_needed", "reason": "the firmware is already current"})
    if p["name"] in PROGRESS:
        await ctx.progress(PROGRESS[p["name"]])
    out = await ctx.tool(
        p["name"], args, call_key=f"device.{p['turn']}", confirmation_id=p.get("confirmation_id")
    )
    if out["outcome"] == "unavailable":
        raise StopRun(
            "tool_unavailable",
            "I can't reach our device systems right now, so I'm passing this to our support team.",
        )
    if out["outcome"] == "confirmation_required":
        if p.get("confirmation_id"):  # answered, but expired before use
            return observe(state, {"outcome": "confirmation_expired"})
        return {
            "pending": p
            | {
                "request": {
                    "request_id": out["request_id"],
                    "expires_at": out["expires_at"],
                    "title": out["summary"],
                    "body": f"Go ahead on {args.get('device_id', 'this device')}? The reader will be offline for a minute or two.",
                }
            }
        }
    if p["name"] == SEARCH and out["outcome"] == "success":
        found = [r["citation"] for r in out["result"]["results"]]
        return observe(state, out) | {"citations": [*state["citations"], *found]}
    created = p["name"] == "merchant-cases.create_support_case" and out["outcome"] == "success"
    return observe(state, out) | ({"escalated": True} if created else {})


async def confirm(state: State, ctx: AgentContext) -> dict[str, Any]:
    p = state["pending"] or {}
    if interrupt(p["request"]) != "approved":
        return observe(state, {"outcome": "declined_by_merchant"})
    return {
        "pending": {k: v for k, v in p.items() if k != "request"}
        | {"confirmation_id": p["request"]["request_id"]}
    }


async def deposit_check(state: State, ctx: AgentContext) -> dict[str, Any]:
    if "merchant_owner" not in ctx.claims.roles:
        return {
            "deposit_text": "Deposit details are only available to the account owner. Please ask them to check or contact us."
        }
    await ctx.progress("Checking your deposit…")
    out = await ctx.tool("merchant-payments.get_deposit_status", {}, call_key="deposit.status")
    if out["outcome"] != "success":
        return {
            "escalated": True,
            "deposit_text": "I couldn't check your deposit just now, so I'm passing this to our support team.",
        }
    info = out["result"]
    info.pop("hold_reason", None)  # the reason goes to the risk team, never into a merchant-facing prompt
    return {"deposit_info": info}


async def deposit_case(state: State, ctx: AgentContext) -> dict[str, Any]:
    info = state["deposit_info"]
    summary = f"Merchant asked about the held deposit of {info['business_date']} (${info['amount_usd']:.2f})."
    out = await ctx.tool("merchant-cases.create_risk_case", {"summary": summary}, call_key="deposit.case")
    if out["outcome"] != "success":
        return {
            "escalated": True,
            "deposit_text": "Your deposit is under routine review. I'm passing this to our support team.",
        }
    return {"escalated": True, "deposit_info": info | {"case_id": out["result"]["case_id"]}}


async def deposit_explain(state: State, ctx: AgentContext) -> dict[str, Any]:
    m = await ctx.model(
        "deposit.explain",
        branch="deposit",
        prompt="deposit_explainer",
        results={"deposit": state["deposit_info"]},
    )
    text, case = (
        m.get("content") or "Your deposit is under routine review.",
        state["deposit_info"].get("case_id"),
    )
    # The model or a guardrail rewrite can drop the case number; the merchant always gets it.
    return {"deposit_text": text if not case or case in text else f"{text} Your case number is {case}."}


async def merge(state: State, ctx: AgentContext) -> dict[str, Any]:
    # Joined, not rewritten by a model, so approved deposit wording cannot change.
    unique = list({c["uri"]: c for c in state["citations"]}.values())[:3]
    if unique:
        await ctx.emit("card", {"card_type": "info", "title": "Sources", "body": "", "citations": unique})
    text = "\n\n".join(t for t in (state.get("device_text"), state.get("deposit_text")) if t)
    return {"answer": await ctx.guard_output(text)}


def branches(s: State) -> list[str]:
    chosen = ["device_think"] * s["device"] + ["deposit_check"] * s["deposit"]
    return chosen or ["clarify"]


def build() -> AgentGraph:
    g = AgentGraph(State)
    for name, fn in (
        ("route", route),
        ("clarify", clarify),
        ("device_think", device_think),
        ("device_act", device_act),
        ("confirm", confirm),
        ("deposit_check", deposit_check),
        ("deposit_case", deposit_case),
        ("deposit_explain", deposit_explain),
    ):
        g.node(name, fn)
    g.node("merge", merge, join=True)
    g.edge(START, "route")
    g.branch("route", branches, ["device_think", "deposit_check", "clarify"])
    g.branch(
        "device_think",
        lambda s: "device_act" if s["pending"] else "merge",
        ["device_act", "merge"],
    )
    g.branch(
        "device_act", lambda s: "confirm" if s["pending"] else "device_think", ["confirm", "device_think"]
    )
    g.branch(
        "confirm", lambda s: "device_act" if s["pending"] else "device_think", ["device_act", "device_think"]
    )
    g.branch(
        "deposit_check",
        lambda s: (
            "merge"
            if "deposit_info" not in s
            else "deposit_case"
            if s["deposit_info"]["status"] == "HELD"
            else "deposit_explain"
        ),
        ["merge", "deposit_case", "deposit_explain"],
    )
    g.branch(
        "deposit_case",
        lambda s: "merge" if s.get("deposit_text") else "deposit_explain",
        ["merge", "deposit_explain"],
    )
    g.edge("deposit_explain", "merge")
    g.edge("merge", END)
    g.edge("clarify", END)
    return g
