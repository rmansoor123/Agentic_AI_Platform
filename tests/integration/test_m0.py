import os
import shutil
import subprocess

import asyncpg
import httpx
import pytest

pytestmark = pytest.mark.integration
PG = f"127.0.0.1:{os.environ.get('PORT_POSTGRES', '18432')}/platform"
IDENTITY = f"http://127.0.0.1:{os.environ.get('PORT_IDENTITY', '18001')}"


@pytest.fixture
async def owner():
    conn = await asyncpg.connect(f"postgresql://platform_owner:{os.environ['POSTGRES_PASSWORD']}@{PG}")
    for org, user, mer in (("org_t1", "usr_a", "mer_a"), ("org_t2", "usr_b", "mer_b")):
        await conn.execute(
            "INSERT INTO organizations (org_id, name, region) VALUES ($1, $1, 'US') ON CONFLICT DO NOTHING",
            org,
        )
        await conn.execute(
            "INSERT INTO users (org_id, user_id, email, roles, subtenant_ids)"
            " VALUES ($1, $2, 'x@demo.example', '{merchant_owner}', ARRAY[$3]) ON CONFLICT DO NOTHING",
            org,
            user,
            mer,
        )
    yield conn
    await conn.close()


@pytest.mark.req("XC-TEN-01")
async def test_database_itself_isolates_tenants(owner):
    app = await asyncpg.connect(f"postgresql://svc_identity:{os.environ['DB_PW_IDENTITY']}@{PG}")
    core = await asyncpg.connect(f"postgresql://svc_mock:{os.environ['DB_PW_MOCK']}@{PG}")
    with pytest.raises(asyncpg.PostgresError, match="app.org_id"):
        await app.fetch("SELECT * FROM users")
    async with app.transaction():
        await app.execute("SELECT set_config('app.org_id', 'org_t1', true)")
        assert [r["user_id"] for r in await app.fetch("SELECT user_id FROM users")] == ["usr_a"]
    with pytest.raises(asyncpg.InsufficientPrivilegeError, match="row-level security"):
        async with core.transaction():
            await core.execute("SELECT set_config('app.org_id', 'org_t1', true)")
            await core.execute(
                "INSERT INTO mock_cases (org_id, subtenant_id, case_id, kind, summary)"
                " VALUES ('org_t2', 'm', 'c', 'support', 's')"
            )
    await app.close()
    await core.close()


async def test_sign_in_and_cross_tenant_refusal(owner):
    async with httpx.AsyncClient(base_url=IDENTITY) as c:
        good = {"org_id": "org_t1", "user_id": "usr_a", "subtenant_id": "mer_a"}
        r = await c.post("/v1/dev/token", json=good)
        assert r.status_code == 200
        me = await c.get("/v1/me", headers={"Authorization": f"Bearer {r.json()['access_token']}"})
        assert me.json()["subtenant_id"] == "mer_a"
        for bad in ({"org_id": "org_t2"}, {"subtenant_id": "mer_b"}, {"user_id": "usr_b"}):
            assert (await c.post("/v1/dev/token", json=good | bad)).status_code == 401
        assert (await c.get("/v1/me")).status_code == 401


@pytest.mark.req("INFRA-F01")
@pytest.mark.req("INFRA-N01")
async def test_stack_is_healthy():
    # wait_healthy.py already gated this run on every container, with a 180 s limit (target: 10 min).
    async with httpx.AsyncClient() as c:
        assert (await c.get(f"{IDENTITY}/healthz")).json()["status"] == "ok"


@pytest.mark.req("XC-SEC-05")
def test_secret_scan_blocks_a_committed_secret(tmp_path):
    assert shutil.which("docker")
    fake = "ghp_" + "aB3dE5fG7hJ9kL1mN3pQ5rS7tU9vW1xY3zA5"
    (tmp_path / "leak.py").write_text(f'token = "{fake}"\n')
    r = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "-v",
            f"{tmp_path}:/s:ro",
            "ghcr.io/gitleaks/gitleaks:v8.21.2",
            "dir",
            "/s",
            "--redact",
            "--no-banner",
        ],
        capture_output=True,
        text=True,
    )
    assert r.returncode == 1 and "leaks found" in r.stderr
