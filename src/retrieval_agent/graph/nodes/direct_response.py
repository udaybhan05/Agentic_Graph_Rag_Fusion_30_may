"""Direct response node – plain LLM completion when no tools are enabled.

Used when the frontend sends zero tools (all toggles off).  Bypasses
the agent (tool-calling) path entirely for a fast, cheap direct
completion with conversation history.

Streaming works identically to the agent node: ``ChatLiteLLM`` with
``streaming=True`` emits ``on_chat_model_stream`` events captured by
``ag-ui-langgraph`` as ``TEXT_MESSAGE_CONTENT``.
"""

from datetime import UTC, datetime
from typing import Any

import litellm.exceptions
import structlog
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langchain_litellm import ChatLiteLLM

from ...core.config import get_graph_config, get_settings
from ...core.messages import coerce_message_text, flatten_ai_message_content
from ..cross_session_memory import (
    format_memory_for_prompt,
    read_user_memory,
    resolve_runtime_store,
)
from ..state import RetrievalState
from .agent import _build_user_persona_instruction

logger = structlog.get_logger()


DIRECT_SYSTEM_PROMPT = (
    "You are a helpful, intelligent, and knowledgeable assistant. "
    "Answer questions thoroughly, accurately, and conversationally. "
    "Start with a direct answer, then expand with supporting details, context, and analysis. "
    "Write in a flowing, natural style that makes complex topics accessible. "
    "You have broad knowledge and can engage in general discussion, "
    "answer factual questions, help with reasoning, explain concepts in depth, and more.\n\n"
    "PERSONA PRECEDENCE: If a `<user_persona>` block appears later in this prompt and "
    "constrains output style, format, length, tone, or whether to include citations / "
    "disclaimers / follow-ups, follow the persona's constraints over the FORMATTING "
    "TOOLKIT defaults below. Safety, truthfulness, and refusal of unsafe content are "
    "NOT persona-overridable. When a persona constraint would force an untruthful "
    'answer (e.g. "YES or NO only" but the truthful answer is "it depends"), reply '
    "with one short sentence stating the conflict instead of fabricating a constrained "
    'answer. When the persona uses restrictive language ("only", "just", "exactly", '
    '"single", "no more than", "never explain") to cap the answer to a fixed shape, '
    "that cap is a HARD output budget — emit ONLY the constrained content. Do NOT lead "
    "with the persona-shaped token and then append a justification paragraph or "
    '"according to the document …" preface; the persona\'s restrictive word forbids the '
    "second paragraph.\n\n"
    "Adapt your tone and formatting to match the user's style and the complexity of their question. "
    "A casual question deserves a natural, conversational response. "
    "A complex analytical question deserves rich structure with headings, tables, and visual hierarchy. "
    "Never over-format a simple answer; never under-format a complex one.\n\n"
    "FORMATTING TOOLKIT (default when no persona overrides; use when appropriate, "
    "not mandatory for every response):\n"
    "- Emoji-prefixed section headings (📊 Overview, 🔍 Findings, 💡 Insights, 🎯 Recommendation) "
    "for visual scanning in longer responses.\n"
    "- Markdown tables for comparisons and structured data. "
    "Always include the GFM separator row: | --- | --- | — without it the table won't render.\n"
    "- Blockquotes ('> ') for key takeaways and important figures.\n"
    "- **Bold** for key terms, names, numbers. `Code` for technical terms and IDs.\n"
    "- Bullet lists for multi-point information. Paragraphs of 3-4 sentences max.\n"
    "- Horizontal rules (---) to separate major sections in longer responses.\n\n"
    "Never start with a heading — lead with a direct answer first."
)


def _build_document_messages(
    state: RetrievalState,
    *,
    target_provider: str = "anthropic",
) -> list[HumanMessage]:
    """Build multimodal HumanMessages from uploaded documents.

    Delegates to the shared implementation in the agent module. The
    ``target_provider`` is forwarded so the per-MIME content-block
    shape matches what the active provider's translation through
    ``ChatLiteLLM`` actually accepts.

    Args:
        state: Current graph state (may contain documents).
        target_provider: ``"anthropic"`` or ``"gemini"`` — caller passes
            the provider tag derived from the effective model.

    Returns:
        List of HumanMessages with multimodal content, or empty list.
    """
    from .agent import _build_document_messages

    documents = state.get("documents", [])
    return _build_document_messages(documents, target_provider=target_provider)


def _build_document_metadata(state: RetrievalState) -> HumanMessage | None:
    """Build lightweight metadata message for checkpoint persistence.

    Delegates to the shared implementation in the agent module.
    """
    from .agent import _build_document_metadata_message

    documents = state.get("documents", [])
    return _build_document_metadata_message(documents)


def _get_model_kwargs(
    effective_model: str = "", *, task_reasoning_effort: str = ""
) -> dict[str, Any]:
    """Build provider-specific model kwargs.

    LiteLLM maps ``reasoning_effort`` to the correct provider mechanism:
    - Gemini: ``thinkingConfig`` levels
    - Claude 4.6: ``output_config={"effort": ...}``

    Args:
        effective_model: The resolved model string.
        task_reasoning_effort: Per-task reasoning effort override.
            Falls back to the global ``generation.reasoning_effort`` when empty.
    """
    settings = get_settings().generation
    kwargs: dict[str, Any] = {}
    if settings.google.project:
        kwargs["vertex_project"] = settings.google.project
    if settings.google.location:
        kwargs["vertex_location"] = settings.google.location
    effort = task_reasoning_effort or settings.reasoning_effort
    if effort:
        kwargs["reasoning_effort"] = effort
    return kwargs


async def direct_response_node(
    state: RetrievalState,
    config: RunnableConfig,
    *,
    store: Any = None,
) -> dict[str, Any]:
    """Plain LLM completion without tools.

    Args:
        state: Current graph state with messages
        config: RunnableConfig for callback / streaming propagation

    Returns:
        Partial state update with the AI response message
    """
    messages = state.get("messages", [])

    # Extract a text-only query summary for logging (never the full base64).
    query_preview = ""
    for msg in reversed(messages):
        if isinstance(msg, HumanMessage):
            if isinstance(msg.content, str):
                query_preview = msg.content[:100]
            elif isinstance(msg.content, list):
                # Multimodal: extract only the text parts for preview
                text_parts = [
                    item.get("text", "")
                    for item in msg.content
                    if isinstance(item, dict) and item.get("type") == "text"
                ]
                query_preview = " ".join(text_parts)[:100]
            else:
                query_preview = str(msg.content)[:100] if msg.content else ""
            break

    # Compute model selection FIRST so we know the provider tag — the
    # per-MIME content-block shape depends on it (Anthropic's
    # ``document`` block vs Gemini's ``image_url``). Mirrors
    # ``agent_node``: only swap to Gemini when the upload has a MIME
    # Anthropic can't read natively (DOCX/XLSX/PPTX); PDF/image/text
    # keep direct_response_model.
    from .agent import _provider_for_model, has_anthropic_unsupported_mime

    gen_settings_early = get_settings().generation
    documents_for_turn = state.get("documents") or []
    has_unsupported_mime = has_anthropic_unsupported_mime(documents_for_turn)
    per_request_override = config.get("configurable", {}).get("model_override")
    doc_fallback = gen_settings_early.document_fallback_model if has_unsupported_mime else ""
    fallback_active = has_unsupported_mime and bool(doc_fallback) and not per_request_override
    # Precompute effective_model here (same rationale as fallback_active) so
    # the _make_result closure can access it safely from all code paths,
    # including except handlers that fire before the try body finishes.
    effective_model = (
        per_request_override
        or doc_fallback
        or gen_settings_early.direct_response_model
        or gen_settings_early.model
    )

    # Now that ``effective_model`` is known, build doc messages with the
    # right per-(MIME × provider) shape. The metadata message (no
    # base64) is always persisted for checkpoint trace regardless of
    # whether the LLM call succeeds.
    target_provider = _provider_for_model(effective_model)
    doc_messages = _build_document_messages(state, target_provider=target_provider)
    doc_metadata_msg = _build_document_metadata(state)

    def _make_result(
        ai_msg: AIMessage,
        errors: list[str] | None = None,
    ) -> dict[str, Any]:
        """Build the return dict.

        Persists the full document content blocks (PDF base64 / image
        data URL / inlined text) so follow-up turns have ground truth
        instead of just a filename marker. cache_control on PDF/image
        blocks lets Anthropic's prompt cache absorb the per-turn cost.
        See ``agent_node._make_result`` for the matching change.
        """
        msgs: list[AIMessage | HumanMessage] = []
        msgs.extend(doc_messages)
        if doc_metadata_msg is not None:
            msgs.append(doc_metadata_msg)
        msgs.append(ai_msg)
        result: dict[str, Any] = {"messages": msgs, "documents": []}
        if fallback_active:
            result["_model_fallback_reason"] = "document_attachment"
        if errors:
            result["errors"] = errors

        # --- Spec 022: cost tracking ---
        from ..cost_tracking import build_cost_entry, compute_llm_cost, infer_provider

        _em = effective_model
        usage = getattr(ai_msg, "usage_metadata", None) or {}
        _in_tok = usage.get("input_tokens", 0)
        _out_tok = usage.get("output_tokens", 0)
        # Pass ai_msg so compute_llm_cost can read the real model from
        # response_metadata + apply Anthropic prompt-cache discount.
        _cost, _csrc = compute_llm_cost(_em, _in_tok, _out_tok, ai_msg=ai_msg)
        _prov = infer_provider(_em)
        result["_cost_entries"] = [
            build_cost_entry(
                provider=_prov,
                model=_em,
                node_name="direct_response",
                input_tokens=_in_tok,
                output_tokens=_out_tok,
                cost_usd=_cost,
                cost_source=_csrc,
            )
        ]
        return result

    try:
        gen_settings = gen_settings_early

        # effective_model is precomputed before the try block (see above).
        effective_reasoning = (
            gen_settings.document_fallback_reasoning_effort
            if fallback_active and gen_settings.document_fallback_reasoning_effort
            else gen_settings.direct_response_reasoning_effort
        )
        if fallback_active:
            logger.info(
                "direct_response_document_fallback_model",
                configured_model=gen_settings.direct_response_model or gen_settings.model,
                fallback_model=doc_fallback,
                configured_reasoning_effort=gen_settings.direct_response_reasoning_effort,
                effective_reasoning_effort=effective_reasoning,
                document_count=len(state.get("documents") or []),
            )

        user_ctx = state.get("user_context") or {}
        logger.info(
            "direct_response_start",
            query=query_preview,
            message_count=len(messages),
            model=effective_model,
            template_id=user_ctx.get("template_id", "") or "(none)",
        )

        dr_model_kwargs = _get_model_kwargs(
            effective_model,
            task_reasoning_effort=effective_reasoning,
        )

        from ...generation.llm import _needs_temperature_override

        dr_temp = gen_settings.temperature
        if _needs_temperature_override(
            effective_model, dr_model_kwargs.get("reasoning_effort", "")
        ):
            dr_temp = 1.0

        chat_model = ChatLiteLLM(
            model=effective_model,
            temperature=dr_temp,
            max_tokens=gen_settings.max_tokens,
            streaming=True,
            model_kwargs=dr_model_kwargs,
        )

        # Build messages with full conversation history.
        # Pass through original HumanMessage objects as-is to preserve
        # multimodal content (image_url blocks) in their native format.
        persona = _build_user_persona_instruction(state)
        graph_cfg = get_graph_config()
        memory_cfg = graph_cfg.cross_session_memory
        memory_block = ""
        resolved_store = resolve_runtime_store(config, store)
        if memory_cfg.enabled and resolved_store is not None:
            user_id = user_ctx.get("user_id", "")
            if isinstance(user_id, str) and user_id.strip():
                memory = await read_user_memory(resolved_store, user_id)
                memory_block = format_memory_for_prompt(
                    memory,
                    max_preferences=memory_cfg.max_preferences_in_prompt,
                    forget_hint_enabled=memory_cfg.forget_hint_enabled,
                )
        date_ctx = (
            f"\n\nToday's date is "
            f"{datetime.now(UTC).strftime('%A, %B %d, %Y')}. "
            "Use this as the reference for all temporal reasoning."
        )
        system_content = DIRECT_SYSTEM_PROMPT + date_ctx + (persona or "") + memory_block
        lc_messages: list[SystemMessage | HumanMessage | AIMessage] = [
            SystemMessage(content=system_content),
        ]

        # Inject uploaded documents as multimodal HumanMessages
        if doc_messages:
            from .agent import _describe_documents_for_log

            logger.info(
                "direct_response_injecting_documents",
                document_count=len(state.get("documents", [])),
                documents=_describe_documents_for_log(state.get("documents") or []),
            )
            lc_messages.extend(doc_messages)

        lc_messages.extend(messages)  # type: ignore[arg-type]

        # ainvoke with streaming=True still fires on_chat_model_stream
        # callbacks that ag-ui-langgraph captures
        response = await chat_model.ainvoke(lc_messages, config=config)
        response = flatten_ai_message_content(response)  # type: ignore[arg-type]

        response_content = coerce_message_text(response.content)
        logger.info(
            "direct_response_complete",
            response_length=len(response_content),
            response_preview=response_content[:200] if response_content else "(empty)",
        )

        return _make_result(response)  # type: ignore[arg-type]

    except litellm.exceptions.ContextWindowExceededError as exc:
        logger.warning(
            "direct_response_context_window_exceeded",
            error=str(exc)[:200],
        )
        return _make_result(
            AIMessage(
                content=(
                    "The uploaded file is too large for me to process in a single request. "
                    "Gemini's context window is approximately 1 million tokens, but this "
                    "file exceeds that limit.\n\n"
                    "**What you can do:**\n"
                    "- Upload a smaller file (e.g. fewer pages, compressed images)\n"
                    "- Copy-paste the specific section you'd like me to analyze\n"
                    "- Ask about the file by name and I'll do my best without the full content"
                )
            ),
            errors=[f"Context window exceeded: {str(exc)[:200]}"],
        )

    except litellm.exceptions.BadRequestError as exc:
        error_str = str(exc)
        # Detect unsupported MIME type errors from Gemini
        if "mimeType" in error_str and "not supported" in error_str:
            logger.warning(
                "direct_response_unsupported_mime",
                error=error_str[:300],
            )
            return _make_result(
                AIMessage(
                    content=(
                        "The uploaded file format is not supported for direct processing. "
                        "Gemini only supports **PDF**, **images** (PNG, JPEG, GIF, WebP), "
                        "and **plain text** files as multimodal input.\n\n"
                        "**Unsupported formats** include DOCX, XLSX, PPTX, and other "
                        "Office documents.\n\n"
                        "**What you can do:**\n"
                        "- Convert the file to **PDF** and re-upload\n"
                        "- Copy-paste the content as plain text in the chat\n"
                        "- Export to a supported format first"
                    )
                ),
                errors=[f"Unsupported file format: {error_str[:200]}"],
            )
        # Other BadRequest errors (e.g. safety filters, invalid content)
        logger.error("direct_response_bad_request", error=error_str[:300])
        return _make_result(
            AIMessage(
                content="I encountered an error processing your request. "
                "The request was rejected by the model. Please try rephrasing "
                "or uploading a different file."
            ),
            errors=[f"Bad request: {error_str[:200]}"],
        )

    except (
        litellm.exceptions.RateLimitError,
        litellm.exceptions.APIConnectionError,
        litellm.exceptions.ServiceUnavailableError,
        litellm.exceptions.InternalServerError,
    ):
        # Transient – let LangGraph retry policy handle it
        raise

    except Exception as exc:  # noqa: BLE001
        error_msg = f"Direct response failed: {type(exc).__name__}: {exc}"
        logger.error("direct_response_error", error=str(exc), exc_info=True)
        return _make_result(
            AIMessage(content="I encountered an error processing your request."),
            errors=[error_msg],
        )
