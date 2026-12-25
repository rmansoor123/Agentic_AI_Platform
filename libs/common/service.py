"""Shared FastAPI factory: errors, tracing and health behave the same in every service."""

from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import FastAPI
from telemetry.setup import instrument

from common import errors

Check = Callable[[], Awaitable[None]]


def create_app(name: str, *, ready: Check | None = None, lifespan: Any = None) -> FastAPI:
    app = FastAPI(title=name, version="1", lifespan=lifespan)
    errors.install(app)
    instrument(app, name)

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, str]:
        if ready is not None:
            try:
                await ready()
            except Exception as exc:
                raise errors.PlatformError("UNAVAILABLE", "dependency not ready") from exc
        return {"status": "ok", "service": name}

    return app
