"""FastAPI application factory for the retrieval agent."""

import asyncio
import copy
import time
import uuid
from collections import defaultdict
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.types import ASGIApp

from . import __version__
from .core.correlation import CORRELATION_HEADER, set_correlation_id
from .core.logging import configure_logging_from_env
from .observability import is_enabled as observability_enabled

# Configure logging at import time for app server processes.
configure_logging_from_env()

logger = structlog.get_logger()

_OPENAPI_INTERNAL_PREFIX = "/api/internal/"
_OPENAPI_GLASS_BOX_PREFIX = "/api/glass-box/"
_OPENAPI_COPILOT_PREFIX = "/copilot"

_CORRELATION_EXEMPT_PATHS: set[str] = {
    "/",
    "/health",
    "/api/internal/health",
    "/copilot/health",
    "/docs",
    "/redoc",
    "/openapi.json",
    "/openapi.internal.json",
    "/openapi.glass-box.json",
    "/openapi.copilot.json",
}


def _get_settings():
    """Lazily import settings after logging has been configured."""
    from .core.config import get_settings

    return get_settings()


def _filter_openapi_paths(schema: dict, prefix: str) -> dict:
    """Return a shallow-copied OpenAPI schema filtered by path prefix."""
    prefix_root = prefix.rstrip("/")
    schema_copy = copy.deepcopy(schema)
    paths = schema.get("paths", {})
    schema_copy["paths"] = {
        path: data
        for path, data in paths.items()
        if path == prefix_root or path.startswith(f"{prefix_root}/")
    }
    return schema_copy


def _inject_correlation_id_header(schema: dict) -> dict:
    """Inject X-Correlation-ID as a documented header on all operations.

    Adds an optional request header parameter and a response header to every
    operation in the schema so the correlation ID is visible in Swagger UI.
    """
    correlation_param = {
        "name": CORRELATION_HEADER,
        "in": "header",
        "required": True,
        "description": (
            "Correlation ID for distributed tracing (required on API paths). "
            "Returns 400 if missing. Echoed on every response."
        ),
        "schema": {"type": "string", "example": "req_abc123-def456"},
    }
    correlation_response_header = {
        "description": "Correlation ID echoed back (same value as request, or auto-generated).",
        "schema": {"type": "string"},
    }

    for _path, methods in schema.get("paths", {}).items():
        for method, operation in methods.items():
            if method in ("get", "post", "put", "patch", "delete", "options", "head"):
                params = operation.setdefault("parameters", [])
                if not any(
                    p.get("name") == CORRELATION_HEADER and p.get("in") == "header" for p in params
                ):
                    params.append(correlation_param)

                for _status_code, resp in operation.get("responses", {}).items():
                    headers = resp.setdefault("headers", {})
                    if CORRELATION_HEADER not in headers:
                        headers[CORRELATION_HEADER] = correlation_response_header

    return schema


def _build_prefixed_openapi(app: FastAPI, title_suffix: str, prefix: str) -> dict:
    """Build a filtered OpenAPI schema for a given prefix."""
    base_schema = app.openapi()
    filtered = _filter_openapi_paths(base_schema, prefix)
    filtered["info"] = {
        **filtered.get("info", {}),
        "title": f"{base_schema.get('info', {}).get('title', 'API')} ({title_suffix})",
    }
    return _inject_correlation_id_header(filtered)


class SimpleRateLimitMiddleware(BaseHTTPMiddleware):
    """Simple in-memory rate limiting middleware (single-node only).

    For production with horizontal scaling, use SlowAPI with Redis backend.
    For infrastructure-level rate limiting, use API Gateway or nginx.
    """

    _MAX_TRACKED_IPS = 10_000

    def __init__(self, app: ASGIApp, requests_per_minute: int = 60) -> None:
        super().__init__(app)
        self.requests_per_minute = requests_per_minute
        self.window_seconds = 60
        self._requests: dict[str, list[float]] = defaultdict(list)

    async def dispatch(self, request: Request, call_next):  # type: ignore[no-untyped-def]
        """Check rate limit and process request."""
        # Skip rate limiting for health checks
        if request.url.path in ("/api/internal/health", "/copilot/health", "/"):
            return await call_next(request)

        client_ip = request.client.host if request.client else "unknown"
        now = time.time()

        # Evict stale IPs when tracking too many unique clients
        if len(self._requests) > self._MAX_TRACKED_IPS:
            self._requests = {
                ip: [t for t in ts if now - t < self.window_seconds]
                for ip, ts in self._requests.items()
                if any(now - t < self.window_seconds for t in ts)
            }

        # Clean old requests outside window
        self._requests[client_ip] = [
            t for t in self._requests[client_ip] if now - t < self.window_seconds
        ]

        # Check if over limit
        if len(self._requests[client_ip]) >= self.requests_per_minute:
            logger.warning("rate_limit_exceeded", client_ip=client_ip)
            return JSONResponse(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                content={"detail": "Rate limit exceeded. Please slow down."},
            )

        # Record this request
        self._requests[client_ip].append(now)
        return await call_next(request)


def _setup_slowapi_limiter(app: FastAPI, requests_per_minute: int, storage_uri: str) -> None:
    """Configure SlowAPI rate limiting (production-ready, Redis-backed).

    Requires: pip install slowapi
    For Redis: storage_uri="redis://localhost:6379"

    SlowAPI Features:
    - Distributed rate limiting (Redis/Memcached backend)
    - Survives restarts
    - Per-endpoint limits via decorators
    - Sliding window algorithms
    """
    try:
        from slowapi import Limiter, _rate_limit_exceeded_handler
        from slowapi.errors import RateLimitExceeded
        from slowapi.util import get_remote_address

        limiter = Limiter(
            key_func=get_remote_address,
            storage_uri=storage_uri,
            default_limits=[f"{requests_per_minute}/minute"],
        )
        app.state.limiter = limiter
        app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

        logger.info(
            "slowapi_rate_limiting_enabled",
            requests_per_minute=requests_per_minute,
            storage_uri=storage_uri.split("@")[-1] if "@" in storage_uri else storage_uri,
        )
    except ImportError:
        logger.error(
            "slowapi_not_installed",
            hint="Install with: pip install slowapi",
        )
        raise


def _instrument_fastapi(app: FastAPI) -> None:
    """Instrument FastAPI for automatic tracing and W3C trace context propagation.

    Creates root spans for each request with proper HTTP semantic conventions,
    and propagates traceparent headers for distributed tracing.

    Noisy ASGI lifecycle spans (http send/receive) are filtered at the exporter
    level in observability/client.py, keeping traces clean.
    """
    if not observability_enabled():
        return

    try:
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

        # Instrument with excluded URLs for health checks
        FastAPIInstrumentor.instrument_app(
            app,
            excluded_urls=(
                "health,"
                "/api/internal/health,"
                "/copilot/health,"
                "/api/glass-box/tools,"
                "/api/glass-box/threads"
            ),
            exclude_spans=["send", "receive"],
        )
        logger.info(
            "fastapi_instrumented",
            features=["auto_root_spans", "traceparent_propagation", "noisy_span_filtering"],
        )
    except ImportError:
        logger.debug("FastAPI instrumentor not available - manual tracing only")


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None]:
    """
    Application lifespan manager.

    Handles startup and shutdown tasks.
    """
    from .api.dependencies import cleanup_resources
    from .graph.checkpointer import cleanup_checkpointer, init_checkpointer
    from .graph.store import cleanup_store, init_store, resolve_store_backend
    from .observability import flush, get_tracer_provider, register_tracing, shutdown

    # Startup
    logger.info("retrieval_agent_starting")
    settings = _get_settings()
    enabled_domains = {
        name: ds.base_url for name, ds in settings.tools.domains.items() if ds.enabled
    }
    logger.info(
        "configuration_loaded",
        enabled_domains=enabled_domains,
        llm_model=settings.generation.model,
    )

    # LiteLLM global flags — set before any LLM call:
    # modify_params: auto-normalize message sequences (fixes Claude 4.6
    #   "assistant message prefill not supported" on Vertex AI).
    # drop_params: silently drop params unsupported by the target model
    #   instead of raising exceptions (safety net for multi-model routing).
    # disable_litellm_telemetry_callbacks: zero the built-in success/failure
    #   callback lists so LiteLLM never starts its async LoggingWorker —
    #   we trace via Phoenix + the LangChain instrumentor, not LiteLLM's
    #   built-in sinks. Without this, the LoggingWorker queue outlives the
    #   uvicorn event loop on graceful shutdown / worker recycling and the
    #   pod logs a burst of "Event loop is closed" / "Task was destroyed
    #   but it is pending" ERROR lines that pollute GCP dashboards.
    import litellm as _litellm

    from .generation.llm import disable_litellm_telemetry_callbacks

    _litellm.modify_params = True
    _litellm.drop_params = True
    disable_litellm_telemetry_callbacks()

    # Register Phoenix tracing (auto-instruments LangChain/LangGraph)
    # trace_content=True (dev): log everything for debugging
    # trace_content=False (prod): metadata only (tokens, latency, cost)
    hide_content = not settings.observability.trace_content
    register_tracing(
        hide_inputs=hide_content,
        hide_outputs=hide_content,
        hide_input_messages=hide_content,
        hide_output_messages=hide_content,
    )
    if get_tracer_provider():
        logger.info(
            "phoenix_tracing_enabled",
            endpoint=settings.observability.endpoint,
            project=settings.observability.project_name,
            trace_content=settings.observability.trace_content,
        )

    # Initialize checkpointer (FAIL-FAST on error)
    await init_checkpointer()
    logger.info(
        "checkpointer_ready",
        backend=settings.checkpointer.backend,
    )

    # Initialize LangGraph Store for cross-session memory when enabled.
    memory_cfg = settings.graph.cross_session_memory
    if memory_cfg.enabled:
        store_backend = resolve_store_backend(
            configured_backend=memory_cfg.store_backend,
            checkpointer_backend=settings.checkpointer.backend,
        )
        init_store(store_backend)
        logger.info("cross_session_store_ready", backend=store_backend)
    else:
        logger.info("cross_session_store_disabled")

    # Initialize shared async metadata pool (postgres only)
    backend = getattr(settings.checkpointer, "backend", "memory")
    if backend == "postgres":
        postgres_url = getattr(settings.checkpointer, "postgres_url", "")
        if postgres_url:
            from .api.metadata_pool import open_metadata_pool

            pool_cfg = settings.metadata_pool
            await open_metadata_pool(
                postgres_url,
                min_size=pool_cfg.min_size,
                max_size=pool_cfg.max_size,
                max_concurrent=pool_cfg.max_concurrent,
                timeout=pool_cfg.timeout_seconds,
            )

    # Initialize instance metadata cache (fetch from AKB instances).
    # Runs as a background task so the health endpoint becomes responsive
    # before the (potentially slow) AKB HTTP calls complete.
    if settings.instance_metadata.enabled:
        from .core.instance_metadata import get_metadata_store

        store = get_metadata_store()
        base_urls = [
            ds.base_url for ds in settings.tools.domains.values() if ds.enabled and ds.base_url
        ]

        if base_urls:

            async def _init_metadata_background() -> None:
                try:
                    await store.initialize(
                        base_urls,
                        fetch_timeout=settings.instance_metadata.fetch_timeout_seconds,
                        fail_on_error=settings.instance_metadata.fail_on_init_error,
                    )
                    store.start_refresh_task(
                        settings.instance_metadata.dynamic_refresh_interval_seconds,
                    )
                    logger.info("instance_metadata_ready", summary=store.summary())
                except Exception:
                    logger.exception("instance_metadata_init_failed")

            if settings.instance_metadata.fail_on_init_error:
                await _init_metadata_background()
            else:
                asyncio.create_task(
                    _init_metadata_background(),
                    name="instance_metadata_init",
                )
                logger.info("instance_metadata_init_deferred", urls=len(base_urls))
        else:
            logger.info("instance_metadata_skipped", reason="no enabled domain base_urls")

    # Bootstrap Thinky Actions catalog + register catalog-backed tools.
    # Runs in the background so /health stays responsive — matches the
    # instance_metadata bootstrap pattern. On any fetch failure we log
    # and continue with zero Thinky tools bound (graceful degradation).
    #
    # Misconfiguration (flag on, URL empty) is NOT graceful — it means
    # someone deployed with half a rollout; fail fast so the ops team
    # sees a clear startup error rather than a silent "no tools bound"
    # log line three screens down.
    if settings.thinky_actions_enabled and not settings.thinky_actions.base_url:
        raise RuntimeError(
            "THINKY_ACTIONS_ENABLED=true but THINKY_ACTIONS__BASE_URL is empty. "
            "Either set the base URL or flip the flag off. Refusing to boot "
            "half-configured to avoid silent tool-binding skips."
        )
    if settings.thinky_actions_enabled and settings.thinky_actions.base_url:
        from .core.thinky_actions_catalog import get_catalog as _get_ta_catalog
        from .core.thinky_actions_client import ThinkyActionsClient
        from .tools import get_tool_registry as _get_tool_registry
        from .tools.definitions.thinky import (
            register_thinky_actions_tools,
            sync_registry_with_catalog,
        )

        ta_cfg = settings.thinky_actions
        ta_client = ThinkyActionsClient(
            base_url=ta_cfg.base_url,
            proxy_secret=ta_cfg.proxy_secret,
            timeout_seconds=ta_cfg.timeout_seconds,
            connect_timeout_seconds=ta_cfg.connect_timeout_seconds,
            max_connections=ta_cfg.max_connections,
            max_keepalive_connections=ta_cfg.max_keepalive_connections,
            keepalive_expiry=ta_cfg.keepalive_expiry,
        )
        ta_catalog = _get_ta_catalog()
        ta_catalog.client = ta_client

        async def _init_thinky_actions_background() -> None:
            try:
                await ta_catalog.initialize(
                    refresh_interval_seconds=ta_cfg.catalog_ttl_seconds,
                )
                registry = _get_tool_registry()
                register_thinky_actions_tools(
                    registry,
                    ta_catalog,
                    client=ta_client,
                    artifact_url_prefix=ta_cfg.artifact_url_prefix,
                )
                sync_registry_with_catalog(
                    registry,
                    client=ta_client,
                    artifact_url_prefix=ta_cfg.artifact_url_prefix,
                )
                ta_catalog.start_refresh_task()
                logger.info(
                    "thinky_actions_ready",
                    summary=ta_catalog.summary(),
                    artifact_url_prefix=ta_cfg.artifact_url_prefix,
                )
            except Exception:
                logger.exception("thinky_actions_init_failed")

        asyncio.create_task(
            _init_thinky_actions_background(),
            name="thinky_actions_init",
        )
        logger.info(
            "thinky_actions_init_deferred",
            base_url_host=ta_cfg.base_url.split("://", 1)[-1][:60],
        )
    else:
        logger.info(
            "thinky_actions_disabled",
            flag=settings.thinky_actions_enabled,
            has_base_url=bool(settings.thinky_actions.base_url),
        )

    # Register CopilotKit/AG-UI endpoint if enabled (after checkpointer is ready)
    if settings.copilotkit.enabled:
        from .api.routes.copilot import register_copilot_endpoint

        # Use the native ag-ui-langgraph pattern: add endpoint directly to main app
        register_copilot_endpoint(_app, path=settings.copilotkit.endpoint_path)

    yield

    # Shutdown
    logger.info("retrieval_agent_stopping")

    # Drain background tasks (online eval, metadata upserts) before
    # tearing down infrastructure they may depend on.
    from .api.task_manager import get_task_manager

    await get_task_manager().drain(timeout=30.0)

    # Stop instance metadata refresh loop
    if settings.instance_metadata.enabled:
        from .core.instance_metadata import get_metadata_store

        await get_metadata_store().shutdown()

    # Stop Thinky Actions catalog refresh loop (no-op if never bootstrapped)
    if settings.thinky_actions_enabled and settings.thinky_actions.base_url:
        from .core.thinky_actions_catalog import get_catalog as _get_ta_catalog

        await _get_ta_catalog().shutdown()

    # Flush Phoenix traces
    flush()
    shutdown()

    # Cleanup metadata pool
    from .api.metadata_pool import close_metadata_pool

    await close_metadata_pool()

    # Cleanup all resources
    await cleanup_checkpointer()
    cleanup_store()
    await cleanup_resources()

    # Drain LiteLLM's internal ``GLOBAL_LOGGING_WORKER`` before the catch-all
    # orphan cancel. Every ``litellm.acompletion`` unconditionally enqueues a
    # coroutine onto this worker (``litellm/utils.py:1194``); the worker's
    # cancel handler spawns NEW tasks via ``asyncio.create_task`` inside
    # ``clear_queue`` that are not visible to ``_cancel_orphan_tasks``' task
    # snapshot — so relying on orphan cleanup alone loses a race and leaves
    # tasks pending when the loop closes (source of the stderr tracebacks
    # observed on every graceful shutdown / gunicorn worker recycle).
    await _stop_litellm_logging_worker(timeout=10.0)

    # Final pass: cancel any background tasks still alive (e.g. phoenix span
    # exporter, stray asyncio.create_task calls). LiteLLM's logging worker
    # was drained explicitly above; this catches everything else.
    await _cancel_orphan_tasks(timeout=5.0)

    logger.info("retrieval_agent_stopped")


async def _stop_litellm_logging_worker(*, timeout: float = 10.0) -> None:
    """Drain LiteLLM's ``GLOBAL_LOGGING_WORKER`` before the event loop closes.

    The worker is a module-level singleton in ``litellm.litellm_core_utils.
    logging_worker``; every async completion enqueues a callback coroutine
    onto it (``litellm/utils.py:1194``) regardless of whether user callbacks
    are registered. Its ``stop()`` coroutine cancels the main worker task
    plus any in-flight ``_process_log_task`` coroutines and awaits them via
    ``asyncio.gather(return_exceptions=True)`` so cancellation settles
    cleanly before the FastAPI loop tears down.

    We cap the wait at ``timeout`` seconds (default 10s; gunicorn graceful
    timeout is 30s and k8s terminationGracePeriodSeconds is 30s in QA, so
    this leaves ample headroom for the remaining shutdown steps). Any
    exception — including timeout — is logged and swallowed: a shutdown path
    must never raise.
    """
    try:
        from litellm.litellm_core_utils.logging_worker import GLOBAL_LOGGING_WORKER
    except Exception:  # noqa: BLE001 - missing/moved in newer LiteLLM is non-fatal
        logger.debug("litellm_logging_worker_import_skipped")
        return

    try:
        await asyncio.wait_for(GLOBAL_LOGGING_WORKER.stop(), timeout=timeout)
    except TimeoutError:
        logger.warning("litellm_logging_worker_stop_timeout", timeout_s=timeout)
    except RuntimeError as exc:
        # ``GLOBAL_LOGGING_WORKER.stop()`` calls ``task.cancel()`` on its
        # in-flight ``_process_log_task`` coroutines. ``task.cancel()``
        # internally schedules ``loop.call_soon`` for the cancellation
        # callback. When this stop runs as part of FastAPI's lifespan
        # shutdown the loop is already closing, so ``call_soon`` raises
        # ``RuntimeError("Event loop is closed")``. That's the expected
        # shutdown-race fingerprint — not a bug, not actionable, and not
        # worth burning an ERROR-level log line on every gunicorn worker
        # recycle (~once per 5199 requests via ``max_requests``). DEBUG
        # for the known shape; ERROR for anything else so we still see
        # genuine breakage if litellm ever fails for a different reason.
        if "Event loop is closed" in str(exc):
            logger.debug("litellm_logging_worker_stop_loop_closed")
        else:
            logger.exception("litellm_logging_worker_stop_failed")
    except Exception:  # noqa: BLE001 - shutdown must never raise
        logger.exception("litellm_logging_worker_stop_failed")


async def _cancel_orphan_tasks(*, timeout: float = 5.0) -> None:
    """Cancel and await any non-current asyncio tasks still alive.

    Called as the very last step of the lifespan shutdown to drain
    third-party background workers (LiteLLM logging, Phoenix exporter)
    that don't expose explicit shutdown hooks.
    """
    try:
        current = asyncio.current_task()
        pending = [t for t in asyncio.all_tasks() if t is not current and not t.done()]
        if not pending:
            return
        logger.info("orphan_tasks_cancelling", count=len(pending))
        for task in pending:
            task.cancel()
        # ``asyncio.wait`` is typed cleanly (avoids a pyrefly false-positive
        # on ``wait_for(gather(...))``) but, unlike ``gather(return_exceptions=
        # True)``, it does NOT retrieve task results — so any non-Cancelled
        # exception raised before the cancel lands would log "Task exception
        # was never retrieved" at shutdown. Consume exceptions on completed
        # tasks to stay quiet.
        done, still_pending = await asyncio.wait(pending, timeout=timeout)
        for task in done:
            if task.cancelled():
                continue
            try:
                task.exception()
            except asyncio.CancelledError:
                pass
        if still_pending:
            logger.warning(
                "orphan_tasks_drain_timeout",
                timeout_s=timeout,
                remaining=len(still_pending),
            )
    except Exception:  # noqa: BLE001 - shutdown must never raise
        logger.exception("orphan_tasks_cancel_failed")


def create_app() -> FastAPI:
    """
    Create and configure the FastAPI application.

    Returns:
        Configured FastAPI application instance
    """
    app = FastAPI(
        title="Retrieval Agent API",
        description="""
Graph-Enhanced Modular RAG API using LangGraph.

This API provides access to a retrieval agent that:
- Queries Weaviate for hybrid vector/keyword search
- Queries Neo4j for graph-based retrieval
- Fuses results using Reciprocal Rank Fusion (RRF)
- Generates answers using LLM (Vertex AI, Gemini, OpenAI, etc.)

## Endpoints

Internal endpoints (admin/debug):
- **POST /api/internal/query**: Execute a retrieval query (non-streaming)
- **POST /api/internal/query/debug**: Debug query with step-by-step trace
- **GET /api/internal/health**: Health check

Glass Box endpoints (frontend-facing):
- **GET /api/glass-box/tools**: Available tools list

Copilot endpoints (AG-UI Protocol):
- **POST /copilot**: AG-UI streaming endpoint
- **GET /copilot/tools**: Tool definitions
- **GET /copilot/health**: Health check
- **GET /copilot/info**: Agent discovery

API docs at /docs with three schemas: Internal, Glass Box, Copilot.
        """,
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url="/openapi.json",
    )

    # Load settings for CORS and rate limiting
    settings = _get_settings()

    # Configure CORS (from infra.yaml → cors)
    cors_cfg = settings.cors
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_cfg.allow_origins,
        allow_credentials=cors_cfg.allow_credentials,
        allow_methods=cors_cfg.allow_methods,
        allow_headers=cors_cfg.allow_headers,
    )

    # --- Correlation ID middleware (enforced on API paths) ---
    # Registered after CORS so it runs inside the CORS layer.
    # Extracts X-Correlation-ID from inbound request, enforcing its presence
    # on non-exempt paths (returns 400 if missing).  Exempt paths auto-generate.
    # Binds to ContextVar (for outbound HTTP propagation) and structlog
    # contextvars (for automatic log enrichment via merge_contextvars).
    @app.middleware("http")
    async def correlation_id_middleware(request: Request, call_next):  # type: ignore[no-untyped-def]
        raw = (request.headers.get(CORRELATION_HEADER) or "").strip()

        if raw:
            correlation_id = raw
        elif request.url.path in _CORRELATION_EXEMPT_PATHS:
            correlation_id = f"req_{uuid.uuid4()}"
        else:
            return JSONResponse(
                status_code=status.HTTP_400_BAD_REQUEST,
                content={"detail": f"Missing required header: {CORRELATION_HEADER}"},
            )

        set_correlation_id(correlation_id)
        structlog.contextvars.bind_contextvars(correlation_id=correlation_id)
        try:
            response = await call_next(request)
            response.headers[CORRELATION_HEADER] = correlation_id
            return response
        finally:
            structlog.contextvars.unbind_contextvars("correlation_id")

    # Optional rate limiting (disabled by default)
    if settings.rate_limit.enabled:
        if settings.rate_limit.backend == "slowapi":
            # Production: SlowAPI with Redis/Memcached support
            _setup_slowapi_limiter(
                app,
                requests_per_minute=settings.rate_limit.requests_per_minute,
                storage_uri=settings.rate_limit.storage_uri,
            )
        else:
            # Development: Simple in-memory (single-node only)
            app.add_middleware(
                SimpleRateLimitMiddleware,
                requests_per_minute=settings.rate_limit.requests_per_minute,
            )
            logger.info(
                "simple_rate_limiting_enabled",
                requests_per_minute=settings.rate_limit.requests_per_minute,
                note="Single-node only. Use backend=slowapi for distributed.",
            )

    # Instrument FastAPI for auto tracing (noisy spans filtered at exporter level)
    _instrument_fastapi(app)

    # Include API router (lazy import avoids pre-bootstrap config logs)
    from .api.router import router as api_router

    app.include_router(api_router)

    @app.get("/openapi.internal.json", include_in_schema=False)
    async def openapi_internal() -> dict:
        return _build_prefixed_openapi(app, "Internal", _OPENAPI_INTERNAL_PREFIX)

    @app.get("/openapi.glass-box.json", include_in_schema=False)
    async def openapi_glass_box() -> dict:
        return _build_prefixed_openapi(app, "Glass Box", _OPENAPI_GLASS_BOX_PREFIX)

    @app.get("/openapi.copilot.json", include_in_schema=False)
    async def openapi_copilot() -> dict:
        return _build_prefixed_openapi(app, "Copilot", _OPENAPI_COPILOT_PREFIX)

    @app.get("/docs", include_in_schema=False)
    async def swagger_ui():
        return HTMLResponse("""
<!DOCTYPE html>
<html>
<head>
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui.css">
<title>Retrieval Agent API - Swagger UI</title>
</head>
<body>
<div id="swagger-ui"></div>
<script src="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui-bundle.js"></script>
<script src="https://cdn.jsdelivr.net/npm/swagger-ui-dist@5/swagger-ui-standalone-preset.js"></script>
<script>
SwaggerUIBundle({
    dom_id: "#swagger-ui",
    urls: [
        {name: "Internal", url: "/openapi.internal.json"},
        {name: "Glass Box", url: "/openapi.glass-box.json"},
        {name: "Copilot", url: "/openapi.copilot.json"},
    ],
    "urls.primaryName": "Internal",
    deepLinking: true,
    layout: "StandaloneLayout",
    showExtensions: true,
    showCommonExtensions: true,
    presets: [SwaggerUIBundle.presets.apis, SwaggerUIStandalonePreset],
    plugins: [SwaggerUIBundle.plugins.DownloadUrl],
})
</script>
</body>
</html>""")

    # Note: CopilotKit/AG-UI endpoint is mounted in lifespan handler
    # after checkpointer initialization

    # Root endpoint
    @app.get("/", include_in_schema=False)
    async def root() -> dict[str, str]:
        """Root endpoint with API info."""
        response = {
            "name": "Retrieval Agent API",
            "version": __version__,
            "docs": "/docs",
            "health": "/api/internal/health",
        }
        # Include copilot endpoint if enabled
        if settings.copilotkit.enabled:
            response["copilot"] = settings.copilotkit.endpoint_path
        return response

    return app


# Application instance for uvicorn
app = create_app()
