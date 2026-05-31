"""LangGraph Store for cross-session memory.

The Store provides persistent memory that transcends individual conversation
threads, enabling:
- User preferences that persist across sessions
- Learned entity information
- Cross-conversation context

Uses LangGraph's native InMemoryStore with optional persistence.

Example usage:
    # Store user preference
    await store.aput(
        ("users", user_id, "preferences"),
        "dark_mode",
        {"enabled": True}
    )

    # Retrieve later
    items = await store.asearch(("users", user_id, "preferences"))
    for item in items:
        print(item.key, item.value)

    # Semantic search (if embeddings configured)
    results = await store.asearch(
        ("knowledge", "facts"),
        query="billing policies",
        limit=5
    )
"""

from contextlib import AbstractContextManager
from typing import Any

import structlog

logger = structlog.get_logger()


class StoreError(Exception):
    """Store initialization or operation failed."""


# Module state
_state: dict[str, Any] = {"store": None, "context": None}


def resolve_store_backend(
    *,
    configured_backend: str,
    checkpointer_backend: str,
) -> str:
    """Resolve effective store backend from config.

    Empty ``configured_backend`` follows ``checkpointer_backend``.
    SQLite checkpointers map to memory (LangGraph Store has no sqlite backend).
    """
    backend = (configured_backend or "").strip().lower()
    if backend:
        if backend in {"memory", "postgres"}:
            return backend
        raise StoreError(f"Invalid cross-session store backend override: {backend}")

    follow_backend = (checkpointer_backend or "memory").strip().lower()
    if follow_backend == "sqlite":
        logger.info("store_backend_fallback", from_backend="sqlite", to_backend="memory")
        return "memory"
    if follow_backend not in {"memory", "postgres"}:
        logger.info(
            "store_backend_fallback",
            from_backend=follow_backend,
            to_backend="memory",
        )
        return "memory"
    return follow_backend


def init_store(backend: str = "memory") -> Any:
    """
    Initialize the Store based on backend configuration.

    Args:
        backend: Store backend type ("memory", "postgres")

    Returns:
        Configured Store instance
    """
    logger.info("initializing_store", backend=backend)

    if backend == "memory":
        _state["store"] = _init_memory_store()
        _state["context"] = None
    elif backend == "postgres":
        _state["store"] = _init_postgres_store()
    else:
        raise StoreError(f"Invalid store backend: {backend}")

    return _state["store"]


def get_store() -> Any:
    """
    Get the initialized Store.

    Returns:
        Store instance

    Raises:
        RuntimeError: If store not initialized
    """
    if _state["store"] is None:
        # Auto-initialize with memory backend
        logger.info("auto_initializing_store", backend="memory")
        return init_store("memory")
    return _state["store"]


def cleanup_store() -> None:
    """Clean up store resources."""
    ctx = _state.get("context")
    if isinstance(ctx, AbstractContextManager):
        try:
            ctx.__exit__(None, None, None)
        except Exception as exc:  # noqa: BLE001
            logger.warning("store_cleanup_error", error=str(exc)[:200])
    _state["store"] = None
    _state["context"] = None


def reset_store() -> None:
    """Reset store state (for testing)."""
    _state["store"] = None
    _state["context"] = None


# --- Backend implementations ---


def _init_memory_store() -> Any:
    """Initialize in-memory store."""
    try:
        from langgraph.store.memory import InMemoryStore
    except ImportError:
        # Fallback for older LangGraph versions
        logger.warning("memory_store_fallback", reason="import_failed")
        return _create_simple_store()

    logger.info("memory_store_ready")
    return InMemoryStore()


def _init_postgres_store() -> Any:
    """Initialize PostgreSQL-backed store."""
    try:
        from langgraph.store.postgres import PostgresStore

        from ..core.config import get_settings

        settings = get_settings()
        postgres_url = settings.checkpointer.postgres_url

        if not postgres_url:
            raise StoreError("CHECKPOINTER__POSTGRES_URL not configured for postgres store")

        ctx = PostgresStore.from_conn_string(postgres_url)
        store = ctx.__enter__()
        store.setup()
        _state["context"] = ctx
        logger.info("postgres_store_ready")
        return store

    except ImportError as e:
        raise StoreError("Install: pip install langgraph-store-postgres") from e
    except Exception as e:
        raise StoreError(f"Postgres store initialization failed: {e}") from e


class _SimpleStore:
    """
    Minimal store implementation for fallback.

    Provides basic put/get/search operations without
    full LangGraph Store features.
    """

    def __init__(self) -> None:
        self._data: dict[tuple[str, ...], dict[str, Any]] = {}

    def put(
        self,
        namespace: tuple[str, ...],
        key: str,
        value: dict[str, Any],
    ) -> None:
        """Store a value."""
        if namespace not in self._data:
            self._data[namespace] = {}
        self._data[namespace][key] = value

    def get(
        self,
        namespace: tuple[str, ...],
        key: str,
    ) -> dict[str, Any] | None:
        """Retrieve a value."""
        ns_data = self._data.get(namespace, {})
        return ns_data.get(key)

    def search(
        self,
        namespace: tuple[str, ...],
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """List values in namespace."""
        ns_data = self._data.get(namespace, {})
        items = [{"key": k, "value": v, "namespace": namespace} for k, v in ns_data.items()]
        return items[:limit]

    def delete(
        self,
        namespace: tuple[str, ...],
        key: str,
    ) -> None:
        """Delete a value."""
        ns_data = self._data.get(namespace, {})
        ns_data.pop(key, None)

    async def aput(
        self,
        namespace: tuple[str, ...],
        key: str,
        value: dict[str, Any],
    ) -> None:
        """Async store."""
        self.put(namespace, key, value)

    async def aget(
        self,
        namespace: tuple[str, ...],
        key: str,
    ) -> dict[str, Any] | None:
        """Async retrieve."""
        return self.get(namespace, key)

    async def asearch(
        self,
        namespace: tuple[str, ...],
        limit: int = 10,
    ) -> list[dict[str, Any]]:
        """Async search."""
        return self.search(namespace, limit)

    async def adelete(
        self,
        namespace: tuple[str, ...],
        key: str,
    ) -> None:
        """Async delete."""
        self.delete(namespace, key)


def _create_simple_store() -> _SimpleStore:
    """Create simple fallback store."""
    return _SimpleStore()
