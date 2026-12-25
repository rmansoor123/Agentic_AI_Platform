"""MCP server for search_knowledge. Permissions are enforced by knowledge-service from the forwarded token."""

from typing import Any

import httpx
from common.config import env
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse

mcp = MCPServer("knowledge")


async def search_knowledge(query: str, ctx: Context) -> dict[str, Any]:
    async with httpx.AsyncClient(base_url=env("KNOWLEDGE_URL"), timeout=10) as c:
        r = await c.post(
            "/v1/search",
            json={"query": query},
            headers={"Authorization": (ctx.headers or {}).get("authorization", "")},
        )
    r.raise_for_status()
    out: dict[str, Any] = r.json()
    return out


async def healthz(_: Request) -> JSONResponse:
    return JSONResponse({"status": "ok"})


mcp.tool()(search_knowledge)
mcp.custom_route("/healthz", methods=["GET"])(healthz)
app = mcp.streamable_http_app(
    stateless_http=True,
    json_response=True,
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)
