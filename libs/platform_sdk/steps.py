"""Runs an agent that has no code of its own: the steps in its definition, one after another (DEV-F07, ADR-0032).

agentic         the model works with the step's tools until it has an answer
tool            one tool call with fixed arguments
parallel_tools  several at the same time
policy          a rule set decides; the model cannot change the result
approval        a reviewer decides from a queue; the run waits for as long as that takes
wait            a business event or the deadline, whichever comes first
notify          a message to the user on another channel
delegate        a task for another agent, which gets no more rights than this one has
answer          the final text, written by the definition

Arguments and texts may contain {step.field}, {event.field} and {text}. One placeholder alone keeps its type.
"""

import asyncio
import json
import re
from typing import Any, TypedDict

from langgraph.graph import END, START
from langgraph.types import interrupt
from schemas.definition import steps_of

from platform_sdk.agent import AgentContext, AgentGraph, StopRun
from platform_sdk.patterns import instruction

PLACE = re.compile(r"\{([a-z_][a-z0-9_]*(?:\.[a-z0-9_]+)*)\}")
WAITING = "Thank you. This needs a check first, and we will let you know as soon as it is done."


class State(TypedDict, total=False):
    at: int
    loop: list[dict[str, Any]]  # the current step's model and tool messages
    call: dict[str, Any] | None  # a tool call that is about to run or waits for a confirmation
    told: bool  # the reviewer or the user was already asked in this step
    results: dict[str, Any]
    seen: list[str]  # every tool result, for the check that the answer is supported
    citations: list[dict[str, Any]]
    answer: str
    escalated: bool
    outcome: str


def lookup(path: str, facts: dict[str, Any]) -> Any:
    """None when it is not there: a missing fact must not become a made-up one."""
    value: Any = facts
    for key in path.split("."):
        value = value.get(key) if isinstance(value, dict) else None
    return value


def fill(value: Any, facts: dict[str, Any]) -> Any:
    if isinstance(value, dict):
        return {k: fill(v, facts) for k, v in value.items()}
    if isinstance(value, list):
        return [fill(v, facts) for v in value]
    if not isinstance(value, str):
        return value
    if whole := PLACE.fullmatch(value):
        return lookup(whole[1], facts)

    def text(m: re.Match[str]) -> str:
        found = lookup(m[1], facts)
        if isinstance(found, list) and all(isinstance(x, str) for x in found):
            return ", ".join(found)
        return "" if found is None else found if isinstance(found, str) else json.dumps(found)

    return PLACE.sub(text, value)


def holds(rule: dict[str, Any] | None, facts: dict[str, Any]) -> bool:
    """when: {value: "{docs.missing}", is: true}. Without "is", any non-empty value counts."""
    if rule is None:
        return True
    value = fill(rule["value"], facts)
    met = value == rule["is"] if "is" in rule else bool(value)
    return not met if rule.get("negate") else met


def build(definition: dict[str, Any]) -> AgentGraph:
    steps = steps_of(definition)
    escalates = set(definition["pattern"].get("escalates_with", []))

    def facts(state: State, ctx: AgentContext) -> dict[str, Any]:
        e = ctx.envelope
        return {**state.get("results", {}), "event": e.trigger.data, "text": e.content.text}

    def after(state: State, result: Any, step: dict[str, Any]) -> dict[str, Any]:
        """Store a step's result and go on to the next one."""
        out: dict[str, Any] = {
            "results": {**state.get("results", {}), step["id"]: result}, "at": state["at"] + 1, "loop": [], "call": None, "told": False,
        }  # fmt: skip
        if step.get("escalates"):
            out["escalated"] = True
        return out

    async def think(state: State, ctx: AgentContext, step: dict[str, Any]) -> dict[str, Any]:
        loop, as_json = state.get("loop", []), bool(step.get("json"))
        turn = sum(m["role"] == "assistant" for m in loop) + 1
        if turn > step.get("max_steps", 6):
            raise StopRun("max_steps")
        wanted = step.get("show")
        known = {k: v for k, v in state.get("results", {}).items() if wanted is None or k in wanted}
        if ctx.envelope.trigger.data:
            known["event"] = ctx.envelope.trigger.data
        ask: dict[str, Any] = {
            "branch": step["id"], "prompt": step.get("prompt", "system"), "use": step.get("model", "default"),
            "results": known, "as_json": as_json,
        }  # fmt: skip
        m = await ctx.model(f"{step['id']}.{turn}", steps=loop, **ask)
        wrong = problem(m, as_json)
        if wrong:  # small models do this now and then; ask once more
            m = await ctx.model(f"{step['id']}.{turn}.again", steps=[*loop, instruction(wrong)], **ask)
            if problem(m, as_json):
                if step.get("optional"):
                    return after(state, None, step)
                raise StopRun("unusable_answer")
        if calls := m.get("tool_calls"):
            call = calls[0]  # one at a time, so each is confirmed and recorded on its own
            said = {"role": "assistant", "content": m.get("content"), "tool_calls": [call]}
            return {
                "loop": [*loop, said],
                "call": {
                    "id": call["id"], "tool": call["function"]["name"].replace("__", "."),
                    "arguments": call["function"]["arguments"], "key": f"{step['id']}.{turn}",
                },
            }  # fmt: skip
        content = m["content"].strip()
        return after(state, json.loads(content) if as_json else content, step)

    async def use(state: State, ctx: AgentContext, step: dict[str, Any]) -> dict[str, Any]:
        """Runs state["call"]. A call the user must confirm comes back here with the confirmation."""
        call = state["call"] or {}
        try:
            args = (
                json.loads(call["arguments"] or "{}")
                if isinstance(call["arguments"], str)
                else call["arguments"]
            )
        except ValueError:
            return answered(
                state, step, {"outcome": "invalid_arguments", "errors": ["arguments are not valid JSON"]}
            )
        if message := step.get("progress"):
            await ctx.progress(message)
        out = await ctx.tool(
            call["tool"], args, call_key=call["key"], confirmation_id=call.get("confirmation_id")
        )
        if out["outcome"] == "confirmation_required" and not call.get("confirmation_id"):
            body = str(fill(step.get("confirm", "Go ahead?"), facts(state, ctx)))
            request = {
                "request_id": out["request_id"], "expires_at": out["expires_at"], "title": out["summary"],
                "body": await ctx.guard_output(body),
            }  # fmt: skip
            return {"call": call | {"request": request}}
        return answered(state, step, out)

    def answered(state: State, step: dict[str, Any], out: dict[str, Any]) -> dict[str, Any]:
        call = state["call"] or {}
        done = {
            "seen": [*state.get("seen", []), json.dumps(out)],
            "citations": [*state.get("citations", []), *cited(out)],
        }
        if out["outcome"] == "success" and call["tool"] in escalates:
            done["escalated"] = True
        if step["type"] == "tool":
            if out["outcome"] != "success" and not step.get("optional"):
                if out["outcome"] in ("declined_by_user", "denied") and step.get("otherwise"):
                    return done | after(state, {"outcome": out["outcome"]}, step)
                raise StopRun(f"tool_{out['outcome']}")
            return done | after(state, (out.get("result") or {}) | {"outcome": out["outcome"]}, step)
        reply = {"role": "tool", "tool_call_id": call["id"], "content": json.dumps(out)}
        return done | {"loop": [*state["loop"], reply], "call": None}

    async def one_step(state: State, ctx: AgentContext) -> dict[str, Any]:
        at = state.get("at", 0)
        state = {**state, "at": at}
        if at == 0 and "results" not in state:
            state["results"] = {}
        step, known = steps[at], facts(state, ctx)
        if state.get("call"):
            return await use(state, ctx, step)
        if not state.get("loop") and not state.get("told") and not holds(step.get("when"), known):
            return {"at": at + 1}
        kind = step["type"]
        if kind == "agentic":
            if (message := step.get("progress")) and not state.get("loop"):
                await ctx.progress(message)
            return await think(state, ctx, step)
        if kind == "tool":
            call = {
                "id": step["id"],
                "tool": step["tool"],
                "arguments": fill(step.get("args", {}), known),
                "key": step["id"],
            }
            return await use({**state, "call": call}, ctx, step)
        if kind == "parallel_tools":
            if message := step.get("progress"):
                await ctx.progress(message)
            outs = await asyncio.gather(
                *(
                    ctx.tool(t, fill(step.get("args", {}), known), call_key=f"{step['id']}.{t}")
                    for t in step["tools"]
                )
            )
            # A check that could not run is reported as exactly that, never as passed.
            result = {
                t.split(".")[1]: (o.get("result") or {}) | {"outcome": o["outcome"]}
                for t, o in zip(step["tools"], outs, strict=True)
            }
            return after(state, result, step) | {"seen": [*state.get("seen", []), *map(json.dumps, outs)]}
        if kind == "policy":
            return after(state, await ctx.policy(step["package"], fill(step["input"], known)), step)
        if kind == "delegate":
            return after(state, await ctx.delegate(step["agent"], str(fill(step["text"], known))), step)
        if kind == "notify":
            text = str(fill(step["text"], known))
            sent = await ctx.notify(
                step["channel"], text, key=step["id"], subject=fill(step.get("subject"), known)
            )
            return after(state, {"text": sent}, step)
        if kind == "answer":
            image = fill(step.get("image"), known)
            if isinstance(image, str) and image.startswith(
                "<svg"
            ):  # pages show it as a picture, so it cannot run anything
                card = {
                    "card_type": "image",
                    "title": step.get("title", ""),
                    "body": "",
                    "image": image,
                    "citations": [],
                }
                await ctx.emit("card", card)
            return after(state, "", step) | {"answer": str(fill(step["text"], known))}
        return await pause(state, ctx, step, known)

    async def pause(
        state: State, ctx: AgentContext, step: dict[str, Any], known: dict[str, Any]
    ) -> dict[str, Any]:
        """approval and wait. Asking happens in a step of its own, so waking up never asks again."""
        key = str(fill(step.get("key", ctx.run_id), known))
        event = step.get("event", "approval_decided")
        if not state.get("told"):
            if step["type"] == "approval":
                evidence = fill(step.get("evidence", {}), known)
                await ctx.request_approval(
                    step["action"],
                    key=key,
                    summary=str(fill(step["summary"], known))[:2000],
                    evidence=evidence,
                    levels=2 if fill(step.get("second_level"), known) is True else 1,
                )
            text = str(fill(step.get("say", WAITING), known))
            return {"told": True, "answer": await ctx.guard_output(text, sources(state, ctx))}
        ended = interrupt(
            {"kind": "event", "event": event, "key": key, "deadline_hours": step["deadline_hours"]}
        )
        if ended["outcome"] == "timed_out" and not step.get("optional"):
            raise StopRun(
                "deadline_passed",
                "This is taking longer than usual, so a person on our team is looking into it.",
            )
        return after(state, ended.get("data", {}) | {"outcome": ended["outcome"]}, step)

    async def confirm(state: State, ctx: AgentContext) -> dict[str, Any]:
        state = {**state, "at": state.get("at", 0)}
        call, step = state["call"] or {}, steps[state["at"]]
        if interrupt(call["request"]) == "approved":
            kept = {k: v for k, v in call.items() if k != "request"}
            return {"call": kept | {"confirmation_id": call["request"]["request_id"]}}
        return answered(state, step, {"outcome": "declined_by_user"})

    def sources(state: State, ctx: AgentContext) -> list[Any]:
        """What an answer may take facts from. Text the model wrote is not a source, or it would confirm itself."""
        kinds = {s["id"]: s["type"] for s in steps}
        ruled = [
            {k: v for k, v in r.items() if k != "text"}
            for name, r in state.get("results", {}).items()
            if kinds[name] in ("policy", "approval", "wait") and isinstance(r, dict)
        ]
        return [*state.get("seen", []), *ruled, ctx.envelope.trigger.data, ctx.history]

    async def finish(state: State, ctx: AgentContext) -> dict[str, Any]:
        results = state.get("results", {})
        last = next((r for r in reversed(list(results.values())) if isinstance(r, str) and r), "")
        text = last if steps[-1]["type"] != "answer" else state["answer"]
        unique = list({c["uri"]: c for c in state.get("citations", [])}.values())[:3]
        if unique:
            await ctx.emit("card", {"card_type": "info", "title": "Sources", "body": "", "citations": unique})
        return {"answer": await ctx.guard_output(text, sources(state, ctx))}

    def route(state: State) -> str:
        if (state.get("call") or {}).get("request"):
            return "confirm"
        return "step" if state.get("at", 0) < len(steps) else "finish"

    g = AgentGraph(State)
    g.node("step", one_step)
    g.node("confirm", confirm)
    g.node("finish", finish)
    g.edge(START, "step")
    g.branch("step", route, ["step", "confirm", "finish"])
    g.branch("confirm", route, ["step", "confirm", "finish"])
    g.edge("finish", END)
    return g


def problem(m: dict[str, Any], as_json: bool) -> str | None:
    if m.get("tool_calls"):
        return None
    text = (m.get("content") or "").strip()
    if not text:
        return "Your last reply was empty. Call a tool, or write the answer."
    if as_json:
        try:
            ok = isinstance(json.loads(text), dict)
        except ValueError:
            ok = False
        if not ok:
            return "Answer with one JSON object and nothing else."
    return None


def cited(out: dict[str, Any]) -> list[dict[str, Any]]:
    found = (out.get("result") or {}).get("results")
    return (
        [r["citation"] for r in found if isinstance(r, dict) and "citation" in r]
        if isinstance(found, list)
        else []
    )
