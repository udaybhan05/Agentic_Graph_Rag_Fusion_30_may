"""In-memory cache for AKB instance metadata.

Fetches and stores static and dynamic metadata from AKB instances so
tools can access categories, KG schemas, and relational schemas without
per-request HTTP calls.

**Lifecycle:**

1. ``initialize()`` is called once at startup from ``server.py`` lifespan.
2. Static data is fetched once and never refreshed (until restart).
3. Dynamic data (live Neo4j metadata) is refreshed on a configurable
   timer via ``run_dynamic_refresh_loop()``.
4. ``shutdown()`` cancels the background refresh task.

**Access pattern:**

Tools and nodes access the store via the module-level singleton::

    from retrieval_agent.core.instance_metadata import get_metadata_store
    store = get_metadata_store()
    categories = store.get_categories("http://akb:8000")

The store is keyed by ``base_url`` (the same URL used by domain tools).
Multiple domain tools sharing the same ``base_url`` share one metadata
entry — no duplicate fetches.
"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import Any

import structlog

logger = structlog.get_logger()
_HTTP_STATUS_RE = re.compile(r"^HTTP\s+(?P<code>\d{3})\s*:")


# ---------------------------------------------------------------------------
# Data models
# ---------------------------------------------------------------------------


@dataclass
class StaticData:
    """Metadata that does not change between AKB restarts.

    Loaded once at startup; never refreshed until the agent restarts.
    Populated from ``GET /api/v1/schema/static`` (unified endpoint)
    and ``GET /api/v1/documents/categories`` (categories).
    """

    categories: list[str] = field(default_factory=list)
    relational: dict[str, Any] = field(default_factory=dict)
    graph: dict[str, Any] = field(default_factory=dict)
    vector: dict[str, Any] = field(default_factory=dict)
    strategy: str = ""
    loaded_at: float = 0.0


@dataclass
class DynamicData:
    """Metadata that can change when documents are ingested.

    Refreshed periodically (default every 15 min).
    Populated from ``GET /api/v1/schema/dynamic``.
    """

    graph: dict[str, Any] = field(default_factory=dict)
    vector: dict[str, Any] = field(default_factory=dict)
    last_refreshed_at: float = 0.0


@dataclass
class InstanceEntry:
    """Complete metadata for a single AKB instance."""

    base_url: str
    static: StaticData = field(default_factory=StaticData)
    dynamic: DynamicData = field(default_factory=DynamicData)


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------


class InstanceMetadataStore:
    """Thread-safe, async-compatible in-memory store for AKB metadata.

    Keyed by ``base_url`` so domain tools that share an AKB instance
    share a single metadata entry.  Deduplication happens automatically
    during ``initialize()``.
    """

    def __init__(self) -> None:
        self._entries: dict[str, InstanceEntry] = {}
        self._refresh_task: asyncio.Task[None] | None = None
        self._initialized = False
        self._dynamic_fetch_fail_once: set[str] = set()
        # URLs whose dynamic-schema endpoint does not exist (HTTP 404).
        # We log once, then permanently skip them in the refresh loop so
        # we don't spam thinky-proxy with calls we know will always 404.
        self._dynamic_fetch_unsupported: set[str] = set()

    # -- Initialization -----------------------------------------------------

    async def initialize(
        self,
        base_urls: list[str],
        *,
        fetch_timeout: float = 15.0,
        fail_on_error: bool = False,
    ) -> None:
        """Fetch static + dynamic metadata for each unique base_url.

        Args:
            base_urls: AKB base URLs from enabled domain tools (duplicates
                       are deduplicated automatically).
            fetch_timeout: Timeout in seconds for each instance fetch.
            fail_on_error: If ``True``, raise on any fetch failure.
        """
        unique_urls = list(dict.fromkeys(base_urls))

        if not unique_urls:
            logger.info("instance_metadata_no_urls", msg="No AKB base URLs configured")
            self._initialized = True
            return

        logger.info(
            "instance_metadata_initializing",
            instance_count=len(unique_urls),
            urls=[u[:60] for u in unique_urls],
        )

        results = await asyncio.gather(
            *(self._fetch_instance(url, timeout=fetch_timeout) for url in unique_urls),
            return_exceptions=True,
        )

        errors: list[str] = []
        for url, result in zip(unique_urls, results, strict=True):
            if isinstance(result, Exception):
                msg = f"Failed to fetch metadata from {url}: {result}"
                logger.error("instance_metadata_fetch_error", url=url, error=str(result))
                errors.append(msg)
            elif isinstance(result, InstanceEntry):
                self._entries[url] = result
                logger.info(
                    "instance_metadata_loaded",
                    url=url[:60],
                    categories=len(result.static.categories),
                    strategy=result.static.strategy,
                )

        self._initialized = True

        if errors and fail_on_error:
            raise RuntimeError(
                f"Instance metadata initialization failed for {len(errors)} instance(s):\n"
                + "\n".join(f"  - {e}" for e in errors)
            )

    async def _fetch_instance(
        self,
        base_url: str,
        *,
        timeout: float = 15.0,
    ) -> InstanceEntry:
        """Fetch all metadata for a single AKB instance."""
        from .http_client import KnowledgeBaseClient

        entry = InstanceEntry(base_url=base_url)

        async with KnowledgeBaseClient(base_url=base_url) as client:
            async with asyncio.timeout(timeout):
                static, dynamic_result = await asyncio.gather(
                    self._fetch_static(client),
                    self._fetch_dynamic(client),
                )

        dynamic, _ = dynamic_result
        entry.static = static
        if dynamic is not None:
            entry.dynamic = dynamic
        return entry

    async def _fetch_static(self, client: Any) -> StaticData:
        """Fetch static metadata from unified ``/api/v1/schema/static`` + categories."""
        from .types import is_success

        data = StaticData(loaded_at=time.time())
        base_url = getattr(client, "base_url", "")
        log_url = str(base_url)[:60]

        # Categories and static schema are decoupled: a schema endpoint
        # 404 (e.g. proxy mis-config) must not swallow the categories list.
        categories_result = await client.get_categories()
        if is_success(categories_result):
            raw: Any = categories_result.value
            data.categories = raw.get("categories", raw) if isinstance(raw, dict) else raw
        else:
            logger.warning(
                "instance_metadata_categories_fetch_failed",
                url=log_url,
                **self._dynamic_fetch_failure_context(categories_result.error),
            )

        schema_result = await client.get_static_schema()
        if is_success(schema_result):
            raw = schema_result.value
            if isinstance(raw, dict):
                data.relational = raw.get("relational", {})
                data.graph = raw.get("graph", {})
                data.vector = raw.get("vector", {})
                data.strategy = raw.get("strategy", "")
        else:
            # Warn (not debug) so proxy/auth drift like the "kg_schema" vs
            # "schema_metadata" regression is visible in startup logs.
            logger.warning(
                "instance_metadata_static_schema_fetch_failed",
                url=log_url,
                **self._dynamic_fetch_failure_context(schema_result.error),
            )

        # An empty graph schema silently degrades graph-search to a
        # "no schema provided" sentinel; surface it even when the HTTP
        # call itself "succeeded" with an unexpected payload shape.
        if not data.graph and not data.relational and not data.vector:
            logger.warning(
                "instance_metadata_static_schema_empty",
                url=log_url,
                msg=(
                    "Static schema loaded with no graph/relational/vector entries. "
                    "Graph and SQL tools will degrade until the upstream schema "
                    "endpoint returns a non-empty payload."
                ),
            )

        return data

    @staticmethod
    def _status_code_from_error(error: str) -> int | None:
        """Extract HTTP status code from ``HTTP <status>: ...`` errors."""
        match = _HTTP_STATUS_RE.match(error.strip())
        if match is None:
            return None
        return int(match.group("code"))

    @staticmethod
    def _failure_kind_from_error(error: str) -> str:
        """Map raw failure text to a low-cardinality failure kind."""
        lowered = error.lower()
        if lowered.startswith("http "):
            return "http_status"
        if lowered.startswith("request failed:"):
            return "request_error"
        return "unknown"

    def _dynamic_fetch_failure_context(self, error: str) -> dict[str, Any]:
        """Return structured diagnostics for dynamic metadata fetch failures."""
        context: dict[str, Any] = {
            "error": error[:500],
            "failure_kind": self._failure_kind_from_error(error),
        }
        status_code = self._status_code_from_error(error)
        if status_code is not None:
            context["status_code"] = status_code
            try:
                context["status_name"] = HTTPStatus(status_code).name
                context["status_phrase"] = HTTPStatus(status_code).phrase
            except ValueError:
                context["status_name"] = "UNKNOWN"
        if ": " in error:
            context["error_detail"] = error.split(": ", 1)[1][:300]
        return context

    async def _fetch_dynamic(
        self,
        client: Any,
    ) -> tuple[DynamicData | None, dict[str, Any] | None]:
        """Fetch dynamic metadata from ``/api/v1/schema/dynamic``.

        Returns:
            ``DynamicData`` on success, ``None`` on fetch failure
            so callers can preserve existing cached data.
        """
        from .types import is_success

        result = await client.get_dynamic_schema()
        if not is_success(result):
            return None, self._dynamic_fetch_failure_context(result.error)

        data = DynamicData(last_refreshed_at=time.time())
        raw: Any = result.value
        if isinstance(raw, dict):
            data.graph = raw.get("graph", {})
            data.vector = raw.get("vector", {})

        return data, None

    # -- Background refresh -------------------------------------------------

    async def run_dynamic_refresh_loop(self, interval_seconds: int = 900) -> None:
        """Background loop that refreshes dynamic metadata for all instances.

        Runs until cancelled.  Errors are logged but never propagated.
        """
        logger.info(
            "instance_metadata_refresh_started",
            interval_seconds=interval_seconds,
        )

        while True:
            await asyncio.sleep(interval_seconds)
            await self.refresh_all_dynamic()

    async def refresh_all_dynamic(self) -> None:
        """Refresh dynamic data for every cached instance."""
        if not self._entries:
            return

        logger.debug(
            "instance_metadata_refresh_tick",
            instance_count=len(self._entries),
        )

        results = await asyncio.gather(
            *(self._refresh_dynamic_for(url) for url in self._entries),
            return_exceptions=True,
        )

        for url, result in zip(self._entries, results, strict=True):
            if isinstance(result, Exception):
                logger.warning(
                    "instance_metadata_refresh_failed",
                    url=url[:60],
                    error=str(result),
                )

    async def _refresh_dynamic_for(self, base_url: str) -> None:
        """Refresh dynamic data for a single instance.

        Skips URLs whose ``/api/v1/schema/dynamic`` endpoint is known to
        return HTTP 404 (e.g. older AKB versions or proxies that do not
        expose the endpoint).  This keeps thinky-proxy logs clean and
        avoids wasting RPS on calls we know will fail.
        """
        if base_url in self._dynamic_fetch_unsupported:
            return

        from .http_client import KnowledgeBaseClient

        entry = self._entries.get(base_url)

        async with KnowledgeBaseClient(base_url=base_url) as client:
            dynamic, failure_context = await self._fetch_dynamic(client)

        if entry and dynamic is not None:
            entry.dynamic = dynamic
            logger.debug(
                "instance_metadata_dynamic_refreshed",
                url=base_url[:60],
            )
            return

        # Fetch failed — categorise and decide whether to keep retrying.
        failure_context = failure_context or {}
        if failure_context.get("status_code") == HTTPStatus.NOT_FOUND.value:
            # The endpoint simply does not exist on this AKB — disable
            # future refreshes for this URL.  Static metadata still works.
            self._dynamic_fetch_unsupported.add(base_url)
            logger.info(
                "instance_metadata_dynamic_endpoint_unavailable",
                url=base_url[:60],
                msg=(
                    "Dynamic-schema endpoint returned 404; disabling "
                    "future refresh attempts for this instance."
                ),
                **failure_context,
            )
            return

        # Other transient failures: warn once, then debug.
        if base_url not in self._dynamic_fetch_fail_once:
            logger.warning(
                "instance_metadata_dynamic_fetch_failed",
                url=base_url[:60],
                msg="Keeping previously cached dynamic data",
                **failure_context,
            )
            self._dynamic_fetch_fail_once.add(base_url)
        else:
            logger.debug(
                "instance_metadata_dynamic_fetch_failed_repeat",
                url=base_url[:60],
                msg="Keeping previously cached dynamic data",
                **failure_context,
            )

    # -- Shutdown -----------------------------------------------------------

    def start_refresh_task(self, interval_seconds: int = 900) -> None:
        """Start the background refresh loop as an asyncio task."""
        if self._refresh_task is not None:
            return

        self._refresh_task = asyncio.create_task(
            self.run_dynamic_refresh_loop(interval_seconds),
            name="instance_metadata_refresh",
        )

    async def shutdown(self) -> None:
        """Cancel background refresh and clear cached data."""
        if self._refresh_task is not None:
            self._refresh_task.cancel()
            try:
                await self._refresh_task
            except asyncio.CancelledError:
                pass
            self._refresh_task = None

        self._entries.clear()
        self._initialized = False
        logger.info("instance_metadata_shutdown")

    # -- Read API -----------------------------------------------------------

    @property
    def is_initialized(self) -> bool:
        return self._initialized

    def get(self, base_url: str) -> InstanceEntry | None:
        """Get full metadata entry for an AKB instance."""
        return self._entries.get(base_url)

    def get_categories(self, base_url: str) -> list[str]:
        """Get document categories for an instance."""
        entry = self._entries.get(base_url)
        return entry.static.categories if entry else []

    def get_static_graph(self, base_url: str) -> dict[str, Any]:
        """Get static graph schema (node labels, relationship types, properties)."""
        entry = self._entries.get(base_url)
        return entry.static.graph if entry else {}

    def get_static_relational(self, base_url: str) -> dict[str, Any]:
        """Get static relational schema (tables, columns, FKs)."""
        entry = self._entries.get(base_url)
        return entry.static.relational if entry else {}

    def get_static_vector(self, base_url: str) -> dict[str, Any]:
        """Get static vector schema (collections, searchable/filterable properties)."""
        entry = self._entries.get(base_url)
        return entry.static.vector if entry else {}

    def get_dynamic_graph(self, base_url: str) -> dict[str, Any]:
        """Get dynamic graph metadata (node/rel counts, sample entities)."""
        entry = self._entries.get(base_url)
        return entry.dynamic.graph if entry else {}

    def get_dynamic_vector(self, base_url: str) -> dict[str, Any]:
        """Get dynamic vector metadata (document counts)."""
        entry = self._entries.get(base_url)
        return entry.dynamic.vector if entry else {}

    def get_sql_categories(self, base_url: str) -> list[str]:
        """Get categories inferred from relational table metadata."""
        relational = self.get_static_relational(base_url)
        tables = relational.get("tables", []) if isinstance(relational, dict) else []
        categories = {
            str(t.get("category", "")).strip()
            for t in tables
            if isinstance(t, dict) and t.get("category")
        }
        return sorted(c for c in categories if c)

    def get_sql_table_names(self, base_url: str) -> list[str]:
        """Get fully-qualified relational table names from static metadata."""
        relational = self.get_static_relational(base_url)
        tables = relational.get("tables", []) if isinstance(relational, dict) else []
        names = [
            str(t.get("name", "")).strip() for t in tables if isinstance(t, dict) and t.get("name")
        ]
        return [n for n in names if n]

    def get_graph_labels(self, base_url: str) -> list[str]:
        """Get graph node label names from static metadata."""
        graph = self.get_static_graph(base_url)
        labels = graph.get("node_labels", []) if isinstance(graph, dict) else []
        names = [
            str(label.get("label", "")).strip()
            for label in labels
            if isinstance(label, dict) and label.get("label")
        ]
        return [n for n in names if n]

    def get_graph_rel_types(self, base_url: str) -> list[str]:
        """Get graph relationship type names from static metadata."""
        graph = self.get_static_graph(base_url)
        rels = graph.get("relationship_types", []) if isinstance(graph, dict) else []
        names = [
            str(rel.get("type", "")).strip()
            for rel in rels
            if isinstance(rel, dict) and rel.get("type")
        ]
        return [n for n in names if n]

    def get_vector_categories(self, base_url: str) -> list[str]:
        """Get categories primarily associated with vector/document retrieval."""
        categories = self.get_categories(base_url)
        sql_categories = set(self.get_sql_categories(base_url))
        return [c for c in categories if c and c not in sql_categories]

    def list_base_urls(self) -> list[str]:
        """List all cached instance base URLs."""
        return list(self._entries.keys())

    def get_entity_vocabulary(
        self,
        base_url: str,
        cap: int = 80,
        usage_stats: dict[str, int] | None = None,
    ) -> list[str]:
        """Return a bounded, deduplicated slice of the AKB vocabulary.

        Spec 020 (research.md R-004) — this helper is consumed by the
        conversational_gate to inject live AKB entity/schema names into
        the classifier prompt as *context*, NOT as a keyword match list.
        The classifier decides semantically; this function only bounds
        the context size.

        Selection policy:

        1. **Union** the four existing getters — ``get_categories``,
           ``get_graph_labels``, ``get_sql_table_names``,
           ``get_vector_categories`` — into a single pool.
        2. **Deduplicate** case-insensitively, keeping the first
           spelling seen (stable iteration order of the source getters).
        3. **Cluster near-duplicates** by stripping a trailing ``s`` on
           lowercase comparisons ("contract" and "contracts" collapse to
           the first member seen).
        4. **Rank** by ``usage_stats`` if provided (higher = earlier);
           ties break by insertion order. Missing entries rank last.
        5. **Truncate** to ``cap`` tokens. Token counting uses whitespace
           as a proxy — each vocabulary item contributes ``len(item.split())``
           tokens. This over-approximates for BPE tokenisation which is
           the right direction (we'd rather under-fill the cap than
           overflow the gate prompt).

        Args:
            base_url: AKB instance key.
            cap: Maximum whitespace-token count of the returned slice.
                 Passed in by the caller (config-driven via
                 ``GRAPH__TURN_INTENT__VOCABULARY_TOKEN_CAP``).
            usage_stats: Optional ``{item_name: usage_count}``. Higher
                         counts rank earlier. Unknown items rank last.

        Returns:
            A list of vocabulary strings, original spelling preserved,
            length-bounded to ``cap`` whitespace tokens. May be empty
            if the instance has no metadata cached.
        """
        if cap <= 0:
            return []

        # Step 1: union the four source getters, preserve first-spelling order
        sources: list[str] = []
        seen_lower: set[str] = set()

        def _add(items: list[str]) -> None:
            for raw in items:
                item = raw.strip()
                if not item:
                    continue
                low = item.casefold()
                if low in seen_lower:
                    continue
                seen_lower.add(low)
                sources.append(item)

        _add(self.get_categories(base_url))
        _add(self.get_graph_labels(base_url))
        _add(self.get_sql_table_names(base_url))
        _add(self.get_vector_categories(base_url))

        # Step 3 (applied before rank): near-duplicate cluster via trailing-s
        clustered: list[str] = []
        clustered_keys: set[str] = set()
        for item in sources:
            low = item.casefold()
            # normalise trailing 's' — "contracts" -> "contract"
            key = low.rstrip("s") if len(low) > 2 and low.endswith("s") else low
            if key in clustered_keys:
                continue
            clustered_keys.add(key)
            clustered.append(item)

        # Step 4: rank by usage_stats (optional). Unknown items sort last
        # in their original insertion order via enumerate tie-breaker.
        if usage_stats:
            stats = {k.casefold(): v for k, v in usage_stats.items()}

            def _rank(pair: tuple[int, str]) -> tuple[int, int]:
                idx, item = pair
                freq = stats.get(item.casefold(), -1)
                # higher freq first, then stable by insertion order
                return (-freq, idx)

            clustered = [item for _, item in sorted(enumerate(clustered), key=_rank)]

        # Step 5: truncate to cap (whitespace token count)
        out: list[str] = []
        tokens_used = 0
        for item in clustered:
            tok = max(1, len(item.split()))
            if tokens_used + tok > cap:
                break
            out.append(item)
            tokens_used += tok
        return out

    def summary(self) -> dict[str, Any]:
        """Return a JSON-serializable summary for diagnostics."""

        def _count_items(d: dict[str, Any], key: str) -> int:
            items = d.get(key, [])
            return len(items) if isinstance(items, list) else 0

        return {
            "initialized": self._initialized,
            "instance_count": len(self._entries),
            "instances": {
                url: {
                    "categories": len(entry.static.categories),
                    "strategy": entry.static.strategy,
                    "relational_tables": _count_items(entry.static.relational, "tables"),
                    "graph_node_labels": _count_items(entry.static.graph, "node_labels"),
                    "vector_collections": _count_items(entry.static.vector, "collections"),
                    "static_loaded_at": entry.static.loaded_at,
                    "dynamic_refreshed_at": entry.dynamic.last_refreshed_at,
                }
                for url, entry in self._entries.items()
            },
        }


# ---------------------------------------------------------------------------
# Module-level singleton
# ---------------------------------------------------------------------------

_store: InstanceMetadataStore | None = None


def get_metadata_store() -> InstanceMetadataStore:
    """Return the module-level InstanceMetadataStore singleton.

    Creates the instance on first call.  The store is empty until
    ``initialize()`` is called from the server lifespan handler.
    """
    global _store
    if _store is None:
        _store = InstanceMetadataStore()
    return _store


def reset_metadata_store() -> None:
    """Reset the singleton.  For testing only."""
    global _store
    _store = None
