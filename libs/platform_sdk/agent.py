"""Platform SDK: the only way an agent graph reaches models, tools, guardrails and channels.

A pack module exposes `build() -> AgentGraph`. Every node runs inside a span and the run limits (ORCH-F01, F05).
"""

import asyncio
import hashlib
import json
import time
from collections.abc import Awaitable, Callable
from typing import Any, cast

import httpx2
from common.auth import Claims
from common.clients import Services
from common.config import env
from common.errors import PlatformError
from common.timing import waiting, watch
from langchain_core.runnables import RunnableConfig
from langgraph.graph import StateGraph
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from opentelemetry.propagate import inject
from schemas.envelope import Envelope
from telemetry.setup import span

MAX_STEPS, MAX_WALL_S, MAX_REPEATS, TOOL_RETRIES = 25, 120.0, 3, 2
RETRYABLE = {"unavailable", "rate_limited", "in_progress"}
Emit = Callable[[str, dict[str, Any]], Awaitable[None]]


class StopRun(Exception):
    """The run must end now and go to a human. reason is stored; user_message is shown."""

    def __init__(self, reason: str, user_message: str | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.user_message = (
            user_message or "I couldn't finish this myself, so I'm passing it to our support team."
        )


class AgentContext:
    """Per-run handle. Holds the token, so it travels in the run config and is never checkpointed."""

    def __init__(
        self,
        *,
        claims: Claims,
        token: str,
        envelope: Envelope,
        run_id: str,
        definition: dict[str, Any],
        history: list[dict[str, Any]],
        attempts: list[dict[str, Any]],
        services: Services,
        emit: Emit,
    ) -> None:
        self.claims, self.token, self.envelope, self.run_id = claims, token, envelope, run_id
        self.definition, self.history, self.attempts = definition, history, attempts
        self._services, self.emit = services, emit
        self._deadline = time.monotonic() + MAX_WALL_S  # waiting for a person does not count
        self._steps = 0
        self.recalled: list[str] = []  # memory notes given to the latest model call

    def enter_step(self) -> None:
        self._steps += 1
        if self._steps > MAX_STEPS:
            raise StopRun("max_steps")
        if time.monotonic() > self._deadline:
            raise StopRun("max_wall_time")

    async def progress(self, message: str) -> None:
        await self.emit("progress", {"message": message})

    async def model(
        self,
        step: str,
        *,
        branch: str,
        prompt: str,
        use: str = "default",
        steps: list[dict[str, Any]] | None = None,
        results: dict[str, Any] | None = None,
        as_json: bool = False,
    ) -> dict[str, Any]:
        """One model call: context-service builds the briefing, model-gateway screens, routes and meters it."""
        e = self.envelope
        ctx = await self._retry(
            "CONTEXT",
            "/v1/context:assemble",
            {
                "org_id": e.org_id,
                "subtenant_id": e.subtenant_id,
                "trace_id": e.trace_id,
                "run_id": self.run_id,
                "session_id": e.session_id,
                "agent_version_id": self.claims.actor,
                "step": step,
                "branch": branch,
                "prompt": prompt,
                "history": self.history,
                "state": {"messages": steps or [], "tool_results": results or {}},
                "query": e.content.text,
            },
        )
        self.recalled = [m["text"] for m in ctx.get("memories", [])]
        body: dict[str, Any] = {
            "messages": ctx["messages"],
            "metadata": self.definition["models"][use] | {"run_id": self.run_id, "trace_id": e.trace_id},
        }
        if ctx["tools"]:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t["name"].replace(".", "__"),
                        "description": t["description"],
                        "parameters": t["input_schema"],
                    },
                }
                for t in ctx["tools"]
            ]
        if as_json:
            body["response_format"] = {"type": "json_object"}
        out = await self._retry("MODEL", "/v1/chat/completions", body)
        message: dict[str, Any] = out["choices"][0]["message"]
        return message

    async def _retry(self, service: str, path: str, body: dict[str, Any]) -> dict[str, Any]:
        """A short outage of a platform service is retried; anything else ends the run and goes to a person."""
        for attempt in range(TOOL_RETRIES + 1):
            try:
                with waiting("model" if service == "MODEL" else "service"):
                    out: dict[str, Any] = await self._services.call("POST", service, path, self.token, body)
                return out
            except PlatformError as exc:
                if exc.code == "BUDGET_EXCEEDED":
                    raise StopRun("budget_exceeded") from exc
                temporary = exc.code in ("UPSTREAM_ERROR", "UNAVAILABLE", "RATE_LIMITED")
                if not temporary or attempt == TOOL_RETRIES:
                    raise StopRun(f"{service.lower()}_{exc.code.lower()}") from exc
                await asyncio.sleep(0.5 * 2**attempt)
        raise AssertionError("unreachable")

    async def tool(
        self, name: str, args: dict[str, Any], *, call_key: str, confirmation_id: str | None = None
    ) -> dict[str, Any]:
        """call_key names this action within the run; retries and resumes reuse it, so it runs at most once."""
        signature = hashlib.sha256(
            json.dumps([name, args, confirmation_id], sort_keys=True).encode()
        ).hexdigest()[:16]
        if sum(a["signature"] == signature for a in self.attempts) >= MAX_REPEATS - 1:
            raise StopRun("loop_detected")
        e = self.envelope
        meta = {
            "org_id": e.org_id,
            "subtenant_id": e.subtenant_id,
            "trace_id": e.trace_id,
            "run_id": self.run_id,
            "agent_version_id": self.claims.actor,
            "on_behalf_of": self.claims.sub,
            "idempotency_key": hashlib.sha256(f"{self.run_id}:{call_key}".encode()).hexdigest(),
        }
        if confirmation_id:
            meta["confirmation_id"] = confirmation_id
        out: dict[str, Any] = {"outcome": "unavailable"}
        for attempt in range(TOOL_RETRIES + 1):
            try:
                with waiting("tool"):
                    out = await self._call_gateway(name, args, meta)
            except Exception:  # transport errors arrive wrapped in exception groups
                out = {"outcome": "unavailable"}
            if out["outcome"] not in RETRYABLE:
                break
            if attempt < TOOL_RETRIES:
                await asyncio.sleep(0.5 * 2**attempt)
        attempt_made = {"tool": name, "outcome": out["outcome"], "signature": signature}
        if "tool_disabled" in out.get("reasons", []):
            attempt_made["switched_off"] = True
        self.attempts.append(attempt_made)
        return out

    async def policy(self, package: str, facts: dict[str, Any]) -> dict[str, Any]:
        """A rule set of a pack. No answer ends the run: a missing rule must never look like a passed one."""
        body = {"package": package, "input": facts, "trace_id": self.envelope.trace_id}
        return await self._retry("POLICY", "/v1/evaluate", body)

    async def delegate(self, agent: str, text: str) -> dict[str, Any]:
        """Hand a task to another agent and wait for its answer (ORCH-F10). It gets only the tools that both of us have."""
        body = {
            "jsonrpc": "2.0", "id": self.run_id, "method": "message/send",
            "params": {"message": {"role": "user", "messageId": self.run_id, "parts": [{"kind": "text", "text": text}]}},
        }  # fmt: skip
        out = await self._services.call("POST", "CHANNEL", f"/a2a/{agent}", self.token, body)
        if "error" in out:
            raise StopRun("delegation_failed")
        task = out["result"]
        said = " ".join(
            p["text"] for a in task.get("artifacts", []) for p in a["parts"] if p["kind"] == "text"
        )
        return {"state": task["status"]["state"], "answer": said, "task_id": task["id"]}

    async def request_approval(
        self, action: str, *, key: str, summary: str, evidence: dict[str, Any], levels: int = 1
    ) -> None:
        """Ask the reviewers named in hitl.approve. Once per key; the run then waits for the business event."""
        body = {
            "type": "approve", "tool": action, "subject_key": key, "summary": summary, "evidence": evidence,
            "trace_id": self.envelope.trace_id, "levels": levels,
        }  # fmt: skip
        await self._retry("APPROVAL", "/v1/requests", body)

    async def notify(self, channel: str, text: str, *, key: str, subject: str | None = None) -> str:
        """Message the user outside the conversation. Screened first; the key makes a repeat harmless.

        subject: what it is about. The user gets one message about it, however many conversations wait for it."""
        text = await self.guard_output(text)
        body = {
            "channel": channel,
            "body": text,
            "run_id": self.run_id,
            "idempotency_key": key,
            "subject_key": subject,
        }
        await self._services.call("POST", "CHANNEL", "/v1/notifications", self.token, body)
        return text

    async def _call_gateway(self, name: str, args: dict[str, Any], meta: dict[str, Any]) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {self.token}"}
        inject(headers)
        http = httpx2.AsyncClient(headers=headers, timeout=75)
        async with http, Client(streamable_http_client(env("MCP_GATEWAY_URL"), http_client=http)) as mcp:
            result = await mcp.call_tool(name, args, meta=cast(Any, meta))
        out = result.structured_content
        if not isinstance(out, dict):
            raise ValueError("gateway returned no structured outcome")
        return out

    async def guard_output(self, text: str, sources: list[Any] | None = None) -> str:
        """sources: everything the answer may take facts from. When given, unsupported facts are replaced."""
        risk = self.definition.get("risk", {})
        context: dict[str, Any] = {"risk_tier": risk.get("tier"), "profile": risk.get("guardrail_profile")}
        if sources is not None:
            context["sources"] = [
                json.dumps(s) for s in [*sources, self.envelope.content.text, *self.recalled]
            ]
        body = {
            "checkpoint": "output",
            "agent_version_id": self.claims.actor,
            "trace_id": self.envelope.trace_id,
            "org_id": self.claims.org_id,
            "content": {"text": text},
            "context": context,
        }
        try:
            with waiting("service"):
                r = await self._services.call("POST", "GUARDRAIL", "/v1/check", self.token, body)
        except PlatformError as exc:
            raise StopRun("guardrail_unavailable") from exc
        if r["action"] in ("block", "escalate"):
            raise StopRun("output_blocked")
        return str(r["content"]["text"])


Node = Callable[[Any, AgentContext], Awaitable[dict[str, Any]]]


def needs_person(attempts: list[dict[str, Any]]) -> bool:
    """The agent wanted a tool that an operator switched off. Whatever it says next, the job is not done (TRUST-F31)."""
    return any(a.get("switched_off") for a in attempts)


class AgentGraph:
    """StateGraph whose nodes always run with a context, a span and limits. The runtime accepts nothing else."""

    def __init__(self, state: type) -> None:
        self.graph: Any = StateGraph(state)

    def node(self, name: str, fn: Node, *, join: bool = False) -> None:
        """join=True waits for every parallel branch before running."""

        async def run(state: Any, config: RunnableConfig) -> dict[str, Any]:
            ctx: AgentContext = config["configurable"]["ctx"]
            ctx.enter_step()
            with span("step", name, **{"run_id": ctx.run_id}), watch("step", name=name):
                return await fn(state, ctx)

        self.graph.add_node(name, run, defer=join)

    def edge(self, a: str, b: str) -> None:
        self.graph.add_edge(a, b)

    def branch(self, a: str, choose: Callable[[Any], str | list[str]], targets: list[str]) -> None:
        """choose returns one target, or several to run at the same time."""
        self.graph.add_conditional_edges(a, choose, targets)
