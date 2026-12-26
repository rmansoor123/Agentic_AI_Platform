"""The agent command line.

uv run python scripts/agent.py validate packs/merchant/agents/merchant-support.yaml     check a definition, change nothing
"""

import argparse
import os
import sys
from pathlib import Path
from typing import Any

import httpx

WHO = {
    "org_id": os.environ.get("AGENT_ORG", "org_demo"),
    "user_id": os.environ.get("AGENT_USER", "usr_admin"),
}


def port(name: str, default: int) -> str:
    return f"http://127.0.0.1:{os.environ.get(name, default)}"


IDENTITY, PROVISIONING = port("PORT_IDENTITY", 18001), port("PORT_PROVISIONING", 18017)


def call(method: str, url: str, body: Any = None) -> Any:
    try:
        r = httpx.post(IDENTITY + "/v1/dev/token", json=WHO, timeout=10)
        token = r.raise_for_status().json()["access_token"]
        r = httpx.request(method, url, json=body, headers={"Authorization": f"Bearer {token}"}, timeout=60)
    except httpx.HTTPError as exc:
        sys.exit(f"the platform does not answer ({exc}); is it running? make up")
    if r.status_code >= 400:
        sys.exit(f"{url}: {r.status_code} {r.text}")
    return r.json()


def validate(a: argparse.Namespace) -> int:
    try:
        text = a.file.read_text()
    except (OSError, UnicodeDecodeError) as exc:
        sys.exit(f"cannot read {a.file}: {exc}")
    out = call("POST", PROVISIONING + "/v1/definitions:validate", {"text": text})
    for p in out["problems"]:
        rule = f"  [{p['rule']}]" if p["rule"] else ""
        print(f"{a.file}:{p['line'] or 1}: {p['path']}: {p['message']}{rule}")
    count = len(out["problems"])
    print(f"{a.file}: valid" if out["valid"] else f"{count} problem{'s' if count != 1 else ''}")
    return 0 if out["valid"] else 1


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = p.add_subparsers(dest="command", required=True)
    v = commands.add_parser("validate", help="check a definition, change nothing")
    v.add_argument("file", type=Path)
    v.set_defaults(run=validate)
    a = p.parse_args()
    return int(a.run(a))


if __name__ == "__main__":
    sys.exit(main())
