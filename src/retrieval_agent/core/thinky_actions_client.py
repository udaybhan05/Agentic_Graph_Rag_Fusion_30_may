"""HTTP client for the Thinky Actions (content-generation skills) service.

Mirrors ``core/http_client.KnowledgeBaseClient`` in structure: one
``httpx.AsyncClient`` with HTTP/2, connection pooling, shared-secret
auth, and correlation-id propagation. Two methods — ``list_skills`` (for
catalog bootstrap) and ``execute_lra`` (for per-skill dispatch).

Retry policy (L11, per locked contract with the Thinky Actions team):

* A single pre-flight retry on ``httpx.ConnectError`` / ``ConnectTimeout``
  with an exponential 0.5 · 2^n backoff.
* No 5xx retries — a struggling upstream rarely recovers within a few
  hundred ms, and retrying amplifies the outage.
* 4xx is permanent failure; the caller handles it.
* ``"circuit breaker is open"`` in a 503 body fails fast (mirrors KB
  client behaviour against thinky-proxy).

Auth headers on every call (L3 + L14):

* ``X-Thinky-Secret``   — from ``THINKY_ACTIONS__PROXY_SECRET``.
* ``X-User-ID``         — per-request; surfaced in the FastAPI server
  lifespan via a ContextVar (not here — the tool wrapper attaches it).
* ``X-Correlation-ID``  — inbound correlation id, NEVER a freshly-minted
  id. End-to-end traceability (GBBE → LRA → Thinky Actions) depends on
  this being preserved.
* ``X-Thinky-Run-Id``   — fresh UUID4 per call (useful for internal
  de-duplication on the Thinky Actions side).

Note:
    We intentionally do NOT send ``X-Thinky-Model-Override`` — that is a
    benchmarking-only header gated by the internal secret; Thinky Actions
    rejects it from normal callers. Model selection is server-side.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

import httpx
import structlog

from .correlation import CORRELATION_HEADER, get_correlation_id
from .thinky_actions_models import ActionResult, SkillDescriptor
from .types import Result, failure, is_success, success

logger = structlog.get_logger()

# --- Named constants --------------------------------------------------------
_RETRY_BASE_DELAY = 0.5  # seconds — base for exponential backoff (matches KB)

# thinky-proxy surfaces upstream circuit-breaker state as a 503 whose body
# contains this marker (case-insensitive). Retrying against a known-open
# breaker only burns time.
_CIRCUIT_BREAKER_OPEN_MARKER = "circuit breaker is open"


def _is_circuit_breaker_open(response: httpx.Response) -> bool:
    """Return True if a 5xx response carries the open-breaker marker."""
    try:
        body = response.text
    except Exception:  # pragma: no cover — body already consumed / closed
        return False
    return _CIRCUIT_BREAKER_OPEN_MARKER in body.lower()


@dataclass(frozen=True, slots=True)
class ThinkyActionsError:
    """Structured failure surfaced to the tool wrapper.

    The tool wrapper converts this into a ToolMessage with a JSON body so
    the agent's next turn gets visibility into what went wrong (L13 in
    the scope doc). Raising out of the HTTP layer would hit
    ``ToolNode(handle_tool_errors=True)`` and produce a stack trace,
    which is strictly less useful to the agent.
    """

    #: Machine-readable failure code — stable for agent / log filtering.
    code: str
    #: Human-readable message (OK to include upstream ``detail``).
    message: str
    #: Best-effort HTTP status when the failure came from a response.
    status_code: int | None = None
    #: True when the failure is safely retry-able at a higher level
    #: (pre-flight network error, cold-start). 4xx and open-breaker 5xx
    #: are NOT retry-safe.
    retry_safe: bool = False
    #: Structured upstream error detail (e.g. patcher rationale +
    #: clarification suggestions on ``low_confidence_patch``). Empty
    #: dict when not provided. The tool wrapper forwards this into
    #: the agent-visible failure envelope so the agent can render
    #: structured guidance without baking domain rules into its prompt.
    details: dict[str, Any] = field(default_factory=dict)


class ThinkyActionsClient:
    """Async HTTP client against the Thinky Actions service.

    A single process-level instance is enough — httpx multiplexes over
    HTTP/2 and connection pooling serialises requests efficiently. Use
    it as an async context manager, or hold it on the
    ``ThinkyActionsCatalog`` singleton for the process lifetime.
    """

    def __init__(
        self,
        *,
        base_url: str,
        proxy_secret: str = "",
        timeout_seconds: int = 130,
        connect_timeout_seconds: float = 5.0,
        max_connections: int = 20,
        max_keepalive_connections: int = 10,
        keepalive_expiry: float = 30.0,
    ) -> None:
        if not base_url:
            raise ValueError("ThinkyActionsClient requires a non-empty base_url")
        self._base_url = base_url.rstrip("/")
        self._proxy_secret = proxy_secret
        self._timeout = httpx.Timeout(
            timeout=timeout_seconds,
            connect=connect_timeout_seconds,
        )
        self._limits = httpx.Limits(
            max_connections=max_connections,
            max_keepalive_connections=max_keepalive_connections,
            keepalive_expiry=keepalive_expiry,
        )
        self._client: httpx.AsyncClient | None = None
        self._client_lock = asyncio.Lock()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def _get_client(self) -> httpx.AsyncClient:
        """Lazily create (and cache) the underlying httpx client."""
        client = self._client
        if client is None or client.is_closed:
            async with self._client_lock:
                client = self._client
                if client is None or client.is_closed:
                    client = httpx.AsyncClient(
                        base_url=self._base_url,
                        timeout=self._timeout,
                        limits=self._limits,
                        http2=True,
                    )
                    self._client = client
        return client

    async def close(self) -> None:
        """Close the underlying HTTP client."""
        client = self._client
        if client is not None and not client.is_closed:
            await client.aclose()
            self._client = None

    async def __aenter__(self) -> ThinkyActionsClient:
        return self

    async def __aexit__(self, *args: Any) -> None:
        await self.close()

    # ------------------------------------------------------------------
    # Header assembly
    # ------------------------------------------------------------------

    def _build_headers(
        self,
        *,
        user_id: str | None = None,
        extra: dict[str, str] | None = None,
    ) -> dict[str, str]:
        """Assemble the full auth/tracing header block for a request.

        ``X-Correlation-ID`` is read from the ContextVar populated by the
        FastAPI correlation middleware, never minted here (L14). A
        per-call ``X-Thinky-Run-Id`` is minted for de-dup on the
        upstream.
        """
        headers: dict[str, str] = {
            CORRELATION_HEADER: get_correlation_id(),
            "X-Thinky-Run-Id": str(uuid.uuid4()),
        }
        if self._proxy_secret:
            headers["X-Thinky-Secret"] = self._proxy_secret
        if user_id:
            headers["X-User-ID"] = user_id
        if extra:
            headers.update(extra)
        return headers

    # ------------------------------------------------------------------
    # Request core — retry policy is here, intentionally concise
    # ------------------------------------------------------------------

    async def _request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str],
        json: Any = None,
        params: dict[str, Any] | None = None,
    ) -> Result[httpx.Response, ThinkyActionsError]:
        """Execute a request with the locked retry semantics (L11).

        * One pre-flight retry on network errors (ConnectError /
          ConnectTimeout) with a 0.5 s backoff.
        * All 4xx and all 5xx are immediately fatal — we do NOT retry
          against a struggling upstream.
        * Open-breaker 5xx is special-cased as an unambiguous "fail fast"
          signal (same as KB client).

        Returns a ``Result`` so the skill-execution path never raises
        into the tool wrapper — the wrapper turns the structured error
        into a ``ToolMessage`` the agent can react to.
        """
        client = await self._get_client()
        attempt = 0

        while True:
            try:
                response = await client.request(
                    method,
                    url,
                    headers=headers,
                    json=json,
                    params=params,
                )
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                # Pre-flight network failure — exactly one retry.
                if attempt >= 1:
                    logger.warning(
                        "thinky_actions_connect_failed",
                        url=url,
                        method=method,
                        error=str(exc),
                        attempts=attempt + 1,
                    )
                    return failure(
                        ThinkyActionsError(
                            code="connect_error",
                            message=f"Could not connect to Thinky Actions: {exc}",
                            retry_safe=True,
                        )
                    )
                backoff = _RETRY_BASE_DELAY * (2**attempt)
                logger.info(
                    "thinky_actions_connect_retry",
                    url=url,
                    method=method,
                    wait_seconds=backoff,
                    error=str(exc),
                )
                await asyncio.sleep(backoff)
                attempt += 1
                continue
            except (httpx.ReadTimeout, httpx.WriteTimeout, httpx.PoolTimeout) as exc:
                # Read/write/pool timeout is a distinct taxonomy bucket
                # so operators can filter "server hung mid-response"
                # separately from generic transport errors.  Still
                # non-retry-safe — skills approximate LLM latency and a
                # retry would amplify user-visible wait for no benefit.
                logger.warning(
                    "thinky_actions_timeout",
                    url=url,
                    method=method,
                    error=str(exc),
                    error_type=type(exc).__name__,
                )
                return failure(
                    ThinkyActionsError(
                        code="timeout",
                        message=f"Thinky Actions timed out: {exc}",
                    )
                )
            except httpx.RequestError as exc:
                # Any other transport-level failure.  Not retry-safe per
                # the locked contract.
                logger.warning(
                    "thinky_actions_request_error",
                    url=url,
                    method=method,
                    error=str(exc),
                    error_type=type(exc).__name__,
                )
                return failure(
                    ThinkyActionsError(
                        code="request_error",
                        message=f"Request to Thinky Actions failed: {exc}",
                    )
                )

            if 200 <= response.status_code < 300:
                return success(response)

            # 4xx / 5xx path. Do NOT retry either bucket.
            status = response.status_code
            # Cap + single-line the body so upstream detail doesn't leak
            # unbounded user data into our ToolMessage or log lines.  The
            # full response stays inspectable at trace level — the
            # excerpt is only what we expose to the agent / FE.
            body_excerpt = (response.text or "").replace("\n", " ").strip()[:120]

            if status == 503 and _is_circuit_breaker_open(response):
                logger.warning(
                    "thinky_actions_circuit_breaker_open",
                    url=url,
                    method=method,
                    status=status,
                )
                return failure(
                    ThinkyActionsError(
                        code="circuit_breaker_open",
                        message="Thinky Actions upstream circuit breaker is open",
                        status_code=status,
                    )
                )

            # Parse the upstream JSON body when present so structured
            # detail (e.g. patcher rationale + clarification suggestions
            # on ``low_confidence_patch``) reaches the agent. The body
            # excerpt remains the single-line message text; ``details``
            # carries the full structured payload separately.
            upstream_code = f"http_{status}"
            upstream_message = f"Thinky Actions returned HTTP {status}: {body_excerpt}"
            upstream_details: dict[str, Any] = {}
            try:
                parsed = response.json()
            except (ValueError, TypeError):
                parsed = None
            if isinstance(parsed, dict):
                # Thinky Actions wraps its 4xx bodies as
                # ``{"error": <code>, "message": ..., "details": {...}}``
                # via FastAPI's ``HTTPException(detail=...)`` plumbing.
                # Both shapes (``error`` flat / ``detail`` nested) are
                # handled defensively.
                detail_obj = (
                    parsed.get("detail") if isinstance(parsed.get("detail"), dict) else parsed
                )
                if isinstance(detail_obj, dict):
                    code_val = detail_obj.get("code")
                    if isinstance(code_val, str) and code_val:
                        upstream_code = code_val
                    msg_val = detail_obj.get("message")
                    if isinstance(msg_val, str) and msg_val:
                        upstream_message = msg_val
                    details_val = detail_obj.get("details")
                    if isinstance(details_val, dict):
                        upstream_details = details_val
            logger.warning(
                "thinky_actions_http_error",
                url=url,
                method=method,
                status=status,
                body=body_excerpt,
                upstream_code=upstream_code,
                has_details=bool(upstream_details),
            )
            return failure(
                ThinkyActionsError(
                    code=upstream_code,
                    message=upstream_message,
                    status_code=status,
                    details=upstream_details,
                )
            )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def list_skills(
        self,
        *,
        include_internal: bool = False,
    ) -> Result[list[SkillDescriptor], ThinkyActionsError]:
        """Fetch the catalog from ``GET /api/v1/skills``.

        Always requests public skills only by default. ``include_internal``
        is wired through for parity with the upstream API but is not used
        by LRA's bootstrap today (internal skills require a second shared
        secret and are visible only from the Thinky Actions side).
        """
        headers = self._build_headers()
        params = {"include": "internal"} if include_internal else None

        started = time.perf_counter()
        result = await self._request(
            "GET",
            "/api/v1/skills",
            headers=headers,
            params=params,
        )
        latency_ms = int((time.perf_counter() - started) * 1000)

        if not is_success(result):
            logger.warning(
                "thinky_actions_list_skills_failed",
                error_code=result.error.code,
                latency_ms=latency_ms,
            )
            return failure(result.error)

        try:
            payload = result.value.json()
        except ValueError as exc:
            logger.warning(
                "thinky_actions_list_skills_non_json",
                error=str(exc),
                latency_ms=latency_ms,
            )
            return failure(
                ThinkyActionsError(
                    code="invalid_response",
                    message=f"Catalog response was not JSON: {exc}",
                )
            )

        if not isinstance(payload, list):
            return failure(
                ThinkyActionsError(
                    code="invalid_response",
                    message=(
                        f"Catalog response was not a JSON array (got {type(payload).__name__})"
                    ),
                )
            )

        skills: list[SkillDescriptor] = []
        for raw in payload:
            try:
                skills.append(SkillDescriptor.model_validate(raw))
            except Exception as exc:  # noqa: BLE001 — descriptor-level soft-fail
                # One malformed entry must not poison the catalog — log and
                # keep going so a partial catalog is still usable.
                logger.warning(
                    "thinky_actions_skill_parse_error",
                    skill_id=(raw.get("id") if isinstance(raw, dict) else None),
                    error=str(exc)[:200],
                )

        logger.info(
            "thinky_actions_list_skills_ok",
            skill_count=len(skills),
            latency_ms=latency_ms,
        )
        return success(skills)

    async def execute_lra(
        self,
        *,
        skill: str,
        prompt: str,
        conversation_id: str,
        content: str | None = None,
        params: dict[str, Any] | None = None,
        conversation_history: list[dict[str, Any]] | None = None,
        retrieval_context: dict[str, Any] | None = None,
        budget_ms: int | None = None,
        user_id: str | None = None,
    ) -> Result[ActionResult, ThinkyActionsError]:
        """Dispatch to ``POST /api/v1/execute_lra``.

        Args:
            skill: Skill id, must match a ``SkillDescriptor.id`` in the
                catalog.
            prompt: User-visible instruction (≤ 10 KB — caller trims).
            conversation_id: LangGraph ``thread_id``. Required by the
                upstream contract; drives artifact scoping and correlation.
            content: Optional caller-pasted context (≤ 50 KB).
            params: Skill-specific kwargs validated server-side against
                ``SkillDescriptor.parameters``.
            conversation_history: Prior LRA turns (≤ 50 messages / 100 KB).
            retrieval_context: Structured AKB payload (≤ 50 KB).
            budget_ms: Soft wall-clock cap for the executor run. Clamped
                by the upstream to ``[1000, 240000]``; out-of-range
                values return 400 at request-validation time.
            user_id: Per-request user identity. Sent as ``X-User-ID``; not
                part of the request body.

        Returns:
            ``Result[ActionResult, ThinkyActionsError]`` — parsed response
            body or a structured error. Non-200 responses always land in
            the error arm; the tool wrapper decides how to surface them.
        """
        body: dict[str, Any] = {
            "skill": skill,
            "prompt": prompt,
            "conversation_id": conversation_id,
            "params": params or {},
        }
        if content is not None:
            body["content"] = content
        if conversation_history:
            body["conversation_history"] = conversation_history
        if retrieval_context is not None:
            body["retrieval_context"] = retrieval_context
        if budget_ms is not None:
            body["budget_ms"] = budget_ms

        headers = self._build_headers(user_id=user_id)

        started = time.perf_counter()
        result = await self._request(
            "POST",
            "/api/v1/execute_lra",
            headers=headers,
            json=body,
        )
        latency_ms = int((time.perf_counter() - started) * 1000)

        if not is_success(result):
            logger.warning(
                "thinky_actions_execute_failed",
                skill=skill,
                conversation_id=conversation_id,
                error_code=result.error.code,
                status_code=result.error.status_code,
                latency_ms=latency_ms,
            )
            return failure(result.error)

        try:
            payload = result.value.json()
            action = ActionResult.model_validate(payload)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "thinky_actions_execute_parse_error",
                skill=skill,
                error=str(exc)[:200],
                latency_ms=latency_ms,
            )
            return failure(
                ThinkyActionsError(
                    code="invalid_response",
                    message=f"Could not parse ActionResult: {exc}",
                )
            )

        logger.info(
            "thinky_actions_execute_ok",
            skill=skill,
            conversation_id=conversation_id,
            action_run_id=action.action_run_id,
            status=action.status,
            latency_ms=action.latency_ms or latency_ms,
        )
        return success(action)

    async def skills_edit(
        self,
        *,
        prior_plan_id: str,
        change_request: str,
        conversation_id: str,
        user_id: str | None = None,
    ) -> Result[ActionResult, ThinkyActionsError]:
        """Dispatch an iteration on a previously-generated plan.

        Spec 024 Track B endpoint: ``POST /api/v1/skills/edit``. The
        thinky-actions side loads the plan referenced by
        ``prior_plan_id``, runs the patcher LLM call, applies the JSON
        Patch ops, re-validates, re-renders, and persists a new
        revision whose ``parent_plan_id`` chains to the prior. The
        response shape mirrors ``execute_lra`` so downstream consumers
        (tool_node, finalize) handle iteration and generation
        identically.

        Errors map to the contract's taxonomy: 422 ``low_confidence_patch``
        on vague requests, 422 ``patch_validation_failed`` on schema
        breach after retry, 422 ``schema_version_incompatible`` on
        forward-incompatible plan, 404 ``plan_not_found``, 403
        ``plan_authz_denied`` (cross-thread).
        """
        body: dict[str, Any] = {
            "prior_plan_id": prior_plan_id,
            "change_request": change_request,
            "conversation_id": conversation_id,
        }
        headers = self._build_headers(user_id=user_id)

        started = time.perf_counter()
        result = await self._request(
            "POST",
            "/api/v1/skills/edit",
            headers=headers,
            json=body,
        )
        latency_ms = int((time.perf_counter() - started) * 1000)

        if not is_success(result):
            logger.warning(
                "thinky_actions_skills_edit_failed",
                prior_plan_id=prior_plan_id,
                conversation_id=conversation_id,
                error_code=result.error.code,
                status_code=result.error.status_code,
                latency_ms=latency_ms,
            )
            return failure(result.error)

        try:
            payload = result.value.json()
            action = ActionResult.model_validate(payload)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "thinky_actions_skills_edit_parse_error",
                prior_plan_id=prior_plan_id,
                error=str(exc)[:200],
                latency_ms=latency_ms,
            )
            return failure(
                ThinkyActionsError(
                    code="invalid_response",
                    message=f"Could not parse ActionResult: {exc}",
                )
            )

        logger.info(
            "thinky_actions_skills_edit_ok",
            prior_plan_id=prior_plan_id,
            conversation_id=conversation_id,
            new_plan_id=getattr(action.artifact, "plan_id", None) if action.artifact else None,
            status=action.status,
            latency_ms=action.latency_ms or latency_ms,
        )
        return success(action)
