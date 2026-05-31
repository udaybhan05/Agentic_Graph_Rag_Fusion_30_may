"""Unit tests for observability.span_annotations — Phoenix annotation client fixes."""

from __future__ import annotations

import inspect

from retrieval_agent.observability.span_annotations import log_evaluation


def test_log_evaluation_accepts_span_id_kwarg() -> None:
    """log_evaluation must accept span_id as a keyword argument."""
    sig = inspect.signature(log_evaluation)
    assert "span_id" in sig.parameters, "log_evaluation must have a 'span_id' parameter"


def test_log_evaluation_no_trace_id_param() -> None:
    """log_evaluation must NOT have trace_id as a positional parameter."""
    sig = inspect.signature(log_evaluation)
    assert "trace_id" not in sig.parameters, (
        "log_evaluation must not have a 'trace_id' parameter; use 'span_id' instead"
    )


def test_log_evaluation_span_id_is_first_param() -> None:
    """span_id must be the first positional parameter."""
    sig = inspect.signature(log_evaluation)
    params = list(sig.parameters.keys())
    assert params[0] == "span_id", f"First param must be 'span_id', got '{params[0]}'"


def test_log_evaluation_returns_bool_on_no_client(monkeypatch) -> None:
    """log_evaluation returns False when Phoenix client is unavailable."""
    import retrieval_agent.observability.span_annotations as annotations_module

    monkeypatch.setattr(annotations_module, "get_phoenix_client", lambda: None)
    result = log_evaluation(span_id="test-span", name="relevance", score=0.9)
    assert result is False
