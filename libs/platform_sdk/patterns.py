"""One template per agent pattern (ORCH-F02). Each returns an AgentGraph, so hooks and limits always apply.

A step is `async (state, ctx) -> dict`, the same as any SDK node. All templates finish with state["answer"].
"""

import json
import operator
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START
from langgraph.types import interrupt

from platform_sdk.agent import AgentContext, AgentGraph, StopRun

Step = Callable[[Any, AgentContext], Awaitable[dict[str, Any]]]


def instruction(text: str) -> dict[str, Any]:
    """From code, never from a tool. In the user role, because Ollama's template for Qwen moves later system messages to
    the top, where the model overlooks them (ADR-0030)."""
    return {"role": "user", "content": f"[platform] {text}"}


class PatternState(TypedDict, total=False):
    done: Annotated[list[Any], operator.add]  # results so far, in order
    loop: list[dict[str, Any]]
    call: dict[str, Any] | None
    plan: list[str]
    route: str
    answer: str


def workflow(steps: Sequence[tuple[str, Step]]) -> AgentGraph:
    """Fixed steps in a fixed order. Use when the path is known; the model decides nothing about control flow."""
    g = AgentGraph(PatternState)
    names = [name for name, _ in steps]
    for name, step in steps:
        g.node(name, step)
    for a, b in zip([START, *names], [*names, END], strict=True):
        g.edge(a, b)
    return g


def router(classify: Step, routes: Mapping[str, Step], fallback: Step) -> AgentGraph:
    """classify sets state["route"]. An unknown route goes to the fallback, never to a guess."""
    g = AgentGraph(PatternState)
    g.node("classify", classify)
    g.edge(START, "classify")
    for name, step in [*routes.items(), ("fallback", fallback)]:
        g.node(name, step)
        g.edge(name, END)
    g.branch(
        "classify",
        lambda s: s.get("route") if s.get("route") in routes else "fallback",
        [*routes, "fallback"],
    )
    return g


def react(*, branch: str, prompt: str, max_steps: int = 6) -> AgentGraph:
    """Think, act, observe, repeat. One action at a time, so each is confirmed and recorded on its own."""

    async def think(state: Any, ctx: AgentContext) -> dict[str, Any]:
        loop = state.get("loop", [])
        turn = sum(m["role"] == "assistant" for m in loop) + 1
        if turn > max_steps:
            raise StopRun("max_steps")
        m = await ctx.model(f"{branch}.{turn}", branch=branch, prompt=prompt, steps=loop)
        if not m.get("tool_calls"):
            return {"call": None, "answer": await ctx.guard_output(m.get("content") or "")}
        call = m["tool_calls"][0]
        said = {"role": "assistant", "content": m.get("content"), "tool_calls": [call]}
        return {"loop": [*loop, said], "call": {"id": call["id"], "turn": turn, **call["function"]}}

    async def act(state: Any, ctx: AgentContext) -> dict[str, Any]:
        call = state["call"]
        try:
            args = json.loads(call["arguments"] or "{}")
        except ValueError:
            args = None
        if args is None:
            out: dict[str, Any] = {"outcome": "invalid_arguments", "errors": ["arguments are not valid JSON"]}
        else:
            name = call["name"].replace("__", ".")
            out = await ctx.tool(
                name, args, call_key=f"{branch}.{call['turn']}", confirmation_id=call.get("confirmation_id")
            )
            if out["outcome"] == "confirmation_required" and not call.get("confirmation_id"):
                return {"call": call | {"request": {
                    "request_id": out["request_id"], "expires_at": out["expires_at"], "title": out["summary"], "body": "Go ahead?",
                }}}  # fmt: skip
        reply = {"role": "tool", "tool_call_id": call["id"], "content": json.dumps(out)}
        return {"loop": [*state["loop"], reply], "call": None}

    async def confirm(state: Any, ctx: AgentContext) -> dict[str, Any]:
        call = state["call"]
        if interrupt(call["request"]) == "approved":
            return {
                "call": {k: v for k, v in call.items() if k != "request"}
                | {"confirmation_id": call["request"]["request_id"]}
            }
        reply = {"role": "tool", "tool_call_id": call["id"], "content": '{"outcome": "declined_by_user"}'}
        return {"loop": [*state["loop"], reply], "call": None}

    g = AgentGraph(PatternState)
    g.node("think", think)
    g.node("act", act)
    g.node("confirm", confirm)
    g.edge(START, "think")
    g.branch("think", lambda s: "act" if s["call"] else END, ["act", END])
    g.branch("act", lambda s: "confirm" if s["call"] else "think", ["confirm", "think"])
    g.branch("confirm", lambda s: "act" if s["call"] else "think", ["act", "think"])
    return g


def plan_and_execute(plan: Step, execute: Step, finish: Step, *, max_tasks: int = 8) -> AgentGraph:
    """plan sets state["plan"]; execute does state["plan"][0] and returns {"done": [result]}."""

    async def make_plan(state: Any, ctx: AgentContext) -> dict[str, Any]:
        out = await plan(state, ctx)
        if len(out["plan"]) > max_tasks:
            raise StopRun("plan_too_long")
        return out

    async def do_next(state: Any, ctx: AgentContext) -> dict[str, Any]:
        return await execute(state, ctx) | {"plan": state["plan"][1:]}

    g = AgentGraph(PatternState)
    g.node("plan_tasks", make_plan)
    g.node("execute", do_next)
    g.node("finish", finish)
    g.edge(START, "plan_tasks")
    for name in ("plan_tasks", "execute"):
        g.branch(name, lambda s: "execute" if s["plan"] else "finish", ["execute", "finish"])
    g.edge("finish", END)
    return g


def supervisor(choose: Step, workers: Mapping[str, Step], finish: Step, *, max_rounds: int = 8) -> AgentGraph:
    """choose looks at the results so far and sets state["route"] to a worker, or to "finish"."""

    async def decide(state: Any, ctx: AgentContext) -> dict[str, Any]:
        if len(state.get("done", [])) >= max_rounds:
            raise StopRun("max_rounds")
        out = await choose(state, ctx)
        if out["route"] not in workers and out["route"] != "finish":
            raise StopRun("unknown_worker")
        return out

    g = AgentGraph(PatternState)
    g.node("supervisor", decide)
    g.node("finish", finish)
    g.edge(START, "supervisor")
    g.edge("finish", END)
    for name, step in workers.items():
        g.node(name, step)
        g.edge(name, "supervisor")
    g.branch("supervisor", lambda s: s["route"], [*workers, "finish"])
    return g


def event_driven(
    prepare: Step,
    event: str,
    key: Callable[[Any], str],
    on_event: Step,
    on_timeout: Step,
    *,
    deadline_hours: float,
) -> AgentGraph:
    """prepare answers the user; the run then waits in Temporal for the event or the deadline."""

    async def wait(state: Any, ctx: AgentContext) -> dict[str, Any]:
        ended = interrupt(
            {"kind": "event", "event": event, "key": key(state), "deadline_hours": deadline_hours}
        )
        return {"route": ended["outcome"], "done": [ended.get("data", {})]}

    g = AgentGraph(PatternState)
    for name, step in (
        ("prepare", prepare),
        ("wait", wait),
        ("on_event", on_event),
        ("on_timeout", on_timeout),
    ):
        g.node(name, step)
    g.edge(START, "prepare")
    g.edge("prepare", "wait")
    g.branch(
        "wait",
        lambda s: "on_timeout" if s["route"] == "timed_out" else "on_event",
        ["on_event", "on_timeout"],
    )
    g.edge("on_event", END)
    g.edge("on_timeout", END)
    return g
