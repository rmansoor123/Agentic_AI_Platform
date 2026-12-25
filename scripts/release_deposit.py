"""Play the risk team: resolve Maria's newest open risk case, then show the text message she gets."""

import os
import sys
import time

import httpx

base = lambda name, port: f"http://127.0.0.1:{os.environ.get(name, port)}"  # noqa: E731
IDENTITY, CHANNEL, EVAL = base("PORT_IDENTITY", 18001), base("PORT_CHANNEL", 18000), base("PORT_EVAL", 18010)


def token(user: str, subtenant: str | None) -> dict[str, str]:
    r = httpx.post(
        IDENTITY + "/v1/dev/token", json={"org_id": "org_demo", "user_id": user, "subtenant_id": subtenant}
    )
    return {"Authorization": f"Bearer {r.raise_for_status().json()['access_token']}"}


maria, admin = token("usr_maria", "mer_maria_bakery"), token("usr_admin", None)
case = sys.argv[1] if len(sys.argv) > 1 else ""
if not case:
    sys.exit("usage: make release-deposit CASE=CASE-XXXXXXXX  (the number the agent gave Maria)")
httpx.post(f"{EVAL}/v1/simulate/cases/{case}/resolve", headers=admin, timeout=20).raise_for_status()
print("risk team resolved", case)
for _ in range(60):
    texts = [
        n["body"] for n in httpx.get(CHANNEL + "/v1/notifications", headers=maria).json() if case in n["body"]
    ]
    if texts:
        sys.exit(print("text to Maria:", texts[0]))
    time.sleep(0.5)
sys.exit("no text arrived within 30 s")
