"""The agent command line.

uv run python scripts/agent.py validate packs/merchant/agents/merchant-support.yaml     check a definition, change nothing
uv run python scripts/agent.py apply FILE [--semver 1.2.0]    set up everything it asks for; run it again to continue
uv run python scripts/agent.py apply FILE --skip-evals "why"  put it in service without evals; the reason is recorded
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


def call(method: str, url: str, body: Any = None, confirm: bool = False) -> Any:
    """confirm: sign in again first, which the platform asks for before anything that skips a check."""
    try:
        r = httpx.post(IDENTITY + "/v1/dev/token", json=WHO, timeout=10)
        token = r.raise_for_status().json()["access_token"]
        if confirm:
            code = {"code": os.environ.get("AGENT_CODE") or input("second factor code: ")}
            r = httpx.post(
                IDENTITY + "/v1/dev/step-up", json=code, headers={"Authorization": f"Bearer {token}"}
            )
            token = r.raise_for_status().json()["access_token"]
        r = httpx.request(method, url, json=body, headers={"Authorization": f"Bearer {token}"}, timeout=60)
    except httpx.HTTPError as exc:
        sys.exit(f"the platform does not answer ({exc}); is it running? make up")
    if r.status_code >= 400:
        sys.exit(f"{url}: {r.status_code} {r.text}")
    return r.json()


def read(file: Path) -> str:
    try:
        return file.read_text()
    except (OSError, UnicodeDecodeError) as exc:
        sys.exit(f"cannot read {file}: {exc}")


def apply(a: argparse.Namespace) -> int:
    body = {"text": read(a.file), "semver": a.semver, "bypass_reason": a.skip_evals}
    out = call("POST", PROVISIONING + "/v1/definitions:apply", body, confirm=bool(a.skip_evals))
    if out["status"] == "invalid":
        return report(a.file, out)
    for s in out["steps"]:
        print(f"  {s['state']:9}{s['step']:24}{s['detail']}")
    print(f"{out['agent']}: {out['status'].replace('_', ' ')}  ({out['run_id']})")
    if out["error"]:
        print(out["error"])
    return {"done": 0, "failed": 1}.get(out["status"], 3)  # 3: somebody else has to act first


def validate(a: argparse.Namespace) -> int:
    return report(a.file, call("POST", PROVISIONING + "/v1/definitions:validate", {"text": read(a.file)}))


def report(file: Path, out: dict[str, Any]) -> int:
    for p in out["problems"]:
        rule = f"  [{p['rule']}]" if p["rule"] else ""
        print(f"{file}:{p['line'] or 1}: {p['path']}: {p['message']}{rule}")
    count = len(out["problems"])
    print(f"{file}: valid" if out["valid"] else f"{count} problem{'s' if count != 1 else ''}")
    return 0 if out["valid"] else 1


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = p.add_subparsers(dest="command", required=True)
    v = commands.add_parser("validate", help="check a definition, change nothing")
    v.add_argument("file", type=Path)
    v.set_defaults(run=validate)
    s = commands.add_parser("apply", help="set up everything a definition asks for")
    s.add_argument("file", type=Path)
    s.add_argument("--semver", help="made from the content if left out")
    s.add_argument("--skip-evals", metavar="REASON", help="needs a second factor; the reason is recorded")
    s.set_defaults(run=apply)
    a = p.parse_args()
    return int(a.run(a))


if __name__ == "__main__":
    sys.exit(main())
