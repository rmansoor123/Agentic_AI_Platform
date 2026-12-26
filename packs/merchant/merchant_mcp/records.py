"""The pack's other tool servers, built with the kit. Names, texts and schemas come from tools.yaml, so the registry and the
server cannot disagree."""

from pathlib import Path
from typing import Any

import httpx
import yaml
from common.config import env
from mcp_kit.server import Call, Handler, Tool, serve


def forward(name: str) -> Handler:
    async def run(args: dict[str, Any], call: Call) -> dict[str, Any]:
        # Each core system also refuses the other's tokens, so a mistake here cannot reach live data.
        target = env("SANDBOX_API_URL" if call.claims.dry_run else "MOCK_API_URL")
        async with httpx.AsyncClient(base_url=target, timeout=5) as c:
            r = await c.post(f"/tools/{name}", json=args, headers={"Authorization": f"Bearer {call.token}"})
        r.raise_for_status()
        out: dict[str, Any] = r.json()
        return out

    return run


def servers(names: list[str]) -> dict[str, list[Tool]]:
    found: dict[str, list[Tool]] = {n: [] for n in names}
    for t in yaml.safe_load((Path(__file__).parents[1] / "tools.yaml").read_text()):
        server, _, tool = t["name"].partition(".")
        if server in found:
            found[server].append(Tool(tool, t["description"], forward(t["name"]), t["properties"]))
    return found


app = serve(servers(env("MCP_SERVERS").split(",")))
