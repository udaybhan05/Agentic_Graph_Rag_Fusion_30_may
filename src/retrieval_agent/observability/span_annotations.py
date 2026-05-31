"""Phoenix span annotation utilities.

Wraps the Phoenix ``client.spans.*`` API for adding annotations
(human feedback, LLM-as-judge evaluations, scores) to traced spans.

Also exposes a thread-safe Phoenix client singleton via
``get_phoenix_client()`` for reuse by other modules (e.g.
``evaluation.result_logger``).
"""

from __future__ import annotations

import logging
import threading
from typing import Any, Literal

from .client import is_available
from .config import is_enabled

logger = logging.getLogger(__name__)

# Phoenix client singleton (thread-safe via _phoenix_lock)
_phoenix_client: Any = None
_phoenix_lock = threading.Lock()


def get_phoenix_client() -> Any:
    """Get or create Phoenix client singleton (thread-safe)."""
    global _phoenix_client

    if _phoenix_client is not None:
        return _phoenix_client

    if not is_available() or not is_enabled():
        return None

    with _phoenix_lock:
        if _phoenix_client is not None:  # double-check after acquiring lock
            return _phoenix_client

        try:
            from phoenix.client import Client

            from .config import get_config
            from .url_utils import strip_otlp_path

            config = get_config()
            endpoint = config.endpoint if config else "http://localhost:6006"
            endpoint = strip_otlp_path(endpoint)

            _phoenix_client = Client(base_url=endpoint)
            return _phoenix_client

        except ImportError:
            logger.warning("Phoenix client not available")
            return None
        except Exception:
            logger.exception("Failed to create Phoenix client")
            return None


def add_annotation(
    span_id: str,
    name: str,
    label: str | None = None,
    score: float | None = None,
    explanation: str | None = None,
    annotator_kind: Literal["HUMAN", "LLM"] = "HUMAN",
    metadata: dict[str, Any] | None = None,
) -> bool:
    """Add an annotation to a span.

    Use after capturing span_id via capture_span_context().

    Args:
        span_id: The span ID to annotate
        name: Annotation category name (e.g., "user-feedback", "quality")
        label: Categorical label (e.g., "thumbs_up", "correct")
        score: Numeric score (e.g., 0.95, 5)
        explanation: Human-readable explanation
        annotator_kind: Who created this annotation
        metadata: Additional key-value data

    Returns:
        True if annotation was added successfully

    Example:
        >>> with capture_span_context() as capture:
        ...     result = await graph.ainvoke(state)
        ...     span_id = capture.get_last_span_id()
        ...
        >>> # Later, add user feedback
        >>> add_annotation(
        ...     span_id=span_id,
        ...     name="user-feedback",
        ...     label="thumbs_up",
        ...     explanation="User marked response as helpful",
        ... )
    """
    client = get_phoenix_client()
    if client is None:
        logger.debug("Phoenix client not available, skipping annotation")
        return False

    try:
        client.spans.add_span_annotation(
            span_id=span_id,
            annotation_name=name,
            annotator_kind=annotator_kind,
            label=label,
            score=score,
            explanation=explanation,
            metadata=metadata,
        )
        logger.debug("Added annotation '%s' to span %s", name, span_id)
        return True
    except Exception:
        logger.exception("Failed to add annotation to span %s", span_id)
        return False


def add_evaluation(
    span_id: str,
    name: str,
    score: float,
    label: str | None = None,
    explanation: str | None = None,
) -> bool:
    """Add an LLM evaluation to a span.

    Convenience wrapper for LLM-as-judge evaluations.

    Args:
        span_id: The span ID to evaluate
        name: Evaluation metric name (e.g., "relevance", "correctness")
        score: Numeric score (0.0 to 1.0 recommended)
        label: Optional categorical label
        explanation: LLM's reasoning for the score

    Returns:
        True if evaluation was added successfully

    Example:
        >>> # After running LLM-as-judge
        >>> add_evaluation(
        ...     span_id=span_id,
        ...     name="relevance",
        ...     score=0.85,
        ...     label="relevant",
        ...     explanation="Response addresses the user's question directly",
        ... )
    """
    return add_annotation(
        span_id=span_id,
        name=name,
        label=label,
        score=score,
        explanation=explanation,
        annotator_kind="LLM",
    )


def add_score(
    name: str,
    value: float | str | bool,
    *,
    span_id: str | None = None,
    comment: str | None = None,
    data_type: Literal["NUMERIC", "CATEGORICAL", "BOOLEAN"] | None = None,
) -> bool:
    """Add a score/metric (simplified interface).

    If span_id is not provided, this is a no-op (use capture_span_context).

    Args:
        name: Score name (e.g., "quality", "latency")
        value: Score value
        span_id: Span to attach score to
        comment: Optional explanation
        data_type: Value type hint

    Returns:
        True if score was added successfully
    """
    if span_id is None:
        logger.debug("No span_id provided for score '%s', skipping", name)
        return False

    # Convert value to appropriate format
    if isinstance(value, bool):
        label = "true" if value else "false"
        score = 1.0 if value else 0.0
    elif isinstance(value, str):
        label = value
        score = None
    else:
        label = None
        score = float(value)

    return add_annotation(
        span_id=span_id,
        name=name,
        label=label,
        score=score,
        explanation=comment,
        annotator_kind="HUMAN",
    )


def log_evaluation(
    span_id: str,
    name: str,
    score: float,
    label: str | None = None,
    explanation: str | None = None,
) -> bool:
    """Log an evaluation to a span.

    Convenience alias for add_evaluation() using span_id parameter naming.
    """
    return add_evaluation(
        span_id=span_id,
        name=name,
        score=score,
        label=label,
        explanation=explanation,
    )


def get_annotations(span_id: str, project_name: str = "retrieval-agent") -> list[Any]:
    """Get all annotations for a span.

    Args:
        span_id: The span ID to query.
        project_name: Phoenix project identifier (default: ``retrieval-agent``).

    Returns:
        List of annotation dicts returned by the Phoenix client.
    """
    client = get_phoenix_client()
    if client is None:
        return []

    try:
        return list(
            client.spans.get_span_annotations(
                span_ids=[span_id],
                project_identifier=project_name,
            )
        )
    except Exception:
        logger.exception("Failed to get annotations for span %s", span_id)
        return []
