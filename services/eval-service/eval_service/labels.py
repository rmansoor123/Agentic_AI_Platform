"""The labeling queue lives in Langfuse, where reviewers read the conversation and score it (EVAL-F10)."""

from datetime import UTC, datetime
from typing import Any

import httpx
from common.config import env
from common.errors import PlatformError
from ulid import ULID

from eval_service.rubrics import RUBRICS

QUEUE = "judge-calibration"


def trace_hex(trace_id: str) -> str:
    return f"{int(ULID.from_str(trace_id.removeprefix('trc_'))):032x}"


class Labels:
    def __init__(self) -> None:
        auth = (env("LANGFUSE_PUBLIC_KEY"), env("LANGFUSE_SECRET_KEY"))
        self._http = httpx.AsyncClient(base_url=env("LANGFUSE_URL"), auth=auth, timeout=20)

    async def close(self) -> None:
        await self._http.aclose()

    async def _call(self, method: str, path: str, **kw: Any) -> Any:
        try:
            r = await self._http.request(method, f"/api/public{path}", **kw)
        except httpx.HTTPError as exc:
            raise PlatformError("UNAVAILABLE", "the labeling tool is unreachable") from exc
        if r.status_code >= 400:
            raise PlatformError("UPSTREAM_ERROR", f"the labeling tool returned {r.status_code}")
        return r.json()

    async def _all(self, path: str, **params: Any) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for page in range(1, 100):
            out = await self._call("GET", path, params=params | {"page": page, "limit": 100})
            rows += out["data"]
            if page >= out["meta"]["totalPages"]:
                break
        return rows

    async def queue(self) -> str:
        """The queue with one 1-to-5 score per rubric, created on first use."""
        for q in await self._all("/annotation-queues"):
            if q["name"] == QUEUE:
                return str(q["id"])
        known = {c["name"]: c["id"] for c in await self._all("/score-configs") if not c["isArchived"]}
        for name, text in RUBRICS.items():
            if name not in known:
                body = {
                    "name": name,
                    "dataType": "NUMERIC",
                    "minValue": 1,
                    "maxValue": 5,
                    "description": text,
                }
                known[name] = (await self._call("POST", "/score-configs", json=body))["id"]
        body = {
            "name": QUEUE,
            "description": "Score each conversation from 1 to 5. Judge scores are not shown, so they cannot sway you.",
            "scoreConfigIds": [known[r] for r in RUBRICS],
        }
        return str((await self._call("POST", "/annotation-queues", json=body))["id"])

    async def publish(self, trace_id: str, dialogue: list[dict[str, str]], facts: dict[str, Any]) -> None:
        """Puts the conversation itself at the top of the trace, so nobody has to dig through spans to read it."""
        body = {
            "id": trace_hex(trace_id),
            "name": "eval conversation",
            "input": {"conversation": dialogue[:-1], "facts": facts},
            "output": dialogue[-1]["content"] if dialogue else "",
            "tags": ["eval", "to-label"],
        }
        event = {
            "id": f"label-{trace_id}",
            "type": "trace-create",
            "timestamp": datetime.now(UTC).isoformat(),
            "body": body,
        }
        out = await self._call("POST", "/ingestion", json={"batch": [event]})
        if out.get("errors"):
            raise PlatformError("UPSTREAM_ERROR", "the labeling tool refused a conversation")

    async def add(self, queue: str, trace_ids: list[str]) -> int:
        """Returns how many were new."""
        there = {i["objectId"] for i in await self._all(f"/annotation-queues/{queue}/items")}
        new = [t for t in map(trace_hex, trace_ids) if t not in there]
        for t in new:
            await self._call(
                "POST", f"/annotation-queues/{queue}/items", json={"objectId": t, "objectType": "TRACE"}
            )
        return len(new)

    async def human_scores(self) -> dict[tuple[str, str], int]:
        """(trace, rubric) to score. Only scores a person gave in the labeling screen count."""
        rows = await self._all("/v2/scores", source="ANNOTATION")
        return {
            (s["traceId"], s["name"]): round(s["value"])
            for s in rows
            if s["name"] in RUBRICS and s["traceId"]
        }
