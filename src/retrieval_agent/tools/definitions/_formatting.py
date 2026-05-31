"""Shared formatting primitives for tool output metadata enrichment.

Vector and graph formatters both need confidence tag formatting.
This module provides the shared building blocks without coupling
the source-specific formatters to each other.
"""

from __future__ import annotations

from ...core.types import RetrievalResult


def format_confidence_tag(result: RetrievalResult) -> str | None:
    """Format confidence score as a display tag, or None if absent."""
    cs = result.confidence_score
    if cs is None:
        return None
    return f"Confidence: {cs:.2f}"


def format_metadata_line(tags: list[str]) -> str:
    """Join metadata tags into a single pipe-delimited indented line.

    Returns empty string when no tags are available, ensuring zero
    visual overhead when metadata is absent.
    """
    if not tags:
        return ""
    return "    " + " | ".join(tags)
