"""Query-related API endpoints.

Handles:
- /api/internal/query - Standard retrieval query
- /api/internal/query/debug - Debug trace query

Note: For streaming responses, use the AG-UI /copilot endpoint.
"""

import json
import time
import traceback
from typing import Any

import httpx
import litellm.exceptions
import structlog
from fastapi import APIRouter, HTTPException, Response, status
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage

from ...graph.state import UserContext as StateUserContext
from ...graph.state import create_initial_state
from ...observability import (
    create_graph_config,
    get_current_span_id,
    set_span_attributes,
    with_trace_context,
)
from ...tools import get_tool_registry
from ...tools.registry.models import ToolCategory
from ..dependencies import get_graph
from ..helpers import (
    coerce_message_text,
    create_app_context,
    generate_conversation_id,
    safe_serialize,
    strip_agent_metadata_text,
)
from ..models import (
    DebugResponse,
    DebugStep,
    ErrorResponse,
    QueryMetadata,
    QueryRequest,
    QueryResponse,
    SourceInfo,
    UserContext,
)

logger = structlog.get_logger()

router = APIRouter(prefix="/internal", tags=["query"])


def _resolve_tools_for_request(request: QueryRequest) -> list[dict]:
    """Resolve effective tools for a query request.

    Behavior:
    - ``request.tools is None`` -> auto-enable all non-internal tools so the
      agent can leverage every data paradigm (retrieval, web search, utilities).
    - ``request.tools == []`` -> explicit direct-response mode (no tools).
    - otherwise -> use caller-provided AG-UI tool list as-is.
    """
    if request.tools is not None:
        return request.tools

    registry = get_tool_registry()
    query_lower = request.query.lower()
    wants_personal_docs = any(
        marker in query_lower
        for marker in (
            "my document",
            "my documents",
            "my file",
            "my files",
            "uploaded file",
            "uploaded document",
            "personal rag",
        )
    )

    visible_tool_ids: list[str] = []
    for meta in registry.list_all():
        if not meta.is_visible_to_frontend:
            continue
        if meta.category == ToolCategory.PERSONAL and not wants_personal_docs:
            continue
        visible_tool_ids.append(meta.id)

    tools = [{"name": tool_id, "enabled": True} for tool_id in visible_tool_ids]

    logger.debug(
        "query_auto_tools_resolved",
        count=len(tools),
        tool_ids=visible_tool_ids,
    )
    return tools


def _extract_answer_from_state(final_state: dict) -> str:
    """Extract the final text answer from the last AI message.

    In the ReAct architecture, the answer is the content of the last
    AIMessage that doesn't contain tool_calls.

    Handles both string ``content`` and the list-of-content-blocks form
    returned by Anthropic Claude (extended thinking). See
    :func:`coerce_message_text` for the flattening rules.
    """
    for msg in reversed(final_state.get("messages", [])):
        if isinstance(msg, AIMessage):
            if hasattr(msg, "tool_calls") and msg.tool_calls:
                continue
            text = coerce_message_text(msg.content)
            if text and text.strip():
                return strip_agent_metadata_text(text)
    return ""


async def _maybe_clamp_for_strict_persona(
    *,
    answer: str,
    question: str,
    user_context: UserContext | None,
) -> str:
    """Apply server-side strict-persona enforcement to the visible answer.

    No-op when:
      - ``user_context`` is None or carries no ``template_prompt``;
      - persona text doesn't match a canonical strict pattern;
      - ``persona.strict_enforcement.enabled`` is False (feature flag).

    Failures inside the classifier degrade to ESCAPE with a generic
    reason — never raise — so the API surface never fails a turn over
    a clamp hiccup. Trace span attributes record the clamp decision
    for observability.
    """
    template_prompt = (user_context.template_prompt if user_context else "") or ""
    if not template_prompt:
        return answer
    from ...persona.strict_enforcement import clamp_final_answer

    result = await clamp_final_answer(
        answer=answer,
        template_prompt=template_prompt,
        question=question,
    )
    if result.applied:
        from ...observability.attributes import add_node_attributes

        add_node_attributes(
            "persona_strict_enforcement",
            **{
                "persona.strict.applied": True,
                "persona.strict.verdict": result.verdict or "",
                "persona.strict.classifier_path": result.classifier_path or "",
                "persona.strict.original_length": result.original_length,
                "persona.strict.clamped_length": len(result.text),
            },
        )
    return result.text


def _extract_sources_from_messages(messages: list[BaseMessage]) -> list[SourceInfo]:
    """Extract source documents from ToolMessages.

    In the ReAct architecture, retrieval results are returned as ToolMessages.
    This function parses those messages to extract source information.

    Args:
        messages: List of conversation messages

    Returns:
        List of SourceInfo objects extracted from ToolMessages
    """
    sources: list[SourceInfo] = []
    ref_counter = 1

    for msg in messages:
        if not isinstance(msg, ToolMessage):
            continue

        content = msg.content
        if not content:
            continue

        # Try to parse as JSON (tool results are often JSON-encoded)
        try:
            if isinstance(content, str):
                # Handle different formats of tool results
                # Format 1: JSON array of results
                # Format 2: JSON object with "results" key
                # Format 3: Plain text (from older tool implementations)
                data = json.loads(content)

                # If it's a list of results
                if isinstance(data, list):
                    for item in data:
                        if isinstance(item, dict) and "content" in item:
                            sources.append(
                                SourceInfo(
                                    ref=ref_counter,
                                    id=_as_source_id(
                                        item.get("id", item.get("chunk_id")),
                                        f"source-{ref_counter}",
                                    ),
                                    content=item.get("content", "")[
                                        :500
                                    ],  # Truncate for API response
                                    source=item.get("source", msg.name or "unknown"),
                                    score=_as_score(
                                        item.get("score", item.get("relevance_score", 0.0))
                                    ),
                                    metadata=item.get("metadata", {}),
                                )
                            )
                            ref_counter += 1

                # If it's an object with results key
                elif isinstance(data, dict) and "results" in data:
                    for item in data["results"]:
                        if isinstance(item, dict) and "content" in item:
                            sources.append(
                                SourceInfo(
                                    ref=ref_counter,
                                    id=_as_source_id(
                                        item.get("id", item.get("chunk_id")),
                                        f"source-{ref_counter}",
                                    ),
                                    content=item.get("content", "")[:500],
                                    source=item.get("source", msg.name or "unknown"),
                                    score=_as_score(
                                        item.get("score", item.get("relevance_score", 0.0))
                                    ),
                                    metadata=item.get("metadata", {}),
                                )
                            )
                            ref_counter += 1

        except (json.JSONDecodeError, TypeError, ValueError):
            # If not valid JSON, try to extract from plain text
            # Some tools return plain text content
            if isinstance(content, str) and len(content) > 10:
                # Use the tool message itself as a source
                sources.append(
                    SourceInfo(
                        ref=ref_counter,
                        id=f"tool-{msg.name or 'unknown'}-{ref_counter}",
                        content=content[:500],
                        source=msg.name or "unknown",
                        score=0.0,
                        metadata={},
                    )
                )
                ref_counter += 1

    return sources


def _as_source_id(value: object, default: str) -> str:
    """Normalize potential source IDs to string."""
    if value is None:
        return default
    return str(value)


def _as_score(value: object) -> float:
    """Normalize unknown score values safely."""
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0


@router.post(
    "/query",
    response_model=QueryResponse,
    responses={
        503: {"model": ErrorResponse, "description": "Knowledge base unavailable"},
        500: {"model": ErrorResponse, "description": "Internal server error"},
    },
    summary="Execute retrieval query",
    description="Execute a retrieval query and generate an answer.",
)
async def query(request: QueryRequest, response: Response) -> QueryResponse:
    """Execute a retrieval query and return the generated answer."""
    start_time = time.perf_counter()
    conversation_id = request.conversation_id or generate_conversation_id()

    effective_tools = _resolve_tools_for_request(request)

    logger.info(
        "query_request",
        query=request.query[:50],
        tools=effective_tools,
        conversation_id=conversation_id,
        is_new_conversation=request.conversation_id is None,
    )

    try:
        user_context = None
        if request.user_context:
            user_context = StateUserContext(
                user_id=request.user_context.user_id or "",
                department=request.user_context.department or "",
                role=request.user_context.role or "",
                template_prompt=request.user_context.template_prompt or "",
            )

        initial_state = create_initial_state(
            query=request.query,
            user_context=user_context,
            tools=effective_tools,
        )

        app_context = create_app_context(request)
        user_ctx = request.user_context
        config = create_graph_config(
            thread_id=conversation_id,
            user_id=user_ctx.user_id if user_ctx else None,
            department=user_ctx.department if user_ctx else None,
            role=user_ctx.role if user_ctx else None,
            model_override=request.model_override,
        )

        tags: list[str] = []
        if user_ctx and user_ctx.department:
            tags.append(f"dept:{user_ctx.department}")

        # Synthetic callers (CI golden suite, benchmarks) are tagged so their traces
        # can be filtered in Phoenix without losing LangGraph debug visibility.
        _is_synthetic = user_ctx and user_ctx.user_id in ("golden-suite", "ci-test", "benchmark")
        if _is_synthetic:
            tags.append("ci:golden-suite")

        graph = get_graph()
        async with with_trace_context(
            user_id=user_ctx.user_id if user_ctx else None,
            session_id=conversation_id,
            tags=tags if tags else None,
            metadata={"department": user_ctx.department}
            if user_ctx and user_ctx.department
            else None,
        ):
            set_span_attributes(
                user_id=user_ctx.user_id if user_ctx else None,
                session_id=conversation_id,
                tags=tags if tags else None,
                metadata={
                    "department": user_ctx.department if user_ctx and user_ctx.department else None,
                },
                input_value=request.query,
            )
            # Capture span ID before ainvoke — LangGraph's instrumentor can displace
            # the root span from the OTEL async context during graph execution.
            span_id = get_current_span_id()
            # Thread the per-request root span into configurable for
            # X-Trace-ID response header and lra_span_id on AI messages
            # (used by the feedback flow for Phoenix span annotation).
            # Note: cost_records uses correlation_id (X-Correlation-ID),
            # not this span — see finalize_node.
            if span_id:
                config.setdefault("configurable", {})["request_span_id"] = span_id

            final_state = await graph.ainvoke(initial_state, config=config, context=app_context)

            answer = _extract_answer_from_state(final_state)
            answer = await _maybe_clamp_for_strict_persona(
                answer=answer,
                question=request.query,
                user_context=request.user_context,
            )
            set_span_attributes(output_value=answer)
            if span_id:
                response.headers["X-Trace-ID"] = span_id

            # Trigger background evaluation (fire-and-forget)
            # Lazy import to avoid pulling heavy eval deps (ragas) at module level
            from ...evaluation.config import get_eval_settings
            from ...evaluation.online import extract_rag_sample, run_online_evaluation

            eval_settings = get_eval_settings()
            # FR-019: slash-driven skill turns produce artifact envelopes,
            # not grounded answers. Online-eval would score the agent's
            # synthetic narration ("here's your deck") against retrieved
            # contexts that aren't even in play and pollute the eval
            # dataset with spurious low-grounding annotations. Skip.
            skill_dispatch_turn = bool(final_state.get("was_skill_dispatch", False))
            if eval_settings.online_eval.enabled and not skill_dispatch_turn:
                eval_sample = extract_rag_sample(request.query, answer, final_state, span_id)
                from ..task_manager import get_task_manager

                get_task_manager().create_task(
                    run_online_evaluation(
                        eval_sample,
                        eval_settings.online_eval,
                        eval_settings=eval_settings,
                        total_cost_usd=float(
                            (final_state.get("execution_meta") or {}).get("total_cost_usd") or 0.0
                        ),
                    ),
                    name="online_eval",
                )
            elif skill_dispatch_turn:
                logger.debug("online_eval_skipped", reason="skill_dispatch")

        total_latency_ms = (time.perf_counter() - start_time) * 1000

        errors = final_state.get("errors", [])

        # Extract sources from ToolMessages for API response
        # This enables faithfulness evaluation which requires retrieved_contexts
        sources: list[SourceInfo] = []
        if request.include_sources:
            sources = _extract_sources_from_messages(final_state.get("messages", []))

        execution_meta = final_state.get("execution_meta", {})

        def _opt_float(value: Any) -> float | None:
            """Coerce ``value`` to a float, returning ``None`` on missing/invalid input."""
            if value is None:
                return None
            try:
                return float(value)
            except (TypeError, ValueError):
                return None

        metadata = QueryMetadata(
            total_latency_ms=float(
                execution_meta.get("total_latency_ms", round(total_latency_ms, 2))
            ),
            retrieval_latency_ms=float(execution_meta.get("retrieval_latency_ms", 0)),
            generation_latency_ms=float(execution_meta.get("generation_latency_ms", 0)),
            tokens_used=int(execution_meta.get("total_tokens", 0)),
            input_tokens=int(execution_meta.get("input_tokens", 0)),
            output_tokens=int(execution_meta.get("output_tokens", 0)),
            reasoning_tokens=int(execution_meta.get("reasoning_tokens", 0) or 0),
            total_cost_usd=float(execution_meta.get("total_cost_usd", 0.0) or 0.0),
            lra_cost_usd=float(execution_meta.get("lra_cost_usd", 0.0) or 0.0),
            thinky_cost_usd=float(execution_meta.get("thinky_cost_usd", 0.0) or 0.0),
            thinky_iterations=int(execution_meta.get("thinky_iterations", 0) or 0),
            retrieval_counts={
                "sources": int(execution_meta.get("source_count", len(sources))),
                "tool_rounds": int(execution_meta.get("tool_rounds", 0)),
            },
            source_count=int(execution_meta.get("source_count", len(sources))),
            tool_rounds=int(execution_meta.get("tool_rounds", 0)),
            max_tool_rounds=int(execution_meta.get("max_tool_rounds", 0)),
            intent_type=str(execution_meta.get("intent_type", "general")),
            intent_label=str(execution_meta.get("intent_label", "General Query")),
            grounding=str(execution_meta.get("grounding", "not_applicable")),
            grounding_score=_opt_float(execution_meta.get("grounding_score")),
            model_id=str(execution_meta.get("model_id", "")),
            model_display_name=str(execution_meta.get("model_display_name", "")),
            confidence=str(execution_meta.get("confidence", "unavailable")),
            confidence_score=_opt_float(execution_meta.get("confidence_score")),
            confidence_reason=str(execution_meta.get("confidence_reason", "")),
            cost_breakdown=list(execution_meta.get("cost_breakdown") or []),
        )

        if not answer and errors:
            answer = f"Unable to generate answer. Errors: {'; '.join(errors)}"

        logger.info(
            "query_complete",
            latency_ms=round(total_latency_ms, 2),
            has_answer=bool(answer),
            error_count=len(errors),
            conversation_id=conversation_id,
        )

        return QueryResponse(
            answer=answer or "Unable to generate answer.",
            conversation_id=conversation_id,
            sources=sources,
            metadata=metadata,
            errors=errors,
        )

    except litellm.exceptions.AuthenticationError as e:
        logger.error("query_auth_error", error=str(e), query=request.query[:50])
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="LLM authentication failed. Check API credentials.",
        ) from e

    except litellm.exceptions.RateLimitError as e:
        logger.warning("query_rate_limited", error=str(e), query=request.query[:50])
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="LLM rate limit exceeded. Please retry later.",
        ) from e

    except (httpx.ConnectError, httpx.TimeoutException) as e:
        logger.error("query_kb_connection_error", error=str(e), query=request.query[:50])
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Knowledge base unavailable. Please retry later.",
        ) from e

    except Exception as e:  # noqa: BLE001 - intentional safety net
        logger.error(
            "query_failed",
            error=str(e) or repr(e),
            error_type=type(e).__name__,
            traceback=traceback.format_exc(),
            query=request.query[:50],
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Internal server error. Please try again later.",
        ) from e


@router.post(
    "/query/debug",
    response_model=DebugResponse,
    responses={
        503: {"model": ErrorResponse, "description": "Knowledge base unavailable"},
        500: {"model": ErrorResponse, "description": "Internal server error"},
    },
    summary="Execute query with debug trace",
    description="Execute a query and return full step-by-step execution trace.",
)
async def query_debug(request: QueryRequest) -> DebugResponse:
    """Execute a retrieval query with full debug trace."""
    start_time = time.perf_counter()

    import os

    if os.environ.get("DEBUG_ENABLED", "").lower() not in ("1", "true"):
        raise HTTPException(status_code=403, detail="Debug endpoint disabled (set DEBUG_ENABLED=1)")

    errors: list[str] = []
    steps: list[DebugStep] = []

    conversation_id = request.conversation_id or generate_conversation_id()

    user_context = None
    if request.user_context:
        user_context = StateUserContext(
            user_id=request.user_context.user_id or "",
            department=request.user_context.department or "",
            role=request.user_context.role or "",
            template_prompt=request.user_context.template_prompt or "",
        )

    effective_tools = _resolve_tools_for_request(request)

    initial_state = create_initial_state(
        query=request.query,
        user_context=user_context,
        tools=effective_tools,
    )

    app_context = create_app_context(request)
    user_ctx = request.user_context
    config = create_graph_config(
        thread_id=conversation_id,
        user_id=user_ctx.user_id if user_ctx else None,
        department=user_ctx.department if user_ctx else None,
        role=user_ctx.role if user_ctx else None,
        model_override=request.model_override,
    )

    graph = get_graph()
    final_answer: str | None = None

    tags: list[str] = []
    if user_ctx and user_ctx.department:
        tags.append(f"dept:{user_ctx.department}")
    tags.append("debug")

    try:
        async with with_trace_context(
            user_id=user_ctx.user_id if user_ctx else None,
            session_id=conversation_id,
            tags=tags if tags else None,
            metadata={"department": user_ctx.department}
            if user_ctx and user_ctx.department
            else None,
        ):
            set_span_attributes(
                user_id=user_ctx.user_id if user_ctx else None,
                session_id=conversation_id,
                tags=tags if tags else None,
                metadata={
                    "department": user_ctx.department if user_ctx and user_ctx.department else None,
                    "debug": True,
                },
                input_value=request.query,
            )
            # Spec 022: propagate root span_id to finalize for cost-to-trace
            # correlation (same rationale as the sync /query endpoint).
            debug_span_id = get_current_span_id()
            if debug_span_id:
                config.setdefault("configurable", {})["request_span_id"] = debug_span_id
            async for event in graph.astream(
                initial_state,
                config=config,
                context=app_context,
                stream_mode="debug",
            ):
                step_num = event.get("step", 0)
                event_type = event.get("type", "unknown")
                payload = event.get("payload", {})
                timestamp = event.get("timestamp", "")

                if event_type == "task":
                    step = DebugStep(
                        step=step_num,
                        timestamp=timestamp,
                        type="task",
                        node_name=payload.get("name", "unknown"),
                        input=safe_serialize(payload.get("input")),
                    )
                    steps.append(step)

                elif event_type == "task_result":
                    result = payload.get("result", {})
                    step = DebugStep(
                        step=step_num,
                        timestamp=timestamp,
                        type="task_result",
                        node_name=payload.get("name", "unknown"),
                        result=safe_serialize(result),
                        error=payload.get("error"),
                    )
                    steps.append(step)

                    # Extract answer from agent node's final text response
                    node_name = payload.get("name", "")
                    if node_name in ("agent", "direct_response") and result:
                        messages = result.get("messages", [])
                        for msg in reversed(messages):
                            if isinstance(msg, AIMessage) and msg.content:
                                if not (hasattr(msg, "tool_calls") and msg.tool_calls):
                                    content = msg.content
                                    if isinstance(content, str):
                                        final_answer = content
                                    elif isinstance(content, list):
                                        final_answer = " ".join(str(part) for part in content)
                                    else:
                                        final_answer = str(content)
                                    break

            if final_answer:
                set_span_attributes(output_value=final_answer)

    except Exception as e:
        logger.error("debug_query_failed", error=str(e), error_type=type(e).__name__)
        errors.append(f"Execution error: {e}")

    total_latency_ms = (time.perf_counter() - start_time) * 1000

    return DebugResponse(
        conversation_id=conversation_id,
        query=request.query,
        steps=steps,
        final_answer=final_answer,
        total_steps=len(steps),
        total_latency_ms=round(total_latency_ms, 2),
        errors=errors,
    )
