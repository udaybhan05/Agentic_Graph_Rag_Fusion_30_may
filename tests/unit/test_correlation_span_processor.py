"""Unit tests for CorrelationIdSpanProcessor.

Verifies that the correlation_id ContextVar is propagated as an OTEL span
attribute at span creation time, so auto-instrumented spans (LangChain,
LiteLLM, HTTPX) become searchable in Phoenix by the same id used in
structlog output.
"""

from __future__ import annotations

import pytest
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from retrieval_agent.core.correlation import set_correlation_id
from retrieval_agent.observability.correlation_processor import (
    CORRELATION_SPAN_ATTRIBUTE,
    CorrelationIdSpanProcessor,
)


@pytest.fixture
def exporter_and_tracer() -> tuple[InMemorySpanExporter, TracerProvider]:
    """TracerProvider with our enrichment processor + an in-memory exporter."""
    exporter = InMemorySpanExporter()
    provider = TracerProvider(resource=Resource.create({"service.name": "test"}))
    provider.add_span_processor(CorrelationIdSpanProcessor())
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    return exporter, provider


class TestCorrelationIdAttachment:
    """Happy paths: correlation_id should reach exported spans."""

    def test_sets_correlation_id_when_bound(
        self, exporter_and_tracer: tuple[InMemorySpanExporter, TracerProvider]
    ) -> None:
        exporter, provider = exporter_and_tracer
        tracer = provider.get_tracer("test")

        set_correlation_id("cid-abc-123")
        with tracer.start_as_current_span("unit-test-span"):
            pass

        spans = exporter.get_finished_spans()
        assert len(spans) == 1
        assert spans[0].attributes is not None
        assert spans[0].attributes[CORRELATION_SPAN_ATTRIBUTE] == "cid-abc-123"

    def test_applies_to_nested_spans(
        self, exporter_and_tracer: tuple[InMemorySpanExporter, TracerProvider]
    ) -> None:
        """Auto-instrumented child spans (the real use case) must also get the id."""
        exporter, provider = exporter_and_tracer
        tracer = provider.get_tracer("test")

        set_correlation_id("cid-parent-child")
        with tracer.start_as_current_span("parent"):
            with tracer.start_as_current_span("child"):
                pass

        spans = exporter.get_finished_spans()
        assert len(spans) == 2
        for span in spans:
            assert span.attributes is not None
            assert span.attributes[CORRELATION_SPAN_ATTRIBUTE] == "cid-parent-child"


class TestCorrelationIdSkipped:
    """Guardrails: sentinel / unset / blank values must not pollute spans."""

    def test_skips_when_unbound_sentinel(
        self, exporter_and_tracer: tuple[InMemorySpanExporter, TracerProvider]
    ) -> None:
        """get_correlation_id() returns "unknown" when unset — we should skip it."""
        exporter, provider = exporter_and_tracer
        tracer = provider.get_tracer("test")

        # Explicit "" -> get_correlation_id() falls back to "unknown".
        set_correlation_id("")
        with tracer.start_as_current_span("unknown-span"):
            pass

        spans = exporter.get_finished_spans()
        assert len(spans) == 1
        attrs = spans[0].attributes or {}
        assert CORRELATION_SPAN_ATTRIBUTE not in attrs

    def test_skips_literal_unknown_string(
        self, exporter_and_tracer: tuple[InMemorySpanExporter, TracerProvider]
    ) -> None:
        """A literal "unknown" must be treated the same as unset."""
        exporter, provider = exporter_and_tracer
        tracer = provider.get_tracer("test")

        set_correlation_id("unknown")
        with tracer.start_as_current_span("literal-unknown"):
            pass

        spans = exporter.get_finished_spans()
        assert len(spans) == 1
        attrs = spans[0].attributes or {}
        assert CORRELATION_SPAN_ATTRIBUTE not in attrs


class TestProcessorLifecycle:
    """The processor must be a well-behaved SpanProcessor."""

    def test_on_end_is_noop(self) -> None:
        processor = CorrelationIdSpanProcessor()
        # A minimal stand-in — on_end should not touch it at all.
        assert processor.on_end(object()) is None  # type: ignore[arg-type]

    def test_shutdown_and_flush_are_noop(self) -> None:
        processor = CorrelationIdSpanProcessor()
        assert processor.shutdown() is None
        assert processor.force_flush() is True
        assert processor.force_flush(timeout_millis=500) is True

    def test_swallows_contextvar_errors(
        self,
        exporter_and_tracer: tuple[InMemorySpanExporter, TracerProvider],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """If get_correlation_id blows up, the span must still be created."""
        exporter, provider = exporter_and_tracer
        tracer = provider.get_tracer("test")

        def _boom() -> str:
            raise RuntimeError("contextvar is very broken")

        monkeypatch.setattr(
            "retrieval_agent.observability.correlation_processor.get_correlation_id",
            _boom,
        )

        with tracer.start_as_current_span("resilient-span"):
            pass

        spans = exporter.get_finished_spans()
        assert len(spans) == 1
        attrs = spans[0].attributes or {}
        assert CORRELATION_SPAN_ATTRIBUTE not in attrs
