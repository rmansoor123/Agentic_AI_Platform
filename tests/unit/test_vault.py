import re
from pathlib import Path

import pytest
import yaml
from common.errors import PlatformError
from common.vault import SEALED, seal, unseal

from scripts.migrate import matrix
from scripts.scan_pii import BANK, CARD, SSN, leaks


class Keys:
    """The few statements the vault uses, on a list."""

    def __init__(self):
        self.rows = []

    async def fetchrow(self, _, org, subtenant):
        return next((r for r in self.rows if (r["org_id"], r["subtenant_id"]) == (org, subtenant)), None)

    async def execute(self, _, org, key_id, subtenant, wrapped):
        self.rows.append({"org_id": org, "key_id": key_id, "subtenant_id": subtenant, "wrapped": wrapped})

    async def fetch(self, _, ids):
        return [r for r in self.rows if r["key_id"] in ids]


@pytest.fixture
def keys(monkeypatch):
    monkeypatch.setenv("TENANT_KEK", "11" * 32)
    return Keys()


@pytest.mark.req("TRUST-F23")
async def test_each_merchant_has_its_own_key_and_a_destroyed_one_opens_nothing(keys):
    a, b = await seal(keys, "org_1", "mer_a", "hello"), await seal(keys, "org_1", "mer_b", "hello")
    assert "hello" not in a and SEALED.fullmatch(a)[1] != SEALED.fullmatch(b)[1]
    assert a != await seal(keys, "org_1", "mer_a", "hello")  # equal texts cannot be recognized
    assert await unseal(keys, [a, "plain", b]) == ["hello", "plain", "hello"]
    keys.rows[0]["wrapped"] = None
    with pytest.raises(PlatformError):
        await unseal(keys, [a])
    with pytest.raises(PlatformError):
        await seal(keys, "org_1", "mer_a", "again")
    assert await unseal(keys, [b]) == ["hello"]


@pytest.mark.req("TRUST-F23")
def test_ports_are_local_and_storage_is_encrypted():
    services = yaml.safe_load(Path("docker-compose.yml").read_text())["services"]
    ports = [p for s in services.values() for p in s.get("ports", [])]
    assert ports and all(p.startswith("127.0.0.1:") for p in ports)
    assert services["minio"]["environment"]["MINIO_KMS_AUTO_ENCRYPTION"] == "on"
    # The only plain-HTTP model address is Ollama on this machine.
    urls = re.findall(r"http://[^\s\"']+", Path("deploy/litellm/config.yaml").read_text())
    assert all(u.startswith("http://host.docker.internal") for u in urls)


@pytest.mark.req("XC-SEC-03")
def test_every_service_has_its_own_login():
    services = yaml.safe_load(Path("docker-compose.yml").read_text())["services"]
    logins = [
        m[1] for s in services.values() if isinstance(s.get("environment"), dict)
        for v in s["environment"].values() if (m := re.search(r"//svc_(\w+):", str(v)))
    ]  # fmt: skip
    # KEDA's login exists on Kubernetes only, where one ScaledObject uses it.
    logins += re.findall(
        r"userName: svc_(\w+)", Path("deploy/helm/agent-platform/templates/scaling.yaml").read_text()
    )
    assert len(logins) == len(set(logins)) and set(logins) == set(matrix())


@pytest.mark.req("XC-SEC-01")
def test_the_scan_recognizes_each_number_however_it_is_written():
    for text in (
        CARD,
        CARD.replace(" ", ""),
        CARD.replace(" ", "-"),
        SSN,
        SSN.replace("-", ""),
        BANK,
        f"acct {BANK}.",
    ):
        assert len(list(leaks(f"x {text} y"))) == 1, text
    assert list(leaks("order 9000123456789 and [ACCOUNT]")) == []
