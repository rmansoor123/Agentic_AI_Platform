"""Every template runs end to end with scripted steps (ORCH-F02)."""

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from platform_sdk import patterns
from platform_sdk.agent import StopRun


class Ctx:
    """Scripted stand-in for AgentContext."""

    def __init__(self, replies=(), outcomes=()):
        self.replies, self.outcomes, self.calls, self.run_id = list(replies), list(outcomes), [], "run_t"

    def enter_step(self):
        pass

    async def model(self, *_, **__):
        return self.replies.pop(0)

    async def tool(self, name, args, **kw):
        self.calls.append((name, args, kw["confirmation_id"]))
        return self.outcomes.pop(0)

    async def guard_output(self, text):
        return text


class Harness:
    def __init__(self, graph, ctx=None):
        self.graph = graph.graph.compile(checkpointer=InMemorySaver())
        self.config = {"configurable": {"thread_id": "t", "ctx": ctx or Ctx()}}

    async def __call__(self, value=None):
        return await self.graph.ainvoke({} if value is None else value, self.config)


def gives(**out):
    async def step(state, ctx):
        return {k: v(state) if callable(v) else v for k, v in out.items()}

    return step


def call(name, arguments="{}"):
    return {"tool_calls": [{"id": "1", "function": {"name": name, "arguments": arguments}}]}


@pytest.mark.req("ORCH-F02")
async def test_workflow_runs_steps_in_order():
    steps = [("a", gives(done=["a"])), ("b", gives(done=["b"], answer=lambda s: f"after {s['done']}"))]
    assert (await Harness(patterns.workflow(steps))())["answer"] == "after ['a']"


@pytest.mark.req("ORCH-F02")
@pytest.mark.parametrize(("route", "answer"), [("sales", "s"), ("unheard of", "f")])
async def test_router_falls_back_on_an_unknown_route(route, answer):
    g = patterns.router(gives(route=route), {"sales": gives(answer="s")}, gives(answer="f"))
    assert (await Harness(g)())["answer"] == answer


@pytest.mark.req("ORCH-F02")
async def test_react_pauses_for_confirmation_then_acts_once():
    ask = {"outcome": "confirmation_required", "request_id": "apr_1", "expires_at": "x", "summary": "Restart"}
    ctx = Ctx([call("dev__restart", '{"id": 1}'), {"content": "Restarted."}], [ask, {"outcome": "success"}])
    run = Harness(patterns.react(branch="b", prompt="p"), ctx)
    assert (await run())["__interrupt__"][0].value["request_id"] == "apr_1"
    assert (await run(Command(resume="approved")))["answer"] == "Restarted."
    assert ctx.calls == [("dev.restart", {"id": 1}, None), ("dev.restart", {"id": 1}, "apr_1")]


@pytest.mark.req("ORCH-F02")
async def test_react_stops_at_its_limit():
    ctx = Ctx([call("a__b")] * 3, [{"outcome": "success"}] * 3)
    with pytest.raises(StopRun, match="max_steps"):
        await Harness(patterns.react(branch="b", prompt="p", max_steps=2), ctx)()


@pytest.mark.req("ORCH-F02")
async def test_plan_and_execute_does_every_task_and_refuses_long_plans():
    execute, finish = gives(done=lambda s: [s["plan"][0].upper()]), gives(answer=lambda s: "".join(s["done"]))
    assert (await Harness(patterns.plan_and_execute(gives(plan=["x", "y"]), execute, finish))())[
        "answer"
    ] == "XY"
    with pytest.raises(StopRun, match="plan_too_long"):
        await Harness(patterns.plan_and_execute(gives(plan=["x"] * 9), execute, finish))()


@pytest.mark.req("ORCH-F02")
async def test_supervisor_delegates_until_finished_and_is_bounded():
    order = {0: "research", 1: "write", 2: "finish"}
    workers = {"research": gives(done=["notes"]), "write": gives(done=["draft"])}
    finish = gives(answer=lambda s: "+".join(s["done"]))
    choose = gives(route=lambda s: order[len(s.get("done", []))])
    assert (await Harness(patterns.supervisor(choose, workers, finish))())["answer"] == "notes+draft"
    with pytest.raises(StopRun, match="max_rounds"):
        await Harness(patterns.supervisor(gives(route="write"), workers, finish, max_rounds=3))()
    with pytest.raises(StopRun, match="unknown_worker"):
        await Harness(patterns.supervisor(gives(route="hacker"), workers, finish))()


@pytest.mark.req("ORCH-F02")
@pytest.mark.parametrize(("outcome", "answer"), [("arrived", "paid"), ("timed_out", "late")])
async def test_event_driven_waits_for_an_event_or_the_deadline(outcome, answer):
    g = patterns.event_driven(
        gives(answer="working on it"),
        "case_closed",
        lambda s: "CASE-1",
        gives(answer="paid"),
        gives(answer="late"),
        deadline_hours=24,
    )
    run = Harness(g)
    state = await run()
    assert state["answer"] == "working on it" and state["__interrupt__"][0].value["key"] == "CASE-1"
    assert (await run(Command(resume={"outcome": outcome})))["answer"] == answer
