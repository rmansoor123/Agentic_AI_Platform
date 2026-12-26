"""Provisioning: from an agent definition to a running agent. This part decides whether a definition may be applied."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated, Any

from common.auth import Claims, require_claims
from common.clients import Services
from common.errors import PlatformError
from common.service import create_app
from fastapi import Depends, FastAPI, Header
from pydantic import BaseModel, Field, model_validator
from schemas.definition import MAX_BYTES, Problem, check, json_schema, line_of, parse

from provisioning_service.validate import Catalog, references

services: Services


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    global services
    services = Services()
    yield
    await services.close()


app = create_app("provisioning-service", lifespan=lifespan)


def admin(claims: Annotated[Claims, Depends(require_claims)]) -> Claims:
    if "platform_admin" not in claims.roles or claims.actor:
        raise PlatformError("FORBIDDEN", "platform_admin role required")
    return claims


Admin = Annotated[Claims, Depends(admin)]
Auth = Annotated[str, Header()]


class DefinitionIn(BaseModel):
    """The YAML text, for errors with line numbers, or the parsed document."""

    text: str | None = Field(default=None, max_length=MAX_BYTES)
    definition: dict[str, Any] | None = None

    @model_validator(mode="after")
    def one(self) -> "DefinitionIn":
        if (self.text is None) == (self.definition is None):
            raise ValueError("send either text or definition")
        return self


class Verdict(BaseModel):
    valid: bool
    problems: list[Problem]
    policy_version: str | None = None  # empty when the document did not get as far as the safety rules


async def catalog(token: str) -> Catalog:
    """If any list is missing, there is no verdict: an unchecked definition must not look valid."""
    tools, prompts, collections, datasets, models = await asyncio.gather(
        *(
            services.call("GET", service, path, token)
            for service, path in (
                ("REGISTRY", "/v1/tools"),
                ("CONTEXT", "/v1/prompts"),
                ("KNOWLEDGE", "/v1/collections"),
                ("EVAL", "/v1/datasets"),
                ("MODEL", "/v1/catalog/models"),
            )
        )
    )
    return Catalog(
        tools={t["name"]: t["risk_tier"] for t in tools},
        prompts={p["prompt"] for p in prompts if p["status"] == "approved"},
        collections={c["name"] for c in collections},
        datasets={d["dataset"] for d in datasets},
        models=models,
    )


async def judge(definition: dict[str, Any], org_id: str, token: str) -> tuple[list[Problem], str | None]:
    """Shape first: the later checks read fields that the first one guarantees."""
    if problems := check(definition):
        return problems, None
    if definition["metadata"]["org_id"] != org_id:
        return [Problem(path="metadata.org_id", message="belongs to another organization")], None
    known = await catalog(token)
    body = {"definition": definition, "tool_tiers": known.tools}
    verdict = await services.call("POST", "POLICY", "/v1/definitions:check", token, body)
    refused = [Problem(path=v["path"], message=v["msg"], rule=v["rule"]) for v in verdict["violations"]]
    if verdict["allowed"] is not True and not refused:
        raise PlatformError("UNAVAILABLE", "the safety rules gave no clear answer")
    return refused + references(definition, known), verdict["policy_version"]


@app.post("/v1/definitions:validate")
async def validate(body: DefinitionIn, claims: Admin, authorization: Auth) -> Verdict:
    """Every problem at once, each with its place. Changes nothing."""
    lines: dict[str, int] = {}
    problems: list[Problem] = []
    definition, policy = body.definition, None
    if body.text is not None:
        definition, lines, problems = parse(body.text)
    if definition is not None and not problems:
        problems, policy = await judge(definition, claims.org_id, authorization.split(" ", 1)[1])
    if lines:
        problems = [p.model_copy(update={"line": p.line or line_of(p.path, lines)}) for p in problems]
    problems.sort(key=lambda p: (p.line or 0, p.path, p.message))
    return Verdict(valid=not problems, problems=problems, policy_version=policy)


@app.get("/v1/definitions/schema")
async def schema(_: Admin) -> dict[str, Any]:
    """The JSON Schema, so an editor can check a definition while it is written."""
    return json_schema()
