"""Problem Details (RFC 9457) with stable error codes."""

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

STATUS = {
    "UNAUTHENTICATED": 401,
    "FORBIDDEN": 403,
    "POLICY_DENIED": 403,
    "STEP_UP_REQUIRED": 403,
    "NOT_FOUND": 404,
    "IDEMPOTENCY_CONFLICT": 409,
    "TENANT_REQUIRED": 400,
    "INVALID_REQUEST": 422,
    "BUDGET_EXCEEDED": 402,
    "RATE_LIMITED": 429,
    "UPSTREAM_ERROR": 502,
    "UNAVAILABLE": 503,
}


class PlatformError(Exception):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code, self.detail, self.status = code, detail, STATUS[code]


def problem(code: str, detail: str) -> JSONResponse:
    return JSONResponse(
        {
            "type": f"urn:agent-platform:error:{code.lower()}",
            "title": code.replace("_", " ").capitalize(),
            "status": STATUS[code],
            "code": code,
            "detail": detail,
        },
        status_code=STATUS[code],
        media_type="application/problem+json",
    )


def install(app: FastAPI) -> None:
    @app.exception_handler(PlatformError)
    async def _platform(_: Request, exc: PlatformError) -> JSONResponse:
        return problem(exc.code, exc.detail)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        # Field paths only: echoing the submitted values could leak PII.
        fields = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
        return problem("INVALID_REQUEST", fields)
