"""LLM generation using LiteLLM + Instructor.

Model format examples:
- vertex_ai/gemini-2.5-flash (Vertex AI - default)
- gemini/gemini-2.5-flash (Gemini API)
- gpt-4o (OpenAI)
- claude-3-5-sonnet-20241022 (Anthropic)

Auth via env vars:
- Vertex AI: GOOGLE_CLOUD_PROJECT + GOOGLE_CLOUD_LOCATION + ADC (gcloud auth)
- Gemini: GEMINI_API_KEY
- OpenAI: OPENAI_API_KEY
- Anthropic: ANTHROPIC_API_KEY

Structured Output:
    Uses `instructor` library for reliable structured output with:
    - Automatic retry on validation failures
    - Schema enforcement via Pydantic
    - Returns typed Pydantic models directly
    - Works with all LiteLLM-supported models
"""

import logging
import time
from collections.abc import AsyncGenerator
from typing import Any, TypeVar

import instructor
import litellm
import structlog
from pydantic import BaseModel

from ..core.config import get_settings
from ..core.types import GenerationResult, RetrievalResult
from .prompts import (
    ANSWER_GENERATION_PROMPT,
    ANSWER_GENERATION_WITH_HISTORY_PROMPT,
    RAG_SYSTEM_PROMPT,
)

logger = structlog.get_logger()

T = TypeVar("T", bound=BaseModel)

_CLAUDE_SUBSTRINGS = ("claude",)


# Patterns for known-noisy LiteLLM warnings that we want to silence at the
# logging layer.  These are interop quirks (e.g. LangChain ↔ LiteLLM ↔
# Anthropic extended-thinking handshake on continuation tool-call rounds)
# that do NOT affect correctness — Claude still produces a correct answer,
# it just falls back to standard reasoning for that round.  Logging them at
# every iteration spams ops dashboards and obscures real warnings.
_LITELLM_LOG_FILTER_SUBSTRINGS: tuple[str, ...] = (
    # Emitted by litellm.llms.anthropic.chat.transformation when an
    # AIMessage with tool_calls is replayed without ``thinking_blocks``
    # in its content list.  Documented as expected behaviour upstream.
    "Dropping 'thinking' param",
)


class _LiteLLMNoiseFilter(logging.Filter):
    """Drop known-noisy LiteLLM warnings.

    See ``_LITELLM_LOG_FILTER_SUBSTRINGS`` for the rationale.  Applied
    once on first ``LLMGenerator._ensure_initialized()`` call to keep the
    install-time side effect contained.
    """

    def filter(self, record: Any) -> bool:  # noqa: D401 - logging API
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001 - never fail logging
            return True
        return not any(s in msg for s in _LITELLM_LOG_FILTER_SUBSTRINGS)


def _install_litellm_noise_filter() -> None:
    """Attach :class:`_LiteLLMNoiseFilter` to LiteLLM's loggers (idempotent)."""

    target_logger_names = (
        "LiteLLM",
        "litellm",
        "litellm.llms.anthropic.chat.transformation",
    )
    flt = _LiteLLMNoiseFilter()
    for name in target_logger_names:
        lg = logging.getLogger(name)
        # Avoid double-install on hot reloads.
        if not any(isinstance(f, _LiteLLMNoiseFilter) for f in lg.filters):
            lg.addFilter(flt)


# Cosmetic shutdown noise from LiteLLM's internal ``LoggingWorker`` after the
# FastAPI loop closes.  Representative records we need to drop:
#
#   Task was destroyed but it is pending!
#   task: <Task pending name='Task-2113' coro=<LoggingWorker._worker_loop()
#   running at /app/.venv/lib/python3.13/site-packages/litellm/litellm_core_utils/logging_worker.py:121>
#
#   Task was destroyed but it is pending!
#   task: <Task pending name='Task-5298' coro=<LoggingWorker._process_log_task()
#
#   coroutine 'Logging.async_success_handler' was never awaited
#
#   LoggingWorker error: task_done() called too many times
#
# They fire on every graceful shutdown / gunicorn worker recycle on the
# ``asyncio`` + ``litellm`` loggers and make real ERROR lines harder to grep.
# Suppression is flag-gated via ``settings.logging.suppress_litellm_shutdown_noise``.
_LITELLM_SHUTDOWN_NOISE_SUBSTRINGS: tuple[str, ...] = (
    "LoggingWorker._worker_loop",
    "LoggingWorker._process_log_task",
    "async_success_handler",
    "task_done() called too many times",
)


class _LiteLLMShutdownFilter(logging.Filter):
    """Drop cosmetic ``LoggingWorker._worker_loop`` shutdown records.

    Fail-open: any exception inside :meth:`filter` causes the record to be
    passed through so a filter bug can never hide real log output.
    """

    def filter(self, record: Any) -> bool:  # noqa: D401 - logging API
        try:
            msg = record.getMessage()
        except Exception:  # noqa: BLE001 - never fail logging
            return True
        try:
            return not any(s in msg for s in _LITELLM_SHUTDOWN_NOISE_SUBSTRINGS)
        except Exception:  # noqa: BLE001 - fail open
            return True


def _install_litellm_shutdown_filter() -> None:
    """Attach :class:`_LiteLLMShutdownFilter` to the loggers that emit the
    cosmetic shutdown record.  Idempotent on repeated install.

    ``asyncio`` is the real origin of the ``Task was destroyed`` line;
    ``py.warnings`` catches RuntimeWarnings (``coroutine
    'Logging.async_success_handler' was never awaited``) routed via
    ``logging.captureWarnings``; the LiteLLM-named loggers are defense
    in depth in case upstream routes the record through its own logger.
    """

    target_logger_names = (
        "LiteLLM",
        "litellm",
        "asyncio",
        "py.warnings",
    )
    flt = _LiteLLMShutdownFilter()
    for name in target_logger_names:
        lg = logging.getLogger(name)
        if not any(isinstance(f, _LiteLLMShutdownFilter) for f in lg.filters):
            lg.addFilter(flt)

    # Also suppress at the warnings layer — the logging filter only
    # catches records that already entered Python's ``logging`` module.
    # Some structlog / handler configurations format the warning text
    # before the filter sees it, so we belt-and-brace at the source.
    import warnings

    warnings.filterwarnings(
        "ignore",
        message=r".*async_success_handler.*",
        category=RuntimeWarning,
    )


def _uninstall_litellm_shutdown_filter() -> None:
    """Detach any :class:`_LiteLLMShutdownFilter` instances (test helper)."""

    for name in ("LiteLLM", "litellm", "asyncio", "py.warnings"):
        lg = logging.getLogger(name)
        for f in list(lg.filters):
            if isinstance(f, _LiteLLMShutdownFilter):
                lg.removeFilter(f)


# ``sys.unraisablehook`` chain slot for LiteLLM shutdown-noise suppression.
# The logging filter can drop records routed through Python's ``logging``
# module, but the ``Exception ignored in: <coroutine object
# LoggingWorker._worker_loop ...>`` lines are written directly to stderr by
# CPython's ``PyErr_WriteUnraisable`` during interpreter teardown when an
# orphan coroutine is garbage-collected.  The only way to suppress those is
# via :data:`sys.unraisablehook`.  We chain to any previous hook so we do not
# silence unrelated unraisables (e.g. real exceptions raised in ``__del__``).
_PREVIOUS_UNRAISABLEHOOK: Any = None
_UNRAISABLEHOOK_INSTALLED: bool = False


def _litellm_unraisablehook(unraisable: Any) -> None:
    """Drop LiteLLM-origin unraisables, delegate everything else.

    Matches on two signals and requires at least one to be LiteLLM-specific:
    - ``unraisable.object`` repr contains a known LoggingWorker / Logging
      coroutine name (covers GC of orphan coroutines created by
      ``ensure_initialized_and_enqueue``).
    - Traceback frame filename lives under
      ``litellm/litellm_core_utils/logging_worker.py`` or
      ``litellm/litellm_core_utils/litellm_logging.py`` (covers unraisables
      that bubble up from the worker's own internals at shutdown).

    Fail-open: any exception inside the match logic delegates to the previous
    hook so a bug here can never suppress a real unraisable.
    """

    try:
        obj_repr = repr(getattr(unraisable, "object", None))
        if any(s in obj_repr for s in _LITELLM_SHUTDOWN_NOISE_SUBSTRINGS):
            return

        tb = getattr(unraisable, "exc_traceback", None)
        while tb is not None:
            filename = getattr(getattr(tb, "tb_frame", None), "f_code", None)
            path = getattr(filename, "co_filename", "") or ""
            if (
                "litellm/litellm_core_utils/logging_worker.py" in path
                or "litellm/litellm_core_utils/litellm_logging.py" in path
            ):
                return
            tb = getattr(tb, "tb_next", None)
    except Exception:  # noqa: BLE001 - fail open
        pass

    prev = _PREVIOUS_UNRAISABLEHOOK
    if prev is not None and prev is not _litellm_unraisablehook:
        try:
            prev(unraisable)
        except Exception:  # noqa: BLE001 - never raise from unraisablehook
            pass


def _install_litellm_unraisablehook() -> None:
    """Install :func:`_litellm_unraisablehook` as ``sys.unraisablehook``.

    Idempotent: re-entry is a no-op.  The previous hook is captured so we
    delegate non-matching unraisables instead of swallowing them.
    """
    import sys

    global _PREVIOUS_UNRAISABLEHOOK, _UNRAISABLEHOOK_INSTALLED

    if _UNRAISABLEHOOK_INSTALLED:
        return

    current = sys.unraisablehook
    if current is _litellm_unraisablehook:
        _UNRAISABLEHOOK_INSTALLED = True
        return

    _PREVIOUS_UNRAISABLEHOOK = current
    sys.unraisablehook = _litellm_unraisablehook
    _UNRAISABLEHOOK_INSTALLED = True


def _uninstall_litellm_unraisablehook() -> None:
    """Restore the previous ``sys.unraisablehook`` (test helper)."""
    import sys

    global _PREVIOUS_UNRAISABLEHOOK, _UNRAISABLEHOOK_INSTALLED

    if not _UNRAISABLEHOOK_INSTALLED:
        return

    if sys.unraisablehook is _litellm_unraisablehook:
        sys.unraisablehook = _PREVIOUS_UNRAISABLEHOOK or sys.__unraisablehook__
    _PREVIOUS_UNRAISABLEHOOK = None
    _UNRAISABLEHOOK_INSTALLED = False


# LiteLLM module attributes that hold callback lists. These are the public
# surface that ``litellm.utils.function_setup`` (and env-var-driven auto-
# registration for Langfuse / Helicone / Logfire / Lunary / LangSmith /
# OpenTelemetry) append to on the first completion call. We clear every
# one of them so no background sink survives the init phase. ``hasattr``
# guards keep us forward-compatible as LiteLLM adds/removes attributes.
_LITELLM_CALLBACK_ATTRS: tuple[str, ...] = (
    "success_callback",
    "failure_callback",
    "async_success_callback",
    "async_failure_callback",
    "callbacks",  # unified list (newer LiteLLM versions)
    "input_callback",
    "service_callback",
)

# Environment variables whose presence causes LiteLLM to auto-append a
# built-in callback on first completion — bypassing the lists cleared by
# :func:`disable_litellm_telemetry_callbacks`. LRA deployments must not
# ship these (tracing goes through Phoenix + the LangChain instrumentor
# instead); the list lives here so ops/grep can find it when the cosmetic
# shutdown tracebacks resurface.
_LITELLM_AUTO_REGISTER_ENV_VARS: tuple[str, ...] = (
    "LANGFUSE_PUBLIC_KEY",
    "LANGFUSE_SECRET_KEY",
    "HELICONE_API_KEY",
    "LOGFIRE_TOKEN",
    "LUNARY_PUBLIC_KEY",
    "LANGSMITH_API_KEY",
    "SENTRY_DSN",
)


def disable_litellm_telemetry_callbacks() -> None:
    """Disable LiteLLM's built-in success/failure telemetry callbacks.

    LiteLLM ships an internal ``LoggingWorker`` (``litellm_core_utils/
    logging_worker.py``) that owns an async queue and fires success/failure
    hooks for each completion. With async web frameworks (FastAPI/uvicorn,
    gunicorn worker recycling) the worker routinely outlives the event loop
    it was created on — it emits the queued coroutines *after* the loop has
    been torn down, which surfaces as:

        Exception ignored in: <coroutine object LoggingWorker._worker_loop>
        RuntimeError: Event loop is closed
        Task was destroyed but it is pending!
          task: <Task pending name='Task-N' coro=<LoggingWorker._worker_loop()>>

    LRA does not consume any of LiteLLM's built-in telemetry sinks
    (Langfuse / Helicone / S3 / etc.); we trace via Phoenix + the LangChain
    instrumentor instead. So the root-cause fix is to flip the callback
    lists to empty at init-time — no queue, no worker, no shutdown race.

    The function clears **all** callback lists LiteLLM exposes (see
    ``_LITELLM_CALLBACK_ATTRS``), not just the four originally named in the
    brief, because newer LiteLLM versions ship a unified ``callbacks``
    list that some auto-registrations target instead of the legacy pair.

    .. warning::
        LiteLLM also **auto-appends** callbacks on the first completion
        call when specific env vars are set (see
        ``_LITELLM_AUTO_REGISTER_ENV_VARS``). That auto-registration runs
        *after* this helper, so a pod with e.g. ``LANGFUSE_PUBLIC_KEY`` in
        its env will see ``success_callback`` re-populated and the
        ``LoggingWorker`` restart. LRA deployments must not ship these
        env vars — we emit a warning log when any of them is detected so
        ops can catch a misconfigured env before the shutdown tracebacks
        return.

    Also flips ``litellm.suppress_debug_info`` (a separate but adjacent
    concern): it silences LiteLLM's own banner/help-URL printing on
    transport errors, which is not actionable in LRA (we surface real
    errors via Phoenix + structured logs) and contributes to the same
    ERROR-line pollution this fix targets.

    Safe to call multiple times (idempotent: we re-assign empty lists).
    Must run **before** the first ``litellm.acompletion(...)`` so the
    worker is never started in the first place. Called from both
    :meth:`LLMGenerator._ensure_initialized` and the app lifespan startup
    hook so every entry point (server, scripts, tests) is covered.
    """

    import os

    for attr in _LITELLM_CALLBACK_ATTRS:
        if hasattr(litellm, attr):
            setattr(litellm, attr, [])

    litellm.suppress_debug_info = True  # type: ignore[attr-defined]

    detected_env = [v for v in _LITELLM_AUTO_REGISTER_ENV_VARS if os.environ.get(v)]
    if detected_env:
        logger.warning(
            "litellm_auto_registration_env_detected",
            env_vars=detected_env,
            note=(
                "LiteLLM will auto-append a callback on first completion, "
                "restarting the LoggingWorker and reintroducing shutdown "
                "tracebacks. Unset these vars on LRA deployments."
            ),
        )
    else:
        logger.debug(
            "litellm_telemetry_callbacks_disabled",
            cleared_attrs=[a for a in _LITELLM_CALLBACK_ATTRS if hasattr(litellm, a)],
        )


def _needs_temperature_override(model: str, reasoning_effort: str) -> bool:
    """Claude requires ``temperature=1`` when extended thinking is active.

    LiteLLM maps ``reasoning_effort`` to Anthropic's adaptive thinking
    config, but the API rejects any temperature value other than 1 when
    thinking is enabled.  This helper lets callers detect the situation
    and patch the temperature before the request is sent.
    """
    if not reasoning_effort:
        return False
    model_lower = model.lower()
    return any(s in model_lower for s in _CLAUDE_SUBSTRINGS)


class LLMGenerator:
    """LLM generator using LiteLLM + Instructor for structured output."""

    def __init__(self) -> None:
        self._settings = get_settings().generation
        self._initialized = False
        self._vertex_kwargs: dict[str, str] = {}
        self._instructor_client: instructor.AsyncInstructor | None = None

    def _ensure_initialized(self) -> None:
        """Initialize LiteLLM and Instructor on first use."""
        if self._initialized:
            return

        import os

        litellm.set_verbose = False  # type: ignore[attr-defined]
        litellm.modify_params = True  # type: ignore[attr-defined]
        litellm.drop_params = True  # type: ignore[attr-defined]
        disable_litellm_telemetry_callbacks()
        _install_litellm_noise_filter()
        if get_settings().logging.suppress_litellm_shutdown_noise:
            _install_litellm_shutdown_filter()
            _install_litellm_unraisablehook()

        # Set Vertex AI config if using vertex_ai models
        if self._settings.model.startswith("vertex_ai/"):
            cfg = self._settings.google
            project = cfg.project or os.environ.get("GOOGLE_CLOUD_PROJECT", "")
            location = cfg.location or os.environ.get("GOOGLE_CLOUD_LOCATION", "")

            if project:
                litellm.vertex_project = project
                self._vertex_kwargs["vertex_project"] = project
            if location:
                litellm.vertex_location = location
                self._vertex_kwargs["vertex_location"] = location

            logger.info(
                "vertex_ai_configured",
                project=project or "(from ADC)",
                location=location,
            )

        # Initialize Instructor client for structured output
        self._instructor_client = instructor.from_litellm(
            litellm.acompletion,
            mode=instructor.Mode.JSON,
        )

        self._initialized = True
        logger.info("llm_ready", model=self._settings.model)

    async def generate(
        self,
        query: str,
        context: list[RetrievalResult | dict[str, Any]],
        system_prompt: str | None = None,
        conversation_history: str | None = None,
        model: str | None = None,
    ) -> GenerationResult:
        """Generate answer using RAG context."""
        self._ensure_initialized()
        start_time = time.perf_counter()

        effective_model = model or self._settings.model

        context_str = self._format_context(context)
        system_prompt = system_prompt or RAG_SYSTEM_PROMPT

        if conversation_history:
            user_message = ANSWER_GENERATION_WITH_HISTORY_PROMPT.format(
                history=conversation_history,
                context=context_str,
                query=query,
            )
        else:
            user_message = ANSWER_GENERATION_PROMPT.format(
                context=context_str,
                query=query,
            )

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_message},
        ]

        response = await litellm.acompletion(
            model=effective_model,
            messages=messages,
            temperature=self._settings.temperature,
            **self._vertex_kwargs,
        )

        latency_ms = (time.perf_counter() - start_time) * 1000
        answer = response.choices[0].message.content or ""
        tokens_used = getattr(response.usage, "total_tokens", 0) if response.usage else 0

        logger.info(
            "generation_complete",
            model=effective_model,
            latency_ms=round(latency_ms, 2),
            tokens=tokens_used,
        )

        # Extract source IDs - handle both dict and dataclass formats
        sources_used = [r["id"] if isinstance(r, dict) else r.id for r in context]

        return GenerationResult(
            answer=answer,
            sources_used=sources_used,
            tokens_used=tokens_used,
            latency_ms=latency_ms,
        )

    def _format_context(self, context: list[RetrievalResult | dict[str, Any]]) -> str:
        """Format context for LLM with numbered references and metadata tags.

        Uses [1], [2], etc. for cleaner citations in the generated answer.
        The number corresponds to the order in the sources array returned to the client.

        Handles both RetrievalResult dataclass objects and dicts (for serialization compat).
        """
        from ..tools.definitions._formatting import format_confidence_tag, format_metadata_line
        from ..tools.definitions._metadata import extract_vector_metadata_tags

        if not context:
            return "[No context available]"

        items = []
        for i, item in enumerate(context, 1):
            if isinstance(item, dict):
                score = item.get("score", 0.0)
                content = item.get("content", "")
                metadata = item.get("metadata", {})
            else:
                score = item.score
                content = item.content
                metadata = item.metadata if isinstance(item.metadata, dict) else {}

            header = f"[{i}] (relevance: {score:.2f})"

            tags: list[str] = []
            if isinstance(item, RetrievalResult):
                ct = format_confidence_tag(item)
                if ct:
                    tags.append(ct)
            if isinstance(metadata, dict):
                tags.extend(extract_vector_metadata_tags(metadata))

            meta_line = format_metadata_line(tags)
            if meta_line:
                items.append(f"{header}\n{meta_line}\n{content}")
            else:
                items.append(f"{header}\n{content}")

        return "\n\n".join(items)

    async def generate_stream(
        self,
        query: str,
        context: list[RetrievalResult | dict[str, Any]],
        conversation_history: str | None = None,
        system_prompt: str | None = None,
        model: str | None = None,
    ) -> AsyncGenerator[str]:
        """Generate with streaming for responsive token-by-token output.

        Args:
            query: User's question
            context: Retrieval results to use as context
            conversation_history: Formatted conversation history (optional)
            system_prompt: Custom system prompt (optional)
            model: Optional model override (defaults to configured model)

        Yields:
            Individual tokens as they are generated
        """
        self._ensure_initialized()

        effective_model = model or self._settings.model

        context_str = self._format_context(context)
        system_prompt = system_prompt or RAG_SYSTEM_PROMPT

        if conversation_history:
            user_message = ANSWER_GENERATION_WITH_HISTORY_PROMPT.format(
                history=conversation_history,
                context=context_str,
                query=query,
            )
        else:
            user_message = ANSWER_GENERATION_PROMPT.format(
                context=context_str,
                query=query,
            )

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_message},
        ]

        logger.info("generation_stream_start", model=effective_model)

        response = await litellm.acompletion(
            model=effective_model,
            messages=messages,
            temperature=self._settings.temperature,
            stream=True,
            **self._vertex_kwargs,
        )

        async for chunk in response:
            if chunk.choices and chunk.choices[0].delta.content:
                yield chunk.choices[0].delta.content

    async def generate_structured(
        self,
        response_model: type[T],
        prompt: str,
        system_prompt: str | None = None,
        max_tokens: int | None = None,
        temperature: float = 0.0,
        max_retries: int = 2,
        model: str | None = None,
        **kwargs: Any,
    ) -> T:
        """
        Generate structured output using Instructor.

        Benefits over native LiteLLM response_format:
        - Returns Pydantic model directly (not JSON string)
        - Automatic retry on validation failures
        - ~2.7x faster in benchmarks
        - Better error messages

        Args:
            response_model: Pydantic model class for the expected output
            prompt: The user prompt
            system_prompt: Optional system prompt
            max_tokens: Max tokens to generate. If None, no explicit cap is sent.
            temperature: Temperature (default: 0.0 for deterministic)
            max_retries: Retry attempts on validation failure (default: 2)
            model: Optional model override (defaults to configured model)
            **kwargs: Extra LiteLLM params (e.g. vertex_project, vertex_location)
                      that override the instance defaults.

        Returns:
            Instance of response_model populated with LLM response
        """
        self._ensure_initialized()

        effective_model = model or self._settings.model

        instructor_client = self._instructor_client
        if instructor_client is None:
            raise RuntimeError("Instructor client not initialized")

        messages: list[dict[str, str]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        logger.debug(
            "structured_generation_start",
            model=effective_model,
            response_model=response_model.__name__,
        )

        effective_temp = temperature
        effort = str(kwargs.get("reasoning_effort", ""))
        if _needs_temperature_override(effective_model, effort):
            effective_temp = 1.0

        request_kwargs: dict[str, Any] = {
            "model": effective_model,
            "messages": messages,  # type: ignore[arg-type]
            "response_model": response_model,
            "temperature": effective_temp,
            "max_retries": max_retries,
            **self._vertex_kwargs,
            **kwargs,
        }
        if max_tokens is not None:
            request_kwargs["max_tokens"] = max_tokens

        result = await instructor_client.chat.completions.create(**request_kwargs)

        logger.debug(
            "structured_generation_complete",
            response_model=response_model.__name__,
        )

        return result

    async def generate_structured_with_usage(
        self,
        response_model: type[T],
        prompt: str,
        system_prompt: str | None = None,
        max_tokens: int | None = None,
        temperature: float = 0.0,
        max_retries: int = 2,
        model: str | None = None,
        **kwargs: Any,
    ) -> tuple[T, dict[str, int]]:
        """Like :meth:`generate_structured` but also return token usage.

        Uses Instructor's ``create_with_completion`` under the hood so we can
        surface provider-reported token counts (``input_tokens`` +
        ``output_tokens`` + ``total_tokens``). This is only needed by nodes
        that run an auxiliary LLM outside the main agent stream (the parallel
        judge in :mod:`retrieval_agent.graph.nodes.judge`) — the main
        generation path picks up agent-side tokens via ``usage_metadata`` on
        returned ``AIMessage`` objects.

        When the provider does not report usage (e.g. a local mock) we
        gracefully return zeros so callers can still emit attributes
        unconditionally. Failures inside Instructor propagate to the caller
        exactly like :meth:`generate_structured`.

        Returns:
            Tuple of ``(model_instance, {"input_tokens", "output_tokens",
            "total_tokens"})``. Counts are always non-negative ``int``s.
        """
        self._ensure_initialized()

        effective_model = model or self._settings.model

        instructor_client = self._instructor_client
        if instructor_client is None:
            raise RuntimeError("Instructor client not initialized")

        messages: list[dict[str, str]] = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        effective_temp = temperature
        effort = str(kwargs.get("reasoning_effort", ""))
        if _needs_temperature_override(effective_model, effort):
            effective_temp = 1.0

        request_kwargs: dict[str, Any] = {
            "model": effective_model,
            "messages": messages,  # type: ignore[arg-type]
            "response_model": response_model,
            "temperature": effective_temp,
            "max_retries": max_retries,
            **self._vertex_kwargs,
            **kwargs,
        }
        if max_tokens is not None:
            request_kwargs["max_tokens"] = max_tokens

        result, completion = await instructor_client.chat.completions.create_with_completion(
            **request_kwargs
        )

        # LiteLLM normalises OpenAI-style ``usage`` onto all providers, but
        # the object may still be missing on mocks or on providers mid-rollout.
        usage_obj = getattr(completion, "usage", None)
        input_tokens = int(getattr(usage_obj, "prompt_tokens", 0) or 0)
        output_tokens = int(getattr(usage_obj, "completion_tokens", 0) or 0)
        total_tokens = int(getattr(usage_obj, "total_tokens", input_tokens + output_tokens) or 0)

        usage: dict[str, int] = {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": total_tokens,
        }

        logger.debug(
            "structured_generation_complete_with_usage",
            response_model=response_model.__name__,
            **usage,
        )

        return result, usage
