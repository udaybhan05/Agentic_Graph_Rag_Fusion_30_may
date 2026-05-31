"""Correlation ID propagation for distributed request tracing.

Provides an async-safe ContextVar to carry the inbound X-Correlation-ID
through the entire request lifecycle and into outbound HTTP calls.

Pattern mirrors AKB's ``core/correlation.py`` for consistency.
"""

from contextvars import ContextVar

CORRELATION_HEADER = "X-Correlation-ID"

_correlation_id: ContextVar[str] = ContextVar("correlation_id", default="")


def get_correlation_id() -> str:
    """Return the current correlation ID, or ``"unknown"`` if unset.

    Safe to call from any async context.  Background tasks without
    an inbound request will get ``"unknown"``, which still satisfies
    AKB's header-presence check (it only rejects *absent* headers).
    """
    return _correlation_id.get() or "unknown"


def set_correlation_id(value: str) -> None:
    """Bind a correlation ID to the current async task."""
    _correlation_id.set(value)
