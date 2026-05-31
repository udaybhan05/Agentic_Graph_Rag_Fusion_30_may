"""Checkpointer for conversation persistence.

Backends:
- memory: Fast, lost on restart (default for native dev)
- sqlite: Persistent to file
- postgres: Persistent, multi-node (default for Docker)

Config via env vars: CHECKPOINTER__BACKEND, CHECKPOINTER__POSTGRES_URL,
CHECKPOINTER__SQLITE_PATH
"""

import asyncio
from typing import Any

import structlog

from ..core.config import get_settings

logger = structlog.get_logger()


class CheckpointerError(Exception):
    """Checkpointer initialization failed."""


# Module state
_state: dict[str, Any] = {"checkpointer": None, "context": None}


async def init_checkpointer() -> Any:
    """Initialize checkpointer from settings. Fails fast on error."""
    settings = get_settings()
    cfg = settings.checkpointer

    # Use getattr to avoid Pylint FieldInfo false positives
    backend = getattr(cfg, "backend", "memory")
    sqlite_path = getattr(cfg, "sqlite_path", "conversations.db")
    postgres_url = getattr(cfg, "postgres_url", "")

    logger.info("initializing_checkpointer", backend=backend)

    if backend == "memory":
        _state["checkpointer"] = _init_memory()

    elif backend == "sqlite":
        _state["checkpointer"] = _init_sqlite(sqlite_path)

    elif backend == "postgres":
        if not postgres_url:
            raise CheckpointerError(
                "CHECKPOINTER__BACKEND=postgres but CHECKPOINTER__POSTGRES_URL not set"
            )
        await _init_postgres(postgres_url)

    else:
        raise CheckpointerError(f"Invalid CHECKPOINTER__BACKEND: {backend}")

    return _state["checkpointer"]


async def cleanup_checkpointer() -> None:
    """Clean up resources (call during shutdown)."""
    if _state["context"]:
        try:
            await _state["context"].__aexit__(None, None, None)
        except Exception as e:
            logger.warning("checkpointer_cleanup_error", error=str(e))
    _state["checkpointer"] = None
    _state["context"] = None


def get_checkpointer() -> Any:
    """Get initialized checkpointer. Raises if not initialized."""
    if _state["checkpointer"] is None:
        raise RuntimeError("Checkpointer not initialized")
    return _state["checkpointer"]


def create_thread_config(thread_id: str) -> dict[str, Any]:
    """Create config for graph.ainvoke() with thread ID."""
    return {"configurable": {"thread_id": thread_id}}


def reset_checkpointer() -> None:
    """Reset state. Useful for testing."""
    _state["checkpointer"] = None
    _state["context"] = None


# --- Backend initializers ---


def _init_memory() -> Any:
    from langgraph.checkpoint.memory import MemorySaver

    logger.info("memory_checkpointer_ready")
    return MemorySaver()


def _init_sqlite(path: str) -> Any:
    try:
        from langgraph.checkpoint.sqlite import SqliteSaver
    except ImportError as e:
        raise CheckpointerError("Install: pip install langgraph-checkpoint-sqlite") from e

    logger.info("sqlite_checkpointer_ready", path=path)
    return SqliteSaver.from_conn_string(path)


def _sync_postgres_setup(url: str) -> None:
    """Run synchronous Postgres table setup in a thread to avoid blocking the event loop."""
    import psycopg
    from langgraph.checkpoint.postgres import PostgresSaver

    conn = psycopg.connect(url, autocommit=True)
    PostgresSaver(conn).setup()
    conn.close()


async def _init_postgres(url: str) -> None:
    try:
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    except ImportError as e:
        raise CheckpointerError(
            "Install: pip install langgraph-checkpoint-postgres psycopg[binary]"
        ) from e

    # Setup tables in a thread (sync psycopg.connect blocks the event loop)
    try:
        await asyncio.to_thread(_sync_postgres_setup, url)
    except ImportError as e:
        raise CheckpointerError(
            "Install: pip install langgraph-checkpoint-postgres psycopg[binary]"
        ) from e
    except Exception as e:
        raise CheckpointerError(f"PostgreSQL setup failed: {e}") from e

    # Create async checkpointer
    try:
        _state["context"] = AsyncPostgresSaver.from_conn_string(url)
        _state["checkpointer"] = await _state["context"].__aenter__()
        safe_url = url.split("@")[-1] if "@" in url else "***"
        logger.info("postgres_checkpointer_ready", connection=safe_url)
    except Exception as e:
        raise CheckpointerError(f"PostgreSQL connection failed: {e}") from e
