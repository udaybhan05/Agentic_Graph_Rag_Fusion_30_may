"""Shared URL normalization utilities for Phoenix/OTLP endpoints."""

from __future__ import annotations


def strip_otlp_path(url: str) -> str:
    """Strip the /v1/traces suffix from an OTLP endpoint URL.

    Returns the base URL suitable for the Phoenix HTTP client (``Client(base_url=...)``)
    while leaving all other URLs unchanged.

    Args:
        url: An OTLP collector endpoint or any URL string.

    Returns:
        The input URL with a trailing ``/v1/traces`` segment removed, if present.
        All other URLs are returned unmodified.

    Examples:
        >>> strip_otlp_path("http://localhost:6006/v1/traces")
        'http://localhost:6006'
        >>> strip_otlp_path("http://localhost:6006")
        'http://localhost:6006'
        >>> strip_otlp_path("")
        ''
    """
    if not url:
        return url
    suffix = "/v1/traces"
    if url.endswith(suffix):
        return url[: -len(suffix)]
    return url
