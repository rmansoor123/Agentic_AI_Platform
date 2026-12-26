"""Agents without code: the flow in the definition decides what happens (DEV-F07)."""

import json
from types import SimpleNamespace

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from platform_sdk.agent import StopRun
from platform_sdk.steps import build, fill, holds
from schemas.definition import check, tools_for

pytestmark = pytest.mark.req("DEV-F07")
SHOP, SEND = "shop.look_up", "shop.send_it"


class Ctx:
    """Stands in for AgentContext: canned replies, and a record of what was asked."""

    def __init__(self, models=(), tools=None, event=None):
        self.models, self.tools, self.made, self.asked = list(models), tools or {}, [], []
        self.run_id, self.history = "run_1", []
        self.envelope = SimpleNamespace(
            content=SimpleNamespace(text="help me"), trigger=SimpleNamespace(data=event or {})
        )

    def enter_step(self): ...

    async def progress(self, message): ...

    async def emit(self, *a): ...

    async def model(self, step, **kw):
        self.asked.append((step, kw))
        return self.models.pop(0)

    async def tool(self, name, args, *, call_key, confirmation_id=None):
        self.made.append((name, args, call_key, confirmation_id))
        out = self.tools[name]
        return out(confirmation_id) if callable(out) else out

    async def guard_output(self, text, sources=None):
        return text

    async def request_approval(self, action, **kw):
        self.made.append((action, kw))

    async def policy(self, package, facts):
        return {"outcome": "forced", "reasons": [], "input": facts}


def flow(*steps, **pattern):
    return {"pattern": {"template": "workflow", "flow": list(steps), **pattern}, "tools": [SHOP, SEND]}


async def go(definition, ctx, start=None, graph=None):
    graph = graph or build(definition).graph.compile(checkpointer=InMemorySaver())
    config = {"configurable": {"thread_id": "t", "ctx": ctx}}
    return await graph.ainvoke({} if start is None else start, config), graph


def ok(**result):
    return {"outcome": "success", "result": result}


def call(tool, **args):
    return {
        "tool_calls": [
            {"id": "c", "function": {"name": tool.replace(".", "__"), "arguments": json.dumps(args)}}
        ]
    }


def test_placeholders_keep_types_and_missing_facts_stay_missing():
    facts = {"a": {"n": 3, "names": ["x", "y"]}, "text": "hi"}
    assert fill({"v": ["{a.n}", "n is {a.n}", "{a.names}", "{a.nothing}"]}, facts) == {
        "v": [3, "n is 3", ["x", "y"], None]
    }
    assert fill("{a.names} and {a.nothing}.", facts) == "x, y and ."
    assert holds({"value": "{a.names}"}, facts) and not holds({"value": "{a.nothing}"}, facts)
    assert holds({"value": "{a.n}", "is": 3}, facts) and not holds(
        {"value": "{a.n}", "is": 3, "negate": True}, facts
    )


async def test_the_model_works_with_tools_and_the_last_text_is_the_answer():
    ctx = Ctx([call(SHOP, q="x"), {"content": "All good."}], {SHOP: ok(found=1)})
    out, _ = await go(flow({"id": "help", "type": "agentic"}), ctx)
    assert out["answer"] == "All good." and ctx.made == [(SHOP, {"q": "x"}, "help.1", None)]


async def test_steps_pass_facts_on_and_a_condition_can_skip_one():
    d = flow(
        {"id": "a", "type": "tool", "tool": SHOP, "args": {"q": "{event.key}"}},
        {"id": "b", "type": "tool", "tool": SEND, "args": {}, "when": {"value": "{a.missing}"}},
        {"id": "rule", "type": "policy", "package": "platform.shop.rules", "input": {"n": "{a.n}"}},
        {"id": "end", "type": "answer", "text": "n={a.n} rule={rule.outcome}"},
    )
    ctx = Ctx(tools={SHOP: ok(n=2)}, event={"key": "k1"})
    out, _ = await go(d, ctx)
    assert out["answer"] == "n=2 rule=forced" and [m[0] for m in ctx.made] == [SHOP]
    assert ctx.made[0][1] == {"q": "k1"} and out["results"]["rule"]["input"] == {"n": 2}


async def test_a_confirmed_tool_runs_only_after_a_yes():
    def send(confirmation):
        if confirmation:
            return ok(status="sent")
        return {
            "outcome": "confirmation_required",
            "request_id": "apr_1",
            "expires_at": "x",
            "summary": "Send",
        }

    d = flow(
        {"id": "send", "type": "tool", "tool": SEND, "confirm": "Send it?", "otherwise": True},
        {"id": "end", "type": "answer", "text": "It was {send.outcome}."},
    )
    for answer, says, calls in (
        ("approved", "It was success.", 2),
        ("rejected", "It was declined_by_user.", 1),
    ):
        ctx = Ctx(tools={SEND: send})
        out, graph = await go(d, ctx)
        assert out["__interrupt__"][0].value["body"] == "Send it?"
        out, _ = await go(d, ctx, Command(resume=answer), graph)
        assert out["answer"] == says and len(ctx.made) == calls


async def test_a_reviewer_is_asked_once_and_the_decision_is_a_fact():
    d = flow(
        {"id": "ask", "type": "approval", "action": "decide", "key": "{event.key}", "summary": "s", "deadline_hours": 1, "say": "Wait."},
        {"id": "end", "type": "answer", "text": "Decision: {ask.decision}"},
    )  # fmt: skip
    ctx = Ctx(event={"key": "app_1"})
    out, graph = await go(d, ctx)
    assert out["answer"] == "Wait."
    assert out["__interrupt__"][0].value | {"kind": "event"} == {
        "kind": "event", "event": "approval_decided", "key": "app_1", "deadline_hours": 1,
    }  # fmt: skip
    out, _ = await go(d, ctx, Command(resume={"outcome": "arrived", "data": {"decision": "approved"}}), graph)
    assert out["answer"] == "Decision: approved" and len(ctx.made) == 1


async def test_a_failed_check_is_reported_and_a_failed_tool_stops_the_run():
    both = {"id": "checks", "type": "parallel_tools", "tools": [SHOP, SEND]}
    ctx = Ctx(tools={SHOP: ok(hit=False), SEND: {"outcome": "unavailable"}})
    out, _ = await go(flow(both, {"id": "end", "type": "answer", "text": "{checks.send_it.outcome}"}), ctx)
    assert out["answer"] == "unavailable"
    with pytest.raises(StopRun, match="tool_unavailable"):
        await go(flow({"id": "x", "type": "tool", "tool": SEND}), ctx)


async def test_unusable_model_output_is_asked_for_once_more_then_stops():
    step = {"id": "j", "type": "agentic", "json": True}
    end = {"id": "end", "type": "answer", "text": "{j.a}"}
    out, _ = await go(flow(step, end), Ctx([{"content": "sure!"}, {"content": '{"a": "yes"}'}]))
    assert out["answer"] == "yes"
    with pytest.raises(StopRun, match="unusable_answer"):
        await go(flow(step, end), Ctx([{"content": ""}, {"content": "[1]"}]))


def test_a_step_sees_only_its_tools():
    d = flow(
        {"id": "a", "type": "agentic", "tools": [SHOP]},
        {"id": "b", "type": "agentic", "tools": []},
        {"id": "c", "type": "agentic"},
    )
    assert [tools_for(d, b) for b in ("a", "b", "c", "nothing")] == [[SHOP], [], [SHOP, SEND], []]


def test_incomplete_steps_are_named():
    d = flow({"id": "a", "type": "tool"}, {"id": "a", "type": "answer", "text": "x"})
    found = {p.path: p.message for p in check(d) if p.path.startswith("pattern")}
    assert any("needs tool" in m for m in found.values()), found
