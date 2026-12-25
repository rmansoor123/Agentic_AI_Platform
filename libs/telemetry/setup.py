"""OpenTelemetry setup and GenAI span helper."""

import os
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any

from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry.context import attach, detach
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.propagate import extract
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import Event, ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult
from ulid import ULID

from telemetry.redaction import redact, redact_value


def _clean(attributes: Any) -> dict[str, Any]:
    return {k: redact_value(v) for k, v in (attributes or {}).items()}


class RedactingExporter(SpanExporter):
    """Wraps the real exporter, so nothing is exported unredacted."""

    def __init__(self, inner: SpanExporter) -> None:
        self._inner = inner

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        return self._inner.export([self._redact(s) for s in spans])

    def shutdown(self) -> None:
        self._inner.shutdown()

    @staticmethod
    def _redact(s: ReadableSpan) -> ReadableSpan:
        return ReadableSpan(
            name=redact(s.name),
            context=s.context,
            parent=s.parent,
            resource=s.resource,
            attributes=_clean(s.attributes),
            links=s.links,
            kind=s.kind,
            events=[Event(e.name, _clean(e.attributes), e.timestamp) for e in s.events],
            status=trace.Status(s.status.status_code, redact(s.status.description or "") or None),
            start_time=s.start_time,
            end_time=s.end_time,
            instrumentation_scope=s.instrumentation_scope,
        )


def instrument(app: FastAPI, service: str) -> None:
    if os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT"):
        provider = TracerProvider(resource=Resource.create({"service.name": service}))
        provider.add_span_processor(BatchSpanProcessor(RedactingExporter(OTLPSpanExporter())))
        trace.set_tracer_provider(provider)
        HTTPXClientInstrumentor().instrument()
    FastAPIInstrumentor.instrument_app(app, excluded_urls="healthz", exclude_spans=["send", "receive"])


@contextmanager
def remote_trace(headers: Mapping[str, str]) -> Iterator[None]:
    """Continue the caller's trace where a library runs handlers outside the request context."""
    token = attach(extract(headers))
    try:
        yield
    finally:
        detach(token)


@contextmanager
def request_trace(trace_id: str) -> Iterator[None]:
    """Join the trace named by a trc_ id. A ULID is 128 bits, so it is used as the OpenTelemetry trace ID.

    A run and its later resume share one trace this way.
    """
    raw = int(ULID.from_str(trace_id.removeprefix("trc_")))
    parent = trace.SpanContext(raw, (raw & (2**64 - 1)) or 1, is_remote=True, trace_flags=trace.TraceFlags(1))
    token = attach(trace.set_span_in_context(trace.NonRecordingSpan(parent)))
    try:
        yield
    finally:
        detach(token)


@contextmanager
def span(operation: str, name: str, **attributes: Any) -> Iterator[trace.Span]:
    """GenAI semantic-convention span: operation is chat, execute_tool, invoke_agent, ..."""
    attrs = {k: v for k, v in attributes.items() if v is not None}
    with trace.get_tracer("agent-platform").start_as_current_span(f"{operation} {name}") as s:
        s.set_attributes({"gen_ai.operation.name": operation, **attrs})
        yield s
