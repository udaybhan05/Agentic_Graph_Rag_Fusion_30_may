"""Centralized structlog configuration for local and Kubernetes runtimes.

Goals:
- Emit structured JSON logs in production/K8s-friendly mode.
- Include uppercase ``severity`` for better cloud log ingestion.
- Keep concise console logs for local development.
- Ensure idempotent setup across imports and worker processes.
"""

from __future__ import annotations

import logging
import os
import sys

import structlog

_LOGGING_CONFIGURED = False


def _normalize_level(level: str) -> int:
    """Map level name to stdlib logging int with INFO fallback."""
    return getattr(logging, level.upper(), logging.INFO)


def _add_severity(
    _: structlog.typing.WrappedLogger,
    __: str,
    event_dict: structlog.typing.EventDict,
) -> structlog.typing.EventDict:
    """Add cloud-friendly uppercase severity derived from level."""
    level = str(event_dict.get("level", "info")).upper()
    event_dict["severity"] = level
    return event_dict


def _normalize_message_key(
    _: structlog.typing.WrappedLogger,
    __: str,
    event_dict: structlog.typing.EventDict,
) -> structlog.typing.EventDict:
    """Standardize on ``message`` key for all rendered logs."""
    event_value = event_dict.pop("event", None)
    if event_value is not None and "message" not in event_dict:
        event_dict["message"] = event_value
    return event_dict


def _drop_level_for_json(
    _: structlog.typing.WrappedLogger,
    __: str,
    event_dict: structlog.typing.EventDict,
) -> structlog.typing.EventDict:
    """Remove redundant lower-case ``level`` in JSON logs.

    We keep uppercase ``severity`` as the canonical level for cloud log ingestion.
    """
    event_dict.pop("level", None)
    return event_dict


def _set_library_log_levels(level_num: int) -> None:
    """Reduce noisy third-party logs while preserving warnings/errors."""
    warning_floor = max(level_num, logging.WARNING)
    logging.getLogger("LiteLLM").setLevel(warning_floor)
    logging.getLogger("litellm").setLevel(warning_floor)
    logging.getLogger("httpx").setLevel(warning_floor)
    logging.getLogger("httpcore").setLevel(warning_floor)

    # Ensure uvicorn logs route through the root JSON formatter.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uv_logger = logging.getLogger(name)
        uv_logger.handlers.clear()
        uv_logger.propagate = True


def configure_logging_from_env() -> None:
    """Configure logging using env vars without requiring settings load.

    This avoids pre-config startup logs emitted before structlog is initialized.
    """
    level = os.getenv("LOGGING__LEVEL", "INFO")
    fmt = os.getenv("LOGGING__FORMAT", "console")
    configure_logging(level=level, fmt=fmt)


def configure_logging(level: str = "INFO", fmt: str = "console") -> None:
    """Configure stdlib logging + structlog processors.

    Args:
        level: Log level name (e.g., INFO, DEBUG).
        fmt: Output format, either ``json`` or ``console``.
    """
    global _LOGGING_CONFIGURED
    if _LOGGING_CONFIGURED:
        return

    level_num = _normalize_level(level)
    is_json = fmt == "json"

    timestamper = structlog.processors.TimeStamper(fmt="iso", key="timestamp")
    shared_processors: list[structlog.typing.Processor] = [
        structlog.contextvars.merge_contextvars,
        timestamper,
        structlog.processors.add_log_level,
        _add_severity,
        _normalize_message_key,
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]
    if is_json:
        shared_processors.append(_drop_level_for_json)

    if is_json:
        renderer: structlog.typing.Processor = structlog.processors.JSONRenderer()
    else:
        renderer = structlog.dev.ConsoleRenderer()

    formatter = structlog.stdlib.ProcessorFormatter(
        processor=renderer,
        foreign_pre_chain=[
            timestamper,
            structlog.stdlib.add_log_level,
            _add_severity,
            _normalize_message_key,
            *([_drop_level_for_json] if is_json else []),
        ],
    )
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level_num)
    logging.captureWarnings(True)
    logging.getLogger("py.warnings").setLevel(logging.WARNING)

    structlog.configure(
        processors=[
            *shared_processors,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level_num),
        logger_factory=structlog.stdlib.LoggerFactory(),
        cache_logger_on_first_use=True,
    )

    _set_library_log_levels(level_num)

    _LOGGING_CONFIGURED = True
