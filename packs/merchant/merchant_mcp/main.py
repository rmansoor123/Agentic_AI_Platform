"""Three MCP servers (devices, payments, cases); MCP_SERVER picks which one this process is."""

from typing import Any

import httpx
from common.auth import bearer
from common.config import env
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse

NAME = env("MCP_SERVER")
mcp = MCPServer(f"merchant-{NAME}")


async def call(ctx: Context, method: str, path: str, body: Any = None) -> dict[str, Any]:
    headers = {"Authorization": (ctx.headers or {}).get("authorization", "")}
    # Each core system also refuses the other's tokens, so a mistake here cannot reach live data.
    target = "SANDBOX_API_URL" if bearer(headers["Authorization"]).dry_run else "MOCK_API_URL"
    async with httpx.AsyncClient(base_url=env(target), timeout=5) as c:
        r = await c.request(method, path, json=body, headers=headers)
    r.raise_for_status()
    out: dict[str, Any] = r.json()
    return out


async def get_device_health(ctx: Context) -> dict[str, Any]:
    return await call(ctx, "GET", "/devices")


async def restart_device(device_id: str, ctx: Context) -> dict[str, Any]:
    return await call(ctx, "POST", f"/devices/{device_id}/restart")


async def push_firmware_update(device_id: str, ctx: Context) -> dict[str, Any]:
    return await call(ctx, "POST", f"/devices/{device_id}/firmware")


async def get_deposit_status(ctx: Context) -> dict[str, Any]:
    return await call(ctx, "GET", "/deposits/latest")


async def get_risk_score(application_id: str, ctx: Context) -> dict[str, Any]:
    return await call(
        ctx, "POST", "/tools/merchant-payments.get_risk_score", {"application_id": application_id}
    )


async def create_support_case(summary: str, ctx: Context) -> dict[str, Any]:
    return await call(ctx, "POST", "/cases", {"kind": "support", "summary": summary})


async def create_risk_case(summary: str, ctx: Context) -> dict[str, Any]:
    return await call(ctx, "POST", "/cases", {"kind": "risk", "summary": summary})


SERVERS: dict[str, list[Any]] = {
    "devices": [get_device_health, restart_device, push_firmware_update],
    "payments": [get_deposit_status, get_risk_score],
    "cases": [create_support_case, create_risk_case],
}
for fn in SERVERS[NAME]:
    mcp.tool()(fn)


async def healthz(_: Request) -> JSONResponse:
    return JSONResponse({"status": "ok"})


mcp.custom_route("/healthz", methods=["GET"])(healthz)
app = mcp.streamable_http_app(
    stateless_http=True,
    json_response=True,
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)
