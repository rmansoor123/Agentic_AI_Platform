"""Install, upgrade or remove an industry pack: python -m scripts.pack install merchant --org org_beta

On a demo stack this script also plays the reviewers, and says so in every approval. In real use a person approves in the
portal, and `install` is called again to continue.
"""

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

import httpx
from schemas.pack import ROOT, problems

REVIEWERS = {"agent-security": "usr_sam", "agent-privacy": "usr_priya", "agent-risk": "usr_rosa"}
PLAYED = "Seed data of a demo stack: approved by the seed script, not by a person."
NO_EVALS = "Seed data of a demo stack: there is no earlier version to compare with."


def at(service: str, port: int) -> str:
    return os.environ.get(f"{service}_URL") or f"http://127.0.0.1:{os.environ.get(f'PORT_{service}', port)}"


class Installer:
    def __init__(self, org: str) -> None:
        self.org = org
        self.identity, self.registry = at("IDENTITY", 18001), at("REGISTRY", 18002)
        self.provisioning = at("PROVISIONING", 18017)

    async def __aenter__(self) -> "Installer":
        self.http = httpx.AsyncClient(timeout=300)
        token = await self.sign_in("usr_admin")
        r = await self.http.post(
            self.identity + "/v1/dev/step-up",
            json={"code": "000000"},
            headers={"Authorization": f"Bearer {token}"},
        )
        self.admin = r.raise_for_status().json()["access_token"]
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.http.aclose()

    async def sign_in(self, user: str) -> str:
        r = await self.http.post(self.identity + "/v1/dev/token", json={"org_id": self.org, "user_id": user})
        return str(r.raise_for_status().json()["access_token"])

    async def send(self, method: str, url: str, body: Any = None, token: str | None = None) -> Any:
        headers = {"Authorization": f"Bearer {token or self.admin}"}
        r = await self.http.request(method, url, json=body, headers=headers)
        if r.is_error:
            raise SystemExit(f"{method} {url}: {r.status_code} {r.text[:500]}")
        return r.json()

    async def review(self, version: str) -> None:
        waiting = (await self.send("POST", f"{self.registry}/v1/versions/{version}/submit"))["waiting_for"]
        for role in waiting:
            body = {"role": role, "decision": "approved_with_conditions", "conditions": PLAYED}
            await self.send(
                "POST",
                f"{self.registry}/v1/versions/{version}/reviews",
                body,
                await self.sign_in(REVIEWERS[role]),
            )

    async def install(
        self, name: str, monthly_usd: dict[str, float] | None = None, play: bool = True
    ) -> dict[str, Any]:
        """With play, the demo's reviewers approve what waits for them, and the installation goes on."""
        url, body = f"{self.provisioning}/v1/packs/{name}/install", {"monthly_usd": monthly_usd or {}}
        if play:
            body["bypass_reason"] = NO_EVALS  # type: ignore[assignment]
        out: dict[str, Any] = await self.send("POST", url, body)
        if play and out["servers_to_approve"]:
            security = await self.sign_in(REVIEWERS["agent-security"])
            for server in await self.send(
                "GET", f"{self.provisioning}/v1/packs/{name}/servers", token=security
            ):
                await self.send("POST", self.registry + "/v1/tool-servers", server, security)
            out = await self.send("POST", url, body)
        waiting = [a["version_id"] for a in out["agents"].values() if a["status"] == "waiting_for_review"]
        if play and waiting:
            for version in waiting:
                await self.review(version)
            out = await self.send("POST", url, body)
        if play and out["status"] != "installed":
            raise SystemExit(f"{name} was not installed: {json.dumps(out)}")
        return out

    async def deploy(self, definition: dict[str, Any]) -> None:
        url, body = (
            f"{self.provisioning}/v1/definitions:apply",
            {"definition": definition, "bypass_reason": NO_EVALS},
        )
        out = await self.send("POST", url, body)
        if out["status"] == "waiting_for_review":
            await self.review(out["version_id"])
            out = await self.send("POST", url, body)
        if out["status"] != "done":
            raise SystemExit(f"{definition['metadata']['name']}: {json.dumps(out)}")


async def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=["check", "install", "upgrade", "uninstall"])
    p.add_argument("pack")
    p.add_argument("--org", default="org_demo")
    p.add_argument(
        "--budget", action="append", default=[], metavar="AGENT=USD", help="monthly budget of one agent"
    )
    p.add_argument("--no-reviewers", action="store_true", help="stop where a person must approve")
    a = p.parse_args()
    if found := problems(ROOT / Path(a.pack).name):
        sys.exit("\n".join(found))
    if a.action == "check":
        print(f"{a.pack}: the manifest and the folder agree")
        return
    async with Installer(a.org) as i:
        if a.action == "uninstall":
            url = f"{i.provisioning}/v1/packs/{a.pack}/uninstall"
            out = await i.send("POST", url, {"reason": "removed on the command line"})
        else:
            budgets = {k: float(v) for k, _, v in (b.partition("=") for b in a.budget)}
            if a.pack != "platform" and not a.no_reviewers:
                await i.install("platform")
            out = await i.install(a.pack, budgets, play=not a.no_reviewers)
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
