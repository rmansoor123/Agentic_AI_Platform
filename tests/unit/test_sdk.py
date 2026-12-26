import types

import pytest
from agent_runtime import main as runtime
from common.auth import Claims
from common.errors import PlatformError
from langgraph.graph import StateGraph
from merchant_agents import support
from platform_sdk.agent import MAX_STEPS, AgentContext, StopRun, needs_person


class FakeServices:
    def __init__(self, results):
        self.results, self.calls = list(results), 0

    async def call(self, method, service, path, token, body=None, **_):
        if service == "CONTEXT":
            return {"messages": [], "tools": []}
        self.calls += 1
        r = self.results.pop(0)
        if isinstance(r, Exception):
            raise r
        return {"choices": [{"message": r}]}


def context(services=None):
    envelope = types.SimpleNamespace(
        org_id="o", subtenant_id="m", trace_id="t", session_id="s", content=types.SimpleNamespace(text="q")
    )

    async def emit(*_):
        pass

    return AgentContext(
        claims=Claims(sub="u", org_id="o", actor="ver_1"),
        token="t",
        envelope=envelope,
        run_id="run_1",
        definition={"models": {"default": {}}},
        history=[],
        attempts=[],
        services=services,
        emit=emit,
    )


@pytest.mark.req("ORCH-F01")
def test_only_sdk_graphs_from_installed_packs_load(monkeypatch):
    monkeypatch.setenv("AGENT_PACKAGES", "merchant_agents")
    monkeypatch.setattr(runtime, "saver", None, raising=False)
    runtime.load_graph({"pattern": {"graph": {"module": "merchant_agents.support"}}})
    with pytest.raises(PlatformError, match="installed pack"):
        runtime.load_graph({"pattern": {"graph": {"module": "os.path"}}})
    monkeypatch.setattr(support, "build", lambda: StateGraph(support.State))
    with pytest.raises(PlatformError, match="SDK"):
        runtime.load_graph({"pattern": {"graph": {"module": "merchant_agents.support"}}})


@pytest.mark.req("ORCH-F05")
async def test_limits_stop_the_run(monkeypatch):
    ctx = context()
    for _ in range(MAX_STEPS):
        ctx.enter_step()
    with pytest.raises(StopRun, match="max_steps"):
        ctx.enter_step()
    late = context()
    late._deadline = 0
    with pytest.raises(StopRun, match="max_wall_time"):
        late.enter_step()
    looping = context()

    async def ok(*_):
        return {"outcome": "success"}

    looping._call_gateway = ok
    for i in range(2):
        await looping.tool("a.b", {"x": 1}, call_key=str(i))
    with pytest.raises(StopRun, match="loop_detected"):
        await looping.tool("a.b", {"x": 1}, call_key="3")


@pytest.mark.req("ORCH-F05")
async def test_budget_error_stops_without_a_retry():
    services = FakeServices([PlatformError("BUDGET_EXCEEDED", "x")])
    with pytest.raises(StopRun, match="budget_exceeded"):
        await context(services).model("s", branch="b", prompt="p")
    assert services.calls == 1


@pytest.mark.req("ORCH-F08")
async def test_failures_are_retried_twice_then_escalated(monkeypatch):
    async def no_wait(_):
        pass

    monkeypatch.setattr("platform_sdk.agent.asyncio.sleep", no_wait)
    down = PlatformError("UNAVAILABLE", "x")
    assert (await context(FakeServices([down, down, {"content": "ok"}])).model("s", branch="b", prompt="p"))[
        "content"
    ] == "ok"
    services = FakeServices([down] * 3)
    with pytest.raises(StopRun) as stop:
        await context(services).model("s", branch="b", prompt="p")
    assert services.calls == 3 and "support team" in stop.value.user_message
    ctx, keys = context(), []

    async def fails(name, args, meta):
        keys.append(meta["idempotency_key"])
        raise TimeoutError

    ctx._call_gateway = fails
    assert (await ctx.tool("a.b", {}, call_key="k"))["outcome"] == "unavailable"
    assert len(keys) == 3 and len(set(keys)) == 1  # every retry is the same action


@pytest.mark.req("ORCH-F08")
async def test_a_short_context_outage_does_not_end_the_run(monkeypatch):
    async def no_wait(_):
        pass

    monkeypatch.setattr("platform_sdk.agent.asyncio.sleep", no_wait)
    services, real, failures = FakeServices([{"content": "ok"}]), FakeServices.call, [1, 1]

    async def flaky(self, method, service, path, token, body=None, **kw):
        if service == "CONTEXT" and failures:
            failures.pop()
            raise PlatformError("UPSTREAM_ERROR", "x")
        return await real(self, method, service, path, token, body, **kw)

    monkeypatch.setattr(FakeServices, "call", flaky)
    assert (await context(services).model("s", branch="b", prompt="p"))["content"] == "ok"


@pytest.mark.req("TRUST-F31")
async def test_a_switched_off_tool_means_a_person_is_needed():
    ctx = context()

    async def off(name, args, meta):
        return {"outcome": "denied", "reasons": ["tool_disabled"]}

    ctx._call_gateway = off
    assert not needs_person(ctx.attempts)
    await ctx.tool("a.b", {}, call_key="k")
    assert needs_person(ctx.attempts)
