"""Plays the core systems of the demo: announce.py EVENT KEY [--user U] [--merchant M] [--in-minutes N] [key=value …]"""

import argparse
import json
import os
import subprocess
import time

import httpx

INSIDE = (
    "import json,sys,urllib.request as u; b,t=sys.argv[1:];"
    "u.urlopen(u.Request('http://127.0.0.1:8000/events',b.encode(),{'Authorization':'Bearer '+t,'Content-Type':'application/json'}),timeout=10)"
)


def announce(name: str, key: str, *, user: str | None = None, merchant: str | None = None,
             occurs_at: float | None = None, **data: str) -> None:  # fmt: skip
    base = f"http://127.0.0.1:{os.environ.get('PORT_IDENTITY', '18001')}"
    who = {"org_id": "org_demo", "user_id": "usr_admin"}
    token = httpx.post(base + "/v1/dev/token", json=who).raise_for_status().json()["access_token"]
    event = {
        "name": name,
        "key": key,
        "user_id": user,
        "subtenant_id": merchant,
        "occurs_at": occurs_at,
        "data": data,
    }
    # The core system is on a closed network, like a real one, so the demo speaks to it from inside its container.
    box = f"{os.environ.get('COMPOSE_PROJECT_NAME', 'agent-platform')}-mock-domain-apis-1"
    subprocess.run(["docker", "exec", box, "python", "-c", INSIDE, json.dumps(event), token], check=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("name")
    p.add_argument("key")
    p.add_argument("--user")
    p.add_argument("--merchant")
    p.add_argument("--in-minutes", type=float)
    p.add_argument("data", nargs="*")
    a = p.parse_args()
    at = time.time() + a.in_minutes * 60 if a.in_minutes is not None else None
    announce(
        a.name, a.key, user=a.user, merchant=a.merchant, occurs_at=at, **dict(d.split("=", 1) for d in a.data)
    )
