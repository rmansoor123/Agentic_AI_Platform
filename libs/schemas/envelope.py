"""Common envelope, channel-gateway to agent-runtime (spec 6.1). Field names are binding."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class Actor(BaseModel):
    user_id: str
    roles: list[str]
    auth_strength: str


class Content(BaseModel):
    text: str
    attachments: list[dict[str, Any]] = []


class Accessibility(BaseModel):
    screen_reader: bool = False


class Capabilities(BaseModel):
    cards: bool = False
    confirmations: bool = False
    voice: bool = False
    markdown: bool = False


class Trigger(BaseModel):
    type: Literal["message", "event", "schedule"]
    topic: str | None = None
    name: str | None = None
    payload_ref: str | None = None
    data: dict[str, Any] = {}  # IDs and facts of the event, never message text


class Envelope(BaseModel):
    request_id: str
    session_id: str
    trace_id: str
    org_id: str = Field(min_length=1)
    subtenant_id: str | None = None
    channel: str
    actor: Actor
    content: Content
    locale: str = "en-US"
    accessibility: Accessibility = Accessibility()
    capabilities: Capabilities = Capabilities()
    target_agent: str
    trigger: Trigger
    received_at: datetime
