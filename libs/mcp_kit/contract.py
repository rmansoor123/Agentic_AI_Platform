"""Does a tool server keep the contract that mcp-gateway relies on? (TOOL-F13)

    python -m mcp_kit.contract FOLDER      FOLDER holds main.py (with "app") and tools.yaml (with an "example" for each tool)

It starts the server on a free port with keys made for this check only, and talks to it like the gateway does.
"""

import asyncio
import base64
import importlib.util
import os
import socket
import sys
from pathlib import Path
from typing import Any

import httpx2
import uvicorn
import yaml
from common.auth import Claims, sign, tool_scope
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client


async def problems(folder: Path) -> list[str]:
    key = Ed25519PrivateKey.generate()
    private = base64.b64encode(key.private_bytes_raw()).decode()
    os.environ["JWT_PUBLIC_KEY"] = base64.b64encode(key.public_key().public_bytes_raw()).decode()
    spec = importlib.util.spec_from_file_location("tool_server", folder / "main.py")
    if spec is None or spec.loader is None:
        return ["there is no main.py"]
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(module.app, host="127.0.0.1", port=port, log_level="critical"))
    running = asyncio.create_task(server.serve())
    while not server.started:  # noqa: ASYNC110  (uvicorn has no event for it)
        await asyncio.sleep(0.05)

    async def talk(url: str, scopes: list[str], fn: Any) -> Any:
        agent = Claims(sub="usr_check", org_id="org_check", actor="ver_check", scopes=scopes)
        http = httpx2.AsyncClient(headers={"Authorization": f"Bearer {sign(agent, private)}"}, timeout=30)
        async with http, Client(streamable_http_client(url, http_client=http)) as c:
            return await fn(c)

    out: list[str] = []
    declared = yaml.safe_load((folder / "tools.yaml").read_text())
    try:
        for name in sorted({t["name"].split(".")[0] for t in declared}):
            url = f"http://127.0.0.1:{port}/{name}/mcp"
            mine = {t["name"].split(".", 1)[1]: t for t in declared if t["name"].startswith(name + ".")}
            offered = {t.name: t for t in (await talk(url, [], lambda c: c.list_tools())).tools}
            out += [
                f"{name}.{x} is only in one of main.py and tools.yaml" for x in offered.keys() ^ mine.keys()
            ]
            for tool in offered.keys() & mine.keys():
                full, given = f"{name}.{tool}", mine[tool]
                if offered[tool].description != given["description"]:
                    out.append(
                        f"{full}: the description differs from tools.yaml, so its review would not cover it"
                    )
                if offered[tool].input_schema.get("properties") != given["properties"]:
                    out.append(f"{full}: the arguments differ from tools.yaml")

                async def use(scopes: list[str], args: dict[str, Any], t: str = tool, at: str = url) -> Any:
                    return await talk(at, scopes, lambda c: c.call_tool(t, args))

                good = await use([tool_scope(full)], given["example"])
                if good.is_error:
                    out.append(f"{full}: its own example fails")
                elif extra := set(good.structured_content) - set(given["output_fields"]):
                    out.append(f"{full}: returns {', '.join(sorted(extra))}, which tools.yaml does not list")
                for what, scopes, args in (
                    ("a token for another tool", [tool_scope("other.tool")], given["example"]),
                    ("a token for two tools", [tool_scope(full), tool_scope("other.tool")], given["example"]),
                    ("an unknown argument", [tool_scope(full)], given["example"] | {"unknown_argument": 1}),
                ):
                    refused = await use(scopes, args)
                    if not refused.is_error:
                        out.append(f"{full}: accepts {what}")
                    elif refused.content[0].text != "failed":
                        out.append(f"{full}: tells the caller why it failed")
    finally:
        server.should_exit = True
        await running
    return out


if __name__ == "__main__":
    found = asyncio.run(problems(Path(sys.argv[1])))
    print("\n".join(found) or "the server keeps the contract")
    sys.exit(bool(found))
