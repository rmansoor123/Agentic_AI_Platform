"""The template for a tool server (TOOL-F13). A server is a list of tools; everything around them is the same:

- a caller needs a token for exactly this tool, which only mcp-gateway can get (TOOL-F03)
- arguments are checked against the schema before the tool runs, and unknown ones are refused
- each call leaves one log line, without arguments, because those can hold private data
- an error tells the caller that it failed, never why; the reason is in the log
"""

import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import jsonschema
from common.auth import Claims, tool_scope, verify
from common.config import env
from common.errors import PlatformError
from mcp import types as t
from mcp.server import Server
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route
from telemetry.setup import remote_trace, span

log = logging.getLogger("mcp-server")


@dataclass
class Call:
    """Who is asking. token is for this one tool; pass it on, so the system behind checks it too."""

    claims: Claims
    token: str


Handler = Callable[[dict[str, Any], Call], Awaitable[dict[str, Any]]]


@dataclass
class Tool:
    name: str  # without the server's name
    description: str
    run: Handler
    properties: dict[str, Any] = field(default_factory=dict)
    optional: tuple[str, ...] = ()

    @property
    def schema(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": self.properties,
            "required": [p for p in self.properties if p not in self.optional],
            "additionalProperties": False,
        }


def permitted(header: str | None, server: str, tool: str) -> Call:
    token = (header or "").removeprefix("Bearer ")
    claims = verify(token, env("JWT_PUBLIC_KEY"))
    if not claims.actor or claims.scopes != [tool_scope(f"{server}.{tool}")]:
        raise PlatformError("FORBIDDEN", "a token for exactly this tool is required")
    return Call(claims, token)


async def handle(
    server: str, tools: dict[str, Tool], header: str | None, name: str, args: dict[str, Any]
) -> dict[str, Any]:
    tool, started, outcome = tools.get(name), time.monotonic(), "error"
    try:
        if tool is None:
            raise PlatformError("NOT_FOUND", "no such tool")
        call = permitted(header, server, name)
        wrong = [e.message for e in jsonschema.Draft202012Validator(tool.schema).iter_errors(args)]
        if wrong:
            raise PlatformError("INVALID_REQUEST", "arguments do not fit the schema")
        out = await tool.run(args, call)
        outcome = "ok"
        return out
    except PlatformError as exc:
        outcome = exc.code.lower()
        raise
    finally:
        log.warning("%s.%s %s %d ms", server, name, outcome, (time.monotonic() - started) * 1000)


def one(server: str, listed: list[Tool]) -> Any:
    """The MCP application of one server. mount() puts it under a path."""
    tools = {x.name: x for x in listed}

    async def list_tools(_: Any, __: Any) -> t.ListToolsResult:
        return t.ListToolsResult(
            tools=[t.Tool(name=x.name, description=x.description, input_schema=x.schema) for x in listed]
        )

    async def call_tool(ctx: Any, p: t.CallToolRequestParams) -> t.CallToolResult:
        with remote_trace(ctx.request.headers), span("tool_server", f"{server}.{p.name}"):
            try:
                out = await handle(
                    server, tools, ctx.request.headers.get("authorization"), p.name, p.arguments or {}
                )
            except Exception as exc:
                if not isinstance(exc, PlatformError):
                    log.exception("%s.%s failed", server, p.name)
                return t.CallToolResult(content=[t.TextContent(type="text", text="failed")], is_error=True)
        return t.CallToolResult(
            content=[t.TextContent(type="text", text=json.dumps(out))], structured_content=out
        )

    return Server(server, on_list_tools=list_tools, on_call_tool=call_tool).streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )


def serve(servers: dict[str, list[Tool]]) -> Starlette:
    """One process, one or more servers, each at /<server>/mcp."""
    apps = {name: one(name, tools) for name, tools in servers.items()}

    from contextlib import AsyncExitStack, asynccontextmanager

    @asynccontextmanager
    async def lifespan(_: Any) -> Any:
        async with AsyncExitStack() as stack:
            for app in apps.values():
                await stack.enter_async_context(app.router.lifespan_context(app))
            yield

    async def healthz(_: Request) -> JSONResponse:
        return JSONResponse({"status": "ok", "servers": sorted(apps)})

    return Starlette(
        routes=[Route("/healthz", healthz), *(Mount(f"/{name}", app) for name, app in apps.items())],
        lifespan=lifespan,
    )
