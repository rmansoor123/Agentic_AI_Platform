from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from telemetry.redaction import redact
from telemetry.setup import RedactingExporter


def test_redacts_pii_and_keeps_ordinary_numbers():
    text = redact("ssn 123-45-6789 card 4111 1111 1111 1111 acct 000123456789 total 4900 on 2026-12-25")
    assert text == "ssn [SSN] card [CARD] acct [ACCOUNT] total 4900 on 2026-12-25"


def test_nothing_is_exported_unredacted():
    memory = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(RedactingExporter(memory)))
    try:
        with provider.get_tracer("t").start_as_current_span("acct 000123456789") as s:
            s.set_attributes({"input": "000123456789", "list": ["123-45-6789"], "n": 3})
            raise ValueError("bad account 000123456789")
    except ValueError:
        pass
    exported = memory.get_finished_spans()[0].to_json()
    assert "000123456789" not in exported and "123-45-6789" not in exported
    assert '"n": 3' in exported
