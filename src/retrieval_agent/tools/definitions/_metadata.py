"""Shared helpers for extracting metadata from retrieval results.

Provides document title extraction (existing) and vector/chunk metadata
tag building (allowlist-driven, extensible without formatter changes).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

_DOCUMENT_TITLE_METADATA_KEYS = (
    "document_title",
    "title",
    "document_name",
    "document_filename",
    "original_filename",
    "filename",
    "file_name",
    "source_filename",
    "name",
    "file_path",
    "source_path",
    "path",
)

_NESTED_DOCUMENT_METADATA_KEYS = (
    "document",
    "document_metadata",
    "source_document",
    "file",
)

_DOCUMENT_ID_METADATA_KEYS = (
    "document_id",
    "documentId",
)

_MAX_TITLE_RECURSION_DEPTH = 3

_VALID_DOCUMENT_ID_RE = re.compile(r"^[a-zA-Z0-9_\-]+$")


def _normalize_document_title(value: object) -> str | None:
    """Normalize a potential document title/filename value."""
    if not isinstance(value, str):
        return None

    text = " ".join(value.strip().split())
    if not text:
        return None

    path_like = text.replace("\\", "/")
    should_use_path_leaf = (
        path_like.startswith("/")
        or "://" in path_like
        or "\\" in value
        or path_like.count("/") >= 2
        or ("/" in path_like and " " not in path_like and "." in path_like.rsplit("/", 1)[-1])
    )
    if should_use_path_leaf and "/" in path_like:
        text = path_like.rsplit("/", 1)[-1]

    text = text.split("?", 1)[0].split("#", 1)[0]

    if "." in text:
        stem, ext = text.rsplit(".", 1)
        if stem and 1 <= len(ext) <= 8 and ext.isalnum():
            text = stem

    text = " ".join(text.strip().split())
    return text or None


def extract_document_title(
    metadata: dict[str, Any],
    *,
    _depth: int = 0,
) -> str | None:
    """Best-effort extraction of a human-readable document title.

    Searches top-level keys first, then recurses into known nested
    metadata containers up to ``_MAX_TITLE_RECURSION_DEPTH`` levels.
    """
    for key in _DOCUMENT_TITLE_METADATA_KEYS:
        title = _normalize_document_title(metadata.get(key))
        if title:
            return title

    if _depth >= _MAX_TITLE_RECURSION_DEPTH:
        return None

    for nested_key in _NESTED_DOCUMENT_METADATA_KEYS:
        nested = metadata.get(nested_key)
        if isinstance(nested, dict):
            title = extract_document_title(nested, _depth=_depth + 1)
            if title:
                return title

    return None


def extract_document_id(metadata: dict[str, Any]) -> str | None:
    """Extract an AKB document id from retrieval metadata."""
    for key in _DOCUMENT_ID_METADATA_KEYS:
        value = metadata.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def validate_document_id(document_id: str) -> bool:
    """Return True if *document_id* is safe for use in URL paths."""
    return bool(_VALID_DOCUMENT_ID_RE.match(document_id))


# ---------------------------------------------------------------------------
# Vector/chunk metadata tags — allowlist-driven, extensible
# ---------------------------------------------------------------------------

_MAX_DATE_REFS = 5


def _skip_empty_string(value: Any) -> str | None:
    """Return None for empty strings (``valid_to`` is often ``""`` in AKB)."""
    s = str(value).strip()
    return s if s else None


def _format_date_refs(value: Any) -> str | None:
    """Format ``date_references`` list compactly."""
    if not isinstance(value, list) or not value:
        return None
    return ", ".join(str(d) for d in value[:_MAX_DATE_REFS])


# (metadata_key, display_label, optional_value_formatter)
# Adding a new field = appending one tuple entry.  No formatter changes.
_VECTOR_METADATA_ALLOWLIST: tuple[tuple[str, str, Callable[..., str | None] | None], ...] = (
    ("page_number", "Page", None),
    ("section_heading", "Section", None),
    ("document_category", "Category", None),
    ("primary_element_type", "ElementType", None),
    ("valid_from", "ValidFrom", _skip_empty_string),
    ("valid_to", "ValidTo", _skip_empty_string),
    ("date_references", "DateRefs", _format_date_refs),
)


def extract_vector_metadata_tags(metadata: dict[str, Any]) -> list[str]:
    """Build display tags from available chunk-level metadata fields.

    Iterates ``_VECTOR_METADATA_ALLOWLIST`` and emits ``"Label: value"``
    for each present, non-empty field.  Returns an empty list when nothing
    is populated — callers should check before formatting.
    """
    tags: list[str] = []
    for key, label, formatter in _VECTOR_METADATA_ALLOWLIST:
        raw = metadata.get(key)
        if raw is None:
            continue
        if formatter is not None:
            value = formatter(raw)
            if value is None:
                continue
        else:
            value = str(raw).strip()
            if not value:
                continue
        tags.append(f"{label}: {value}")
    return tags
