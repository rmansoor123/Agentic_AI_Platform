"""What `kubectl get agents` says, and when the operator leaves things alone."""

import pytest
from agent_operator import main as op
from common.errors import PlatformError

DEFINITION = {"metadata": {"name": "helper", "org_id": "org_demo"}}
STEPS = [
    {"step": "version", "state": "ready", "detail": "v"},
    {"step": "review", "state": "waiting", "detail": "needs approval by risk"},
]


class Patch:
    def __init__(self):
        self.status = {}


class Fake:
    """Answers like the platform, and remembers what it was asked."""

    def __init__(self, answers, serving=None):
        self.answers, self.live, self.asked, self.services = list(answers), serving, [], self

    async def token(self, org):
        return f"token-of-{org}"

    async def serving(self, name, token):
        return self.live

    still_waits = op.Platform.still_waits

    async def call(self, method, service, path, token, body=None, **_):
        self.asked.append(path)
        out = self.answers.pop(0)
        if isinstance(out, Exception):
            raise out
        return out


async def bring(monkeypatch, fake, status=None, generation=1, name="helper"):
    monkeypatch.setattr(op, "platform", fake, raising=False)
    patch = Patch()
    await op.bring(name, {"definition": DEFINITION}, status or {}, {"generation": generation}, patch)
    return patch.status


def answer(status, **more):
    return {"status": status, "version_id": "ver_1", "semver": "c-1", "steps": STEPS, "error": None} | more


@pytest.mark.req("DEV-F13")
@pytest.mark.parametrize(
    ("out", "phase", "said"),
    [
        (answer("done"), "Ready", "in service"),
        (answer("waiting_for_review"), "WaitingForReview", "review: needs approval by risk"),
        (answer("failed", error="POLICY_DENIED: no"), "Failed", "POLICY_DENIED: no"),
        ({"status": "invalid", "problems": [{"path": "tools", "message": "no such tool"}]}, "Invalid", "tools: no such tool"),
    ],
)  # fmt: skip
async def test_the_answer_is_shown(monkeypatch, out, phase, said):
    status = await bring(monkeypatch, Fake([out]))
    assert (status["phase"], status["message"], status["observedGeneration"]) == (phase, said, 1)


@pytest.mark.req("DEV-F13")
async def test_what_is_in_service_is_left_alone_and_drift_is_put_right(monkeypatch):
    ready = {"phase": "Ready", "versionId": "ver_1", "observedGeneration": 1}
    same = Fake([], serving="ver_1")
    assert await bring(monkeypatch, same, ready) == {} and same.asked == []
    for fake, generation in (
        (Fake([answer("done")], serving="ver_other"), 1),
        (Fake([answer("done")], serving="ver_1"), 2),
    ):
        assert (await bring(monkeypatch, fake, ready, generation))["phase"] == "Ready"
        assert fake.asked == ["/v1/definitions:apply"]


@pytest.mark.req("DEV-F13")
async def test_a_wait_leaves_no_records_until_somebody_decides(monkeypatch):
    waiting = {"phase": "WaitingForReview", "versionId": "ver_1", "observedGeneration": 1}
    fake = Fake([{"waiting_for": ["risk"]}])
    assert await bring(monkeypatch, fake, waiting) == {} and fake.asked == ["/v1/versions/ver_1/submit"]
    fake = Fake([{"waiting_for": []}, answer("done")])
    assert (await bring(monkeypatch, fake, waiting))["phase"] == "Ready"


@pytest.mark.req("DEV-F13")
async def test_names_must_agree_and_an_outage_is_tried_again(monkeypatch):
    fake = Fake([])
    assert (await bring(monkeypatch, fake, name="other"))["phase"] == "Invalid" and fake.asked == []
    with pytest.raises(op.kopf.TemporaryError):
        await bring(monkeypatch, Fake([PlatformError("UNAVAILABLE", "gone")]))
