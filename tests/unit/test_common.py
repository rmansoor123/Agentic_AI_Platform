import base64
import json
import re
import subprocess
from pathlib import Path

import pytest
from common import auth
from common.auth import Claims
from common.errors import PlatformError
from common.ids import new_id
from common.service import create_app
from common.tenancy import TenantDB
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import Depends
from fastapi.testclient import TestClient
from schemas.envelope import Envelope


def keys() -> tuple[str, str]:
    k = Ed25519PrivateKey.generate()
    return (
        base64.b64encode(k.private_bytes_raw()).decode(),
        base64.b64encode(k.public_key().public_bytes_raw()).decode(),
    )


def test_ids_are_prefixed_unique_and_checked():
    assert re.fullmatch(r"agt_[0-9A-Z]{26}", new_id("agt"))
    assert new_id("agt") != new_id("agt")
    with pytest.raises(ValueError):
        new_id("nope")


def test_token_round_trip_and_rejections():
    private, public = keys()
    token = auth.sign(Claims(sub="usr_maria", org_id="org_demo", roles=["merchant_owner"]), private)
    assert auth.verify(token, public).sub == "usr_maria"
    expired = auth.sign(Claims(sub="u", org_id="org_demo"), private, ttl_s=-1)
    no_org = auth.sign(Claims(sub="u", org_id=""), private)
    for bad, pub in ((expired, public), (token, keys()[1]), (token[:-4] + "AAAA", public), (no_org, public)):
        with pytest.raises(PlatformError):
            auth.verify(bad, pub)


def test_errors_are_problem_details_and_never_echo_input(monkeypatch):
    private, public = keys()
    monkeypatch.setenv("JWT_PUBLIC_KEY", public)
    app = create_app("t")

    @app.get("/x", dependencies=[Depends(auth.require_claims)])
    async def x(n: int) -> int:
        return n

    client = TestClient(app)
    r = client.get("/x?n=1")
    assert (r.status_code, r.json()["code"]) == (401, "UNAUTHENTICATED")
    assert r.headers["content-type"] == "application/problem+json"
    token = auth.sign(Claims(sub="u", org_id="org_demo"), private)
    r = client.get("/x?n=123-45-6789", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 422 and "123-45-6789" not in r.text


@pytest.mark.req("XC-TEN-01")
async def test_data_layer_rejects_missing_org():
    db = TenantDB(pool=None)  # must refuse before touching the pool
    for bad in (None, "", "org_x'; --", "acme"):
        with pytest.raises(PlatformError, match="org_id"):
            async with db.tx(bad):
                pass


@pytest.mark.req("XC-TEN-01")
def test_every_table_has_org_id_and_rls():
    sql = "\n".join(p.read_text() for p in Path().glob("**/migrations/*.sql") if ".venv" not in p.parts)
    tables = re.findall(r"CREATE TABLE (\w+) \((.*?)\n\);", sql, re.S)
    copies = re.findall(r"CREATE TABLE ([\w.]+) \(LIKE (\w+) INCLUDING ALL\);", sql)
    assert tables and len(tables) + len(copies) == sql.count("CREATE TABLE")
    for name, original in copies:
        assert original in dict(tables) and f"enable_tenant_rls('{name}')" in sql, name
    for name, body in tables:
        assert re.search(r"\borg_id text\b", body), name
        assert f"enable_tenant_rls('{name}')" in sql, name


@pytest.mark.req("XC-TEN-01")
def test_services_cannot_bypass_the_data_layer():
    for path in [*Path("services").rglob("*.py"), *Path("packs").rglob("*.py")]:
        assert "asyncpg" not in path.read_text(), f"{path} must use common.tenancy"


def test_envelope_matches_the_spec_example():
    spec = Path("docs/spec.md").read_text()
    raw = re.search(r"#### Common envelope.*?```json\n(.*?)```", spec, re.S)[1]
    assert set(json.loads(raw)) == set(Envelope.model_validate_json(raw).model_dump())


@pytest.mark.req("INFRA-F03")
def test_test_stack_is_separate_and_disposable():
    out = subprocess.run(["make", "-n", "integration"], capture_output=True, text=True, check=True).stdout
    assert "-p agent-platform-test" in out and "down -v" in out
    down = subprocess.run(["make", "-n", "down"], capture_output=True, text=True, check=True).stdout
    assert "-v" not in down


@pytest.mark.req("XC-SEC-06")
def test_ci_scans_dependencies_and_containers():
    assert "make ci" in (ci := Path(".github/workflows/ci.yml").read_text())
    make = Path("Makefile").read_text()
    assert "make scan-image" in ci and "trivy" in make and "--exit-code 1" in make and "pip-audit" in make
