"""Agents as Kubernetes resources (DEV-F13, ADR-0037). `kubectl apply` of an Agent does what `agent deploy` does.

The operator brings no rules of its own: provisioning-service checks, registers and releases, exactly as for the portal and the
command line. This compares what the cluster says with what is in service, asks for the difference, and shows the answer in
`kubectl get agents`. It can neither approve a version nor skip its evals."""

import logging
from typing import Any

import kopf
from common.clients import Services
from common.config import env
from common.errors import PlatformError

GROUP, VERSION, PLURAL = "platform.internal", "v1", "agents"
WAIT_S = 20.0  # while people or evals decide
CHECK_S = 120.0  # is it still what is in service?
PHASES = {
    "done": "Ready",
    "waiting_for_review": "WaitingForReview",
    "waiting_for_evals": "WaitingForEvals",
    "invalid": "Invalid",
    "failed": "Failed",
}
log = logging.getLogger("agent-operator")


def state_of(out: dict[str, Any], generation: int) -> dict[str, Any]:
    """What `kubectl get agents` shows about one answer of provisioning-service."""
    phase = PHASES.get(out["status"], "Failed")
    if phase == "Invalid":
        said = "; ".join(
            f"{p.get('path') or 'definition'}: {p['message']}" for p in out.get("problems", [])[:5]
        )
    elif phase == "Failed":
        said = out.get("error") or "see the log of provisioning-service"
    else:
        last = out["steps"][-1] if out.get("steps") else {"step": "", "detail": ""}
        said = "in service" if phase == "Ready" else f"{last['step']}: {last['detail']}"
    return {
        "phase": phase, "message": said[:1000], "versionId": out.get("version_id"), "semver": out.get("semver"),
        "observedGeneration": generation,
    }  # fmt: skip


def settled(status: Any, generation: int, serving: str | None) -> bool:
    """Nothing to do: this very text is in service, or it can never be until somebody changes it."""
    if status.get("observedGeneration") != generation:
        return False
    return bool(
        status.get("phase") == "Invalid"
        or (status.get("phase") == "Ready" and status.get("versionId") == serving)
    )


class Platform:
    def __init__(self) -> None:
        self.services = Services()

    async def token(self, org_id: str) -> str:
        out = await self.services.call(
            "POST",
            "IDENTITY",
            "/v1/service-token",
            "none",
            {"org_id": org_id},
            headers={"X-Service-Key": env("SERVICE_KEY")},
        )
        return str(out["access_token"])

    async def serving(self, name: str, token: str) -> str | None:
        agents = await self.services.call("GET", "REGISTRY", "/v1/agents", token)
        return next((a["version_id"] for a in agents if a["name"] == name), None)

    async def still_waits(self, status: Any, name: str, token: str) -> bool:
        """Asking again for every wait would leave a record each time, so look first whether somebody decided."""
        version = status.get("versionId")
        if status.get("phase") == "WaitingForReview":
            out = await self.services.call("POST", "REGISTRY", f"/v1/versions/{version}/submit", token)
            return bool(out["waiting_for"])
        if status.get("phase") == "WaitingForEvals":
            known = await self.services.call("GET", "REGISTRY", f"/v1/agents/{name}/versions", token)
            return not any(v["version_id"] == version and v["decision"] == "pass" for v in known)
        return False


platform: Platform


@kopf.on.startup()
async def start(settings: kopf.OperatorSettings, **_: Any) -> None:
    global platform
    platform = Platform()
    settings.persistence.finalizer = f"{GROUP}/operator"
    settings.persistence.progress_storage = kopf.AnnotationsProgressStorage(prefix=GROUP)
    settings.persistence.diffbase_storage = kopf.AnnotationsDiffBaseStorage(prefix=GROUP)
    settings.posting.level = logging.WARNING


@kopf.on.cleanup()
async def stop(**_: Any) -> None:
    await platform.services.close()


async def bring(name: str | None, spec: Any, status: Any, meta: Any, patch: Any) -> None:
    definition, generation = dict(spec["definition"]), meta["generation"]
    about = definition.get("metadata") or {}
    if about.get("name") != name:
        wrong = {"path": "metadata.name", "message": f"must be {name}, like the resource"}
        patch.status.update(state_of({"status": "invalid", "problems": [wrong]}, generation))
        return
    try:
        token = await platform.token(str(about.get("org_id")))
        if settled(status, generation, await platform.serving(str(name), token)):
            return
        if status.get("observedGeneration") == generation and await platform.still_waits(
            status, str(name), token
        ):
            return
        out = await platform.services.call(
            "POST", "PROVISIONING", "/v1/definitions:apply", token, {"definition": definition}
        )
    except PlatformError as exc:
        if exc.code in ("UNAVAILABLE", "UPSTREAM_ERROR"):
            raise kopf.TemporaryError(f"the platform does not answer: {exc.detail}", delay=10) from exc
        out = {"status": "failed", "error": f"{exc.code}: {exc.detail}"}
    now = state_of(out, generation)
    if now != {k: status.get(k) for k in now}:
        log.warning("%s: %s, %s", name, now["phase"], now["message"])
    patch.status.update(now)


@kopf.on.create(GROUP, VERSION, PLURAL)
@kopf.on.update(GROUP, VERSION, PLURAL, field="spec")
async def changed(name: str | None, spec: Any, status: Any, meta: Any, patch: Any, **_: Any) -> None:
    await bring(name, spec, status, meta, patch)


@kopf.timer(
    GROUP,
    VERSION,
    PLURAL,
    interval=WAIT_S,
    initial_delay=WAIT_S,
    when=lambda status, **_: status.get("phase") != "Ready",
)
@kopf.timer(
    GROUP,
    VERSION,
    PLURAL,
    id="still_in_service",
    interval=CHECK_S,
    initial_delay=CHECK_S,
    when=lambda status, **_: status.get("phase") == "Ready",
)
async def look_again(name: str | None, spec: Any, status: Any, meta: Any, patch: Any, **_: Any) -> None:
    await bring(name, spec, status, meta, patch)


@kopf.on.delete(GROUP, VERSION, PLURAL, when=lambda spec, **_: spec.get("onDelete") == "Retire")
async def removed(name: str | None, spec: Any, **_: Any) -> None:
    """Retiring ends an agent's identities for good, so deleting a resource does it only if the resource says so."""
    token = await platform.token(str(spec["definition"]["metadata"]["org_id"]))
    body = {"status": "retired", "reason": "its Agent resource was deleted from the cluster"}
    try:
        await platform.services.call("POST", "REGISTRY", f"/v1/agents/{name}/status", token, body)
    except PlatformError as exc:
        if exc.code != "NOT_FOUND":  # it never came into being
            raise kopf.TemporaryError(exc.detail, delay=10) from exc


@kopf.on.probe(id="platform")
async def alive(**_: Any) -> str:
    return "ok"
