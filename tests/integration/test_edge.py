"""The encrypted way in, and the short-lived tokens of services that work while nobody is signed in (M9)."""

import os
import ssl
import subprocess

import httpx
import pytest
from common.auth import verify
from common.config import env

from tests.integration.test_tools import IDENTITY, REGISTRY, post
from tests.integration.test_trust import SKIP, STACK

pytestmark = pytest.mark.integration
PORTS = {"portal": ("PORT_EDGE", 18443, "/demo/home.html"), "traces": ("PORT_EDGE_TRACES", 18444, "/"),
         "dashboards": ("PORT_EDGE_DASHBOARDS", 18445, "/login")}  # fmt: skip


@pytest.fixture(scope="module")
def trusted():
    """The authority's own certificate, taken from the container: the check of the server is a real one."""
    out = subprocess.run(
        ["docker", "exec", f"{STACK}-edge-1", "cat", "/data/caddy/pki/authorities/local/root.crt"],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    return ssl.create_default_context(cadata=out.stdout)


@pytest.mark.req("XC-SEC-04")
@pytest.mark.req("TRUST-F23")
@pytest.mark.parametrize("name", PORTS)
def test_every_page_opens_over_tls_and_only_over_tls(trusted, name):
    variable, port, path = PORTS[name]
    base = f"localhost:{os.environ.get(variable, port)}"
    with httpx.Client(verify=trusted, follow_redirects=True) as c:
        r = c.get(f"https://{base}{path}")
    assert r.status_code == 200 and "max-age" in r.headers["strict-transport-security"]
    with pytest.raises(httpx.ConnectError, match="(?i)certificate"):
        httpx.get(
            f"https://{base}{path}"
        )  # an unknown authority is refused, so the check above means something
    try:
        assert httpx.get(f"http://{base}{path}").status_code == 400
    except httpx.TransportError:
        pass
    old = ssl.create_default_context(cadata=None)
    old.check_hostname, old.verify_mode = False, ssl.CERT_NONE
    old.minimum_version, old.maximum_version = ssl.TLSVersion.TLSv1, ssl.TLSVersion.TLSv1_1
    with pytest.raises((httpx.TransportError, ssl.SSLError)):
        httpx.get(f"https://{base}{path}", verify=old)


async def service_token(key, org="org_demo"):
    async with httpx.AsyncClient() as c:
        return await c.post(
            IDENTITY + "/v1/service-token", json={"org_id": org}, headers={"X-Service-Key": key}
        )


@pytest.mark.req("DEV-F04")
@pytest.mark.req("TRUST-F01")
async def test_a_service_token_is_short_and_can_neither_approve_nor_skip():
    for key in ("wrong", env("SVC_KEY_CHANNEL"), env("SVC_KEY_RUNTIME")):
        assert (await service_token(key)).status_code in (401, 403)
    assert (await service_token(env("SVC_KEY_OPERATOR"), "org_nowhere")).status_code == 403
    r = await service_token(env("SVC_KEY_OPERATOR"))
    token = r.json()["access_token"]
    claims = verify(token, env("JWT_PUBLIC_KEY"))
    assert (
        r.json()["expires_in"] <= 300 and claims.sub == "svc_operator" and claims.roles == ["platform_admin"]
    )
    async with httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as c:
        [version, *_] = [a["version_id"] for a in (await c.get(REGISTRY + "/v1/agents")).json()]
    review = {"role": "agent-security", "decision": "approved", "reason": "I say so myself"}
    assert (await post(REGISTRY, f"/v1/versions/{version}/reviews", token, **review)).status_code == 403
    skip = {"percent": 100, "bypass_reason": SKIP}
    assert (await post(REGISTRY, f"/v1/versions/{version}/traffic", token, **skip)).status_code in (401, 403)
