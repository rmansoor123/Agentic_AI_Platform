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
CASE = "merchant-cases.create_support_case"
ROUTER_THRESHOLD, MAX_DEVICE_STEPS, LOW_BATTERY = 0.7, 6, 20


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
    outcome: str  # set when a long wait ends; otherwise it follows from escalated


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


def readers_fixed(loop: list[dict[str, Any]]) -> set[str]:
    """Readers with a successful update or restart. A declined, refused or malformed call does not count."""
    replies = {m["tool_call_id"]: json.loads(m["content"]) for m in loop if m["role"] == "tool"}
    return {
        json.loads(c["function"]["arguments"])["device_id"]
        for m in loop
        for c in m.get("tool_calls") or []
        if c["function"]["name"].replace("__", ".") in (PUSH, RESTART)
        and replies.get(c["id"], {}).get("outcome") == "success"
    }


def closing(text: str, loop: list[dict[str, Any]], notes: list[str], today: date) -> str:
    """Adds what models tend to leave out: which reader it was, and that a past visit already dealt with it.

    The name also has to be there for the next visit's memory note to be matched to the reader.
    """
    fixed = readers_fixed(loop)
    parts = [text.rstrip(), *(f"The reader is {d}." for d in sorted(fixed) if d not in text)]
    for note in notes:
        day = re.match(r"On (\d{4}-\d\d-\d\d) support replied:", note)
        if day and any(d in note for d in fixed):
            when = date.fromisoformat(day[1])
            said = "earlier today" if when == today else f"on {when.day} {when:%B}"
            parts.append(f"We also worked on this reader {said}, so please tell us if it happens again.")
            break
    return " ".join(p for p in parts if p)


async def device_think(state: State, ctx: AgentContext) -> dict[str, Any]:
    loop = state["loop"]
    turn = sum(m["role"] == "assistant" for m in loop) + 1
    if turn > MAX_DEVICE_STEPS:
        raise StopRun("max_steps")
    m = await ctx.model(f"device.{turn}", branch="device", prompt="system", steps=loop)
    if wrong := unusable(m, loop):  # small models do this now and then; ask once more
        m = await ctx.model(
            f"device.{turn}.again", branch="device", prompt="system", steps=[*loop, instruction(wrong)]
        )
    calls = m.get("tool_calls") or []
    if not calls:
        # Never pass on an empty answer or a repair that did not happen. Announcing a check is only unhelpful.
        if unusable(m, loop) not in (None, UNCHECKED):
            text = "I couldn't finish checking your equipment, so I'm passing this to our support team."
            return {"device_text": text, "pending": None, "escalated": True}
        text = closing(m["content"], loop, ctx.recalled, datetime.now(UTC).date())
        return {"device_text": text, "pending": None}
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


UNCHECKED = "You have not looked anything up yet. Call the tool you need now, without announcing it."
UNFINISHED = "Your last reply was empty. Call the next tool, or write the answer for the merchant."
UNTRUE = "You said a reader is being updated or restarted, but no such tool call succeeded. Call the tool now, or say what you really found."
CLAIM = re.compile(
    r"\b(I|we)(['’]ve| have|['’]m| am|['’]re| are|['’]ll| will)?( now| just| already)? (restart|updat)(ed|ing|e)?\b"
    r"|\b(has|have) been (successfully )?(restarted|updated)\b|__(push_firmware_update|restart_device)",
    re.IGNORECASE,
)


def instruction(text: str) -> dict[str, Any]:
    """Written by this code, never by a tool. In the user role, because Ollama's template for Qwen moves later system
    messages to the top, where the model overlooks them: 8 of 16 right calls there, 16 of 16 here (ADR-0030)."""
    return {"role": "user", "content": f"[support system] {text}"}


def unusable(m: dict[str, Any], loop: list[dict[str, Any]]) -> str | None:
    """What to tell the model if its reply cannot be used."""
    text = (m.get("content") or "").strip()
    if m.get("tool_calls"):
        return None
    if text and not any(x["role"] == "tool" for x in loop):
        return UNCHECKED
    if not text:
        return UNFINISHED
    return UNTRUE if CLAIM.search(text) and not readers_fixed(loop) else None


def for_reader(d: dict[str, Any]) -> str:
    """The support procedure for one unstable reader. Code reads the facts; the model only has to act on the answer."""
    if d["battery_pct"] < LOW_BATTERY:
        return f"{d['device_id']} has {d['battery_pct']}% battery: tell the merchant to charge it. Do not restart or update it."
    if d["firmware"] != d["latest_firmware"]:
        return f"{d['device_id']} has old firmware: call push_firmware_update for it now. The system asks the merchant to confirm."
    return f"{d['device_id']} has current firmware: call restart_device for it now."


def next_step(name: str, out: dict[str, Any]) -> str | None:
    """What the procedure says after this result, or None if that is for the model to judge."""
    outcome, result = out.get("outcome"), out.get("result") or {}
    if name == HEALTH and outcome == "success":
        unstable = [for_reader(d) for d in result.get("devices", []) if d.get("connection") == "unstable"]
        if not unstable:
            return None
        return " ".join(
            ["If the merchant only asked about the state, report it. If they have a problem:", *unstable]
        )
    if name in (PUSH, RESTART):
        if outcome == "declined_by_merchant":
            return "The merchant said no. Respect that, do nothing else, and offer to open a support case."
        if outcome == "success" and result.get("status") == "failed":
            return "It did not work. Call create_support_case now with a short summary. Try nothing else."
        if outcome == "success":
            return f"Done. Tell the merchant that {result.get('device_id')} was {result.get('status')}. Call no more tools."
    if name == CASE and outcome == "success":
        return f"Tell the merchant the case number {result.get('case_id')} and that support will take over. Call no more tools."
    return None


def observe(state: State, out: dict[str, Any]) -> dict[str, Any]:
    """The result goes to the model as data. The next step is a message of its own, which no tool or article can write."""
    pending = state["pending"] or {}
    reply = {"role": "tool", "tool_call_id": pending["id"], "content": json.dumps(out)}
    advice = next_step(pending.get("name", ""), out)
    told = [instruction(f"Next step: {advice}")] if advice else []
    return {"loop": [*state["loop"], reply, *told], "pending": None}


def last_seen(loop: list[dict[str, Any]], device_id: Any) -> dict[str, Any]:
    """This reader in the newest health check of this run, or nothing."""
    for m in reversed(loop):
        if m["role"] != "tool":
            continue
        for d in (json.loads(m["content"]).get("result") or {}).get("devices", []):
            if d["device_id"] == device_id:
                return dict(d)
    return {}


async def device_act(state: State, ctx: AgentContext) -> dict[str, Any]:
    p = state["pending"] or {}
    try:
        args = json.loads(p["arguments"] or "{}")
    except ValueError:
        return observe(state, {"outcome": "invalid_arguments", "errors": ["arguments are not valid JSON"]})
    if p["name"] in (PUSH, RESTART) and (d := last_seen(state["loop"], args.get("device_id"))):
        if d.get("battery_pct", 100) < LOW_BATTERY:  # an update that loses power can break the reader
            reason = f"the battery is at {d['battery_pct']}%: the merchant has to charge it first"
            return observe(state, {"outcome": "not_done", "reason": reason})
        if p["name"] == PUSH and d["firmware"] == d["latest_firmware"]:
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
    created = p["name"] == CASE and out["outcome"] == "success"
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
    case = out["result"]["case_id"]
    evidence = {"case": case, "business_date": info["business_date"], "amount_usd": info["amount_usd"]}
    await ctx.request_approval("risk_hold_decision", key=case, summary=summary, evidence=evidence)
    return {"escalated": True, "deposit_info": info | {"case_id": case}}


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
    return {
        "deposit_text": text
        if not case or case.lower() in text.lower()
        else f"{text} Your case number is {case}."
    }


async def merge(state: State, ctx: AgentContext) -> dict[str, Any]:
    # Joined, not rewritten by a model, so approved deposit wording cannot change.
    unique = list({c["uri"]: c for c in state["citations"]}.values())[:3]
    if unique:
        await ctx.emit("card", {"card_type": "info", "title": "Sources", "body": "", "citations": unique})
    text = "\n\n".join(t for t in (state.get("device_text"), state.get("deposit_text")) if t)
    sources = [
        *(m["content"] for m in state["loop"] if m["role"] == "tool"),
        state.get("deposit_info", {}),
        ctx.history,
    ]
    return {"answer": await ctx.guard_output(text, sources)}


async def await_resolution(state: State, ctx: AgentContext) -> dict[str, Any]:
    """The merchant already has an answer. This waits, for hours if needed, for the risk team's decision."""
    case = state["deposit_info"]["case_id"]
    hours = ctx.definition["hitl"]["approve"][0]["deadline_hours"]
    ended = interrupt({"kind": "event", "event": "risk_case_resolved", "key": case, "deadline_hours": hours})
    if ended["outcome"] == "timed_out":
        summary = f"Risk case {case} passed its {hours}-hour deadline without a decision."
        await ctx.tool("merchant-cases.create_support_case", {"summary": summary}, call_key="deposit.overdue")
        text = f"Your deposit review ({case}) is taking longer than usual. A person on our team is now looking into it."
        return {
            "answer": await ctx.notify("sms", text, key="overdue", subject=f"{case}:overdue"),
            "outcome": "escalated",
        }
    # The event says only that something changed. What the merchant is told comes from the live record.
    out = await ctx.tool("merchant-payments.get_deposit_status", {}, call_key="deposit.recheck")
    info = out.get("result") or {}
    if info.get("status") == "PAID":
        text = f"Good news: the review is finished and your deposit of ${info['amount_usd']:,.2f} has been sent to your bank. Case {case} is closed."
        return {
            "answer": await ctx.notify("sms", text, key="released", subject=f"{case}:released"),
            "outcome": "resolved",
        }
    text = (
        f"The review of your deposit ({case}) has an update. A person on our team will contact you about it."
    )
    return {
        "answer": await ctx.notify("sms", text, key="update", subject=f"{case}:update"),
        "outcome": "escalated",
    }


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
    g.node("await_resolution", await_resolution)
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
    g.branch(
        "merge",
        lambda s: "await_resolution" if s.get("deposit_info", {}).get("case_id") else END,
        ["await_resolution", END],
    )
    g.edge("await_resolution", END)
    g.edge("clarify", END)
    return g
