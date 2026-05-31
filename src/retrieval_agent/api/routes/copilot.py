"""AG-UI Protocol endpoint for CopilotKit integration.

Design Decisions:
=================

1. Native AG-UI Protocol
   - Uses ag-ui-langgraph's LangGraphAgent for automatic event translation
   - Extends with ContextAwareLangGraphAgent for typed AppContext injection
   - Frontend uses native AG-UI fields: tools, context, state

2. Tool Enablement (Native AG-UI)
   - Frontend sends tools via `tools` array: [{name, description, parameters}]
   - AG-UI agent automatically populates state["tools"] and state["ag-ui"]["tools"]
   - Orchestrator reads from state["tools"] - no custom bridging needed
   - Strict mode: only tools in the request are available to the agent

3. Context Passing (Native AG-UI)
   - Frontend sends context via `context` array: [{description, value}]
   - AG-UI agent automatically populates state["ag-ui"]["context"]
   - Orchestrator reads from state["ag-ui"]["context"]

4. AppContext Injection
   - AppContext created from forwarded_props on each request
   - Injected via get_stream_kwargs override (LangGraph's context parameter)
   - Provides KB client, LLM generator, and user context to graph nodes

5. AG-UI Tool Call Events
   - All events emitted natively via ToolNode's awrap_tool_call hook
   - TOOL_CALL_START, TOOL_CALL_ARGS, TOOL_CALL_END, TOOL_CALL_RESULT
   - Converted to AG-UI protocol format by ag-ui-langgraph

Protocol Format:
    Input: RunAgentInput {
        thread_id, run_id, messages,
        tools: [{name, description, parameters}],  # Tools to enable
        context: [{description, value}],           # App context
        state: {},
        forwarded_props: {user_id, department, role}  # User context only
    }
    Output: SSE stream with AG-UI events (EventType enum)

Endpoints:
    POST /copilot        - Main agent invocation (SSE stream)
    GET  /copilot/tools  - Available tool definitions for frontend
    GET  /copilot/info   - Agent discovery for CopilotKit Runtime
    GET  /copilot/health - Health check
"""

import asyncio
import json
import time
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from datetime import UTC
from typing import Any

import structlog
from ag_ui.core import (
    BinaryInputContent,
    EventType,
    MessagesSnapshotEvent,
    StateSnapshotEvent,
    TextInputContent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    ToolCallEndEvent,
)
from ag_ui.core.types import RunAgentInput
from ag_ui.encoder import EventEncoder
from ag_ui_langgraph import LangGraphAgent
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
from langgraph.graph.state import CompiledStateGraph
from pydantic import BaseModel, Field, ValidationError

from ...core.config import InputValidationConfig, get_copilotkit_config, get_settings
from ...graph.checkpointer import create_thread_config, get_checkpointer
from ...graph.context import AppContext
from ...graph.nodes.agent import DOCUMENT_METADATA_MSG_NAME
from ...graph.nodes.reflect import CHECKPOINT_MSG_NAME
from ...graph.retrieval_graph import compile_retrieval_graph
from ...graph.store import get_store
from ...observability.decorators import with_trace_context
from ...observability.spans import get_current_span_id
from ..dependencies import get_kb_client, get_llm_generator
from ..helpers import strip_agent_metadata_text

logger = structlog.get_logger()

_AGENT_NAME = "retrieval-agent"
_AGENT_DESCRIPTION = "Graph-Enhanced RAG Agent with hybrid retrieval and tool execution"
_THREAD_ID_LOG_PREFIX = 8  # chars of thread_id shown in logs
_TITLE_MAX_CHARS = 100  # max chars for auto-generated conversation titles

_INTERNAL_MSG_NAMES: frozenset[str] = frozenset({CHECKPOINT_MSG_NAME, DOCUMENT_METADATA_MSG_NAME})

#: AG-UI event types whose successful emission means the user has already
#: seen actionable assistant content (or the run was declared finished).
#: After any of these has been yielded, a downstream ``ValueError`` —
#: typically a Pydantic snapshot serialization error or an ag-ui-langgraph
#: lifecycle cleanup glitch — must NOT be turned into the generic
#: ``"An error occurred processing your request."`` user-facing toast.
#: The user already has their answer; surfacing a late ``RUN_ERROR``
#: only confuses them and breaks the UX. See AI-635 / Jira AI-635.
_CONTENT_DELIVERED_EVENT_TYPES: frozenset[EventType] = frozenset(
    {
        EventType.TEXT_MESSAGE_END,
        EventType.MESSAGES_SNAPSHOT,
        EventType.RUN_FINISHED,
    }
)


class AgentMetadataStripper:
    """Strips ``<agent_metadata>…</agent_metadata>`` blocks from streamed text deltas.

    The agent is instructed to append a small XML tag with self-reported
    confidence / grounding to its final answer.  The tag is used by
    ``finalize_node`` for observability but must never reach the UI — the FE
    only displays the textual answer.

    This filter tracks one state machine per ``message_id``.  Because the tag
    can arrive split across many deltas we buffer any tail that could be a
    prefix of ``<agent_metadata>`` / ``</agent_metadata>`` until we are sure.
    """

    OPEN_TAG = "<agent_metadata>"
    CLOSE_TAG = "</agent_metadata>"

    def __init__(self) -> None:
        self._buffers: dict[str, str] = {}
        self._suppressing: dict[str, bool] = {}

    @staticmethod
    def _longest_partial_suffix(text: str, tag: str) -> int:
        """Return length of the longest suffix of *text* that is a prefix of *tag*."""
        max_check = min(len(text), len(tag) - 1)
        for size in range(max_check, 0, -1):
            if tag.startswith(text[-size:]):
                return size
        return 0

    def filter_delta(self, message_id: str, delta: str) -> str:
        """Process a streamed delta; return the portion safe to forward."""
        if not delta:
            return ""
        pending = self._buffers.pop(message_id, "") + delta
        suppressing = self._suppressing.get(message_id, False)
        output: list[str] = []

        while pending:
            if suppressing:
                close_idx = pending.find(self.CLOSE_TAG)
                if close_idx == -1:
                    keep = self._longest_partial_suffix(pending, self.CLOSE_TAG)
                    if keep:
                        self._buffers[message_id] = pending[-keep:]
                    pending = ""
                else:
                    pending = pending[close_idx + len(self.CLOSE_TAG) :]
                    suppressing = False
            else:
                open_idx = pending.find(self.OPEN_TAG)
                if open_idx == -1:
                    partial = self._longest_partial_suffix(pending, self.OPEN_TAG)
                    if partial:
                        output.append(pending[:-partial])
                        self._buffers[message_id] = pending[-partial:]
                    else:
                        output.append(pending)
                    pending = ""
                else:
                    output.append(pending[:open_idx])
                    pending = pending[open_idx + len(self.OPEN_TAG) :]
                    suppressing = True

        self._suppressing[message_id] = suppressing
        return "".join(output)

    def flush(self, message_id: str) -> str:
        """Called at TEXT_MESSAGE_END; returns any leftover safe text."""
        pending = self._buffers.pop(message_id, "")
        suppressing = self._suppressing.pop(message_id, False)
        return "" if suppressing else pending


# =============================================================================
# Input Validation
# =============================================================================
# Defense-in-depth limits for AG-UI protocol inputs.
# Limits are configurable via settings.yaml under copilotkit.validation.
# Note: For privilege escalation protection (department spoofing), the auth
# layer (API Gateway, JWT validation) should validate department against
# the authenticated user's actual permissions.


def _get_validation_config() -> InputValidationConfig:
    """Get validation config from settings."""
    return get_copilotkit_config().validation


# Read config once at module load time
_validation_config = _get_validation_config()


class ValidatedUserProps(BaseModel):
    """Validated and sanitized user properties from forwarded_props.

    Security Note:
        This provides defense-in-depth validation (length limits, type safety).
        However, the ``department`` field controls KB access filtering, so true
        authorization should happen at the auth layer (JWT claims, API Gateway).
        This model prevents injection attacks and DoS, but does NOT validate
        that the user is authorized for the claimed department.

    Fields:
        user_id: Unique identifier for tracing/monitoring
        department: Maps to allowed data sources (security-sensitive)
        role: Access level (user/admin) for future RBAC
        template_id: Optional prompt template UUID for analytics/logging
        template_prompt: Optional persona instructions injected into system prompt
    """

    user_id: str = Field(default="", max_length=_validation_config.max_user_id_length)
    department: str = Field(default="", max_length=_validation_config.max_department_length)
    role: str = Field(default="", max_length=_validation_config.max_role_length)
    template_id: str = Field(default="", max_length=_validation_config.max_template_id_length)
    template_name: str = Field(default="", max_length=_validation_config.max_template_name_length)
    template_prompt: str = Field(
        default="", max_length=_validation_config.max_template_prompt_length
    )


class ContextAwareLangGraphAgent(LangGraphAgent):
    """Extended LangGraphAgent with AppContext injection for typed dependencies.

    Extends LangGraphAgent to:
    - Inject typed AppContext into graph invocations
    - Bridge CopilotKit tool selection to backend orchestrator
    - Filter raw tool events that crash ag-ui-langgraph
    - Handle non-serializable context in schema generation
    """

    # Type annotations for inherited attributes (helps static analysis)
    graph: CompiledStateGraph
    _request_context: AppContext | None = None
    _yielded_text_msg_ids: set[str]
    _metadata_stripper: AgentMetadataStripper
    # AI-595 follow-up — server-side strict-persona enforcement.
    # When the active turn's persona is in scope (regex match on
    # ``template_prompt``), TEXT_MESSAGE_CONTENT deltas are buffered
    # (not streamed) and a single clamped delta is emitted at
    # TEXT_MESSAGE_END. This prevents the FE flash-and-erase that would
    # happen if we streamed the model's full text and then replaced it
    # via STATE_SNAPSHOT. Reset per run by ``run_with_context``.
    _strict_persona_active: bool
    _strict_persona_template_prompt: str
    _strict_persona_question: str
    _strict_persona_buffer: dict[str, list[str]]

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._yielded_text_msg_ids = set()
        self._metadata_stripper = AgentMetadataStripper()
        self._strict_persona_active = False
        self._strict_persona_template_prompt = ""
        self._strict_persona_question = ""
        self._strict_persona_buffer = {}

    def set_message_in_progress(self, run_id: str, data: Any) -> None:
        """Fix ag-ui-langgraph#910: parent uses ``.get(run_id, {})`` which
        returns the stored ``None`` (not the default) after a message completes,
        causing ``{**None, **data}`` → ``TypeError``.
        """
        current = self.messages_in_process.get(run_id) or {}
        merged: Any = {**current, **data}
        self.messages_in_process[run_id] = merged

    def get_schema_keys(self, config: Any) -> dict[str, list[str]]:
        """Override to handle non-serializable AppContext in context_schema.

        The parent implementation fails when AppContext contains HTTP clients
        (KnowledgeBaseClient, etc.) that can't be serialized to JSON Schema.
        We extract input/output schemas separately, handling failures gracefully.
        """
        constant_keys = ["messages", "tools"]
        default = {
            "input": constant_keys,
            "output": constant_keys,
            "config": [],
            "context": [],
        }

        # Try to get input schema
        input_keys: list[str] = []
        try:
            input_schema = self.graph.get_input_jsonschema(config)
            if "properties" in input_schema:
                input_keys = list(input_schema["properties"].keys())
        except Exception:
            pass

        # Try to get output schema (for STATE_SNAPSHOT events)
        output_keys: list[str] = []
        try:
            output_schema = self.graph.get_output_jsonschema(config)
            if "properties" in output_schema:
                output_keys = list(output_schema["properties"].keys())
        except Exception:
            pass

        # Config/context schema often fails due to non-serializable types - that's OK
        config_keys: list[str] = []
        try:
            context_schema = self.graph.get_context_jsonschema()
            if context_schema and "properties" in context_schema:
                config_keys = list(context_schema["properties"].keys())
        except Exception:
            pass

        # If we got schema keys, use them; otherwise use defaults
        if input_keys or output_keys:
            return {
                "input": [*input_keys, *constant_keys] if input_keys else constant_keys,
                "output": [*output_keys, *constant_keys] if output_keys else constant_keys,
                "config": config_keys,
                "context": [],
            }

        return default

    async def _handle_single_event(self, event: dict, state: dict) -> AsyncGenerator[Any]:
        """Filter raw tool events and guard against ag-ui-langgraph event lifecycle bugs.

        Handles three known issues in ag-ui-langgraph v0.0.24:

        1. Raw ``on_tool_end`` outputs from inner tools lack ``tool_call_id`` and
           crash the parent handler with ``AttributeError``.

        2. ``set_message_in_progress`` crashes with ``TypeError`` when
           ``messages_in_process[run_id]`` is ``None`` — fixed at source by
           our ``set_message_in_progress`` override (ag-ui#910).  The except
           handler below remains as a safety net for any other unexpected errors.

        3. Overlapping ``TEXT_MESSAGE_START`` events when ``on_chat_model_end``
           fails to emit ``TEXT_MESSAGE_END`` due to run_id mismatch from
           ``active_run["id"]`` clobbering on every event.

        The fix buffers events from the parent before yielding so that a crash
        mid-handler doesn't leave an orphaned ``TEXT_MESSAGE_START`` on the
        client.  Before yielding any ``TEXT_MESSAGE_START``, it:

        1. **Closes stale messages from previous iterations** whose
           ``messages_in_process`` entries were already cleaned up by the
           parent (cross-iteration orphans invisible to the dict loop).
        2. **Suppresses duplicate starts** (same message_id already active
           within the current iteration — caused by run_id clobbering).
        3. **Force-closes orphaned messages** still tracked in
           ``messages_in_process`` with a different message_id.

        ``_yielded_text_msg_ids`` tracks which message IDs the client has
        seen.
        """
        event_type = event.get("event", "unknown")

        if event_type == "on_tool_end":
            output = event.get("data", {}).get("output")
            if not hasattr(output, "tool_call_id"):
                return

        try:
            buffered: list[Any] = []
            async for result in super()._handle_single_event(event, state):
                buffered.append(result)

            suppress_duplicate_start: set[str] = set()

            for ev in buffered:
                if hasattr(ev, "type") and ev.type == EventType.TEXT_MESSAGE_START:
                    new_msg_id = getattr(ev, "message_id", None)

                    # Close text messages from previous agent iterations
                    # whose messages_in_process entries were already cleaned
                    # up by the parent (invisible to the loop below).
                    if new_msg_id:
                        stale = [mid for mid in self._yielded_text_msg_ids if mid != new_msg_id]
                        for old_msg_id in stale:
                            logger.info(
                                "closing_previous_iteration_text_message",
                                old_msg_id=old_msg_id,
                                new_msg_id=new_msg_id,
                            )
                            yield self._dispatch_event(
                                TextMessageEndEvent(
                                    type=EventType.TEXT_MESSAGE_END,
                                    message_id=old_msg_id,
                                )
                            )
                            self._yielded_text_msg_ids.discard(old_msg_id)

                    for run_id, mip in list(self.messages_in_process.items()):
                        if mip is not None and mip.get("id") and not mip.get("tool_call_id"):
                            msg_id = mip["id"]
                            if msg_id not in self._yielded_text_msg_ids:
                                logger.debug(
                                    "skipping_force_close_unsent_message",
                                    msg_id=msg_id,
                                    run_id=run_id,
                                )
                                self.messages_in_process[run_id] = None
                                continue

                            if msg_id == new_msg_id:
                                logger.debug(
                                    "suppressing_duplicate_text_message_start",
                                    msg_id=msg_id,
                                    run_id=run_id,
                                )
                                suppress_duplicate_start.add(msg_id)
                                self.messages_in_process[run_id] = None
                                continue

                            logger.warning(
                                "force_closing_orphaned_text_message",
                                orphaned_msg_id=msg_id,
                                new_msg_id=new_msg_id or "?",
                                run_id=run_id,
                            )
                            yield self._dispatch_event(
                                TextMessageEndEvent(
                                    type=EventType.TEXT_MESSAGE_END,
                                    message_id=msg_id,
                                )
                            )
                            self._yielded_text_msg_ids.discard(msg_id)
                            self.messages_in_process[run_id] = None
                    break  # only need to check once per batch

            for ev in buffered:
                ev_type = getattr(ev, "type", None)
                if ev_type == EventType.TEXT_MESSAGE_START:
                    msg_id = getattr(ev, "message_id", None)
                    if msg_id and msg_id in suppress_duplicate_start:
                        continue
                    if msg_id:
                        self._yielded_text_msg_ids.add(msg_id)
                    yield ev
                elif ev_type == EventType.TEXT_MESSAGE_CONTENT:
                    msg_id = getattr(ev, "message_id", None)
                    delta = getattr(ev, "delta", "") or ""
                    if msg_id:
                        safe = self._metadata_stripper.filter_delta(msg_id, delta)
                        if safe:
                            if self._strict_persona_active:
                                # AI-595 follow-up — buffer rather than stream
                                # so the FE never sees the unclamped paragraph
                                # before it's replaced by the clamped reply.
                                self._strict_persona_buffer.setdefault(msg_id, []).append(safe)
                            else:
                                yield TextMessageContentEvent(
                                    type=EventType.TEXT_MESSAGE_CONTENT,
                                    message_id=msg_id,
                                    delta=safe,
                                )
                    else:
                        yield ev
                elif ev_type == EventType.TEXT_MESSAGE_END:
                    msg_id = getattr(ev, "message_id", None)
                    if msg_id:
                        tail = self._metadata_stripper.flush(msg_id)
                        if self._strict_persona_active:
                            # Buffer the metadata-stripper tail too, then
                            # clamp the full buffered body and emit a single
                            # delta + END.
                            if tail:
                                self._strict_persona_buffer.setdefault(msg_id, []).append(tail)
                            buffered = "".join(self._strict_persona_buffer.pop(msg_id, []))
                            clamped_text = await self._clamp_strict_persona_text(buffered)
                            if clamped_text:
                                yield TextMessageContentEvent(
                                    type=EventType.TEXT_MESSAGE_CONTENT,
                                    message_id=msg_id,
                                    delta=clamped_text,
                                )
                        elif tail:
                            yield TextMessageContentEvent(
                                type=EventType.TEXT_MESSAGE_CONTENT,
                                message_id=msg_id,
                                delta=tail,
                            )
                        self._yielded_text_msg_ids.discard(msg_id)
                    yield ev
                else:
                    yield ev

        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "ag_ui_event_handler_error",
                error=str(exc),
                error_type=type(exc).__name__,
                event_type=event_type,
            )
            # If on_chat_model_end crashed, the TEXT_MESSAGE_END / TOOL_CALL_END
            # it was supposed to emit is lost.  Force-close any open messages
            # that the client has actually seen (has a tracked START).
            if event_type == "on_chat_model_end":
                for run_id, mip in list(self.messages_in_process.items()):
                    if mip is None:
                        continue
                    if mip.get("id") and not mip.get("tool_call_id"):
                        msg_id = mip["id"]
                        if msg_id not in self._yielded_text_msg_ids:
                            logger.debug(
                                "skipping_force_close_unsent_message_after_error",
                                msg_id=msg_id,
                                run_id=run_id,
                            )
                            self.messages_in_process[run_id] = None
                            continue
                        logger.info(
                            "force_closing_text_message_after_error",
                            message_id=msg_id,
                            run_id=run_id,
                        )
                        yield self._dispatch_event(
                            TextMessageEndEvent(
                                type=EventType.TEXT_MESSAGE_END,
                                message_id=msg_id,
                            )
                        )
                        self._yielded_text_msg_ids.discard(msg_id)
                        self.messages_in_process[run_id] = None
                    elif tc_id := mip.get("tool_call_id"):
                        logger.info(
                            "force_closing_tool_call_after_error",
                            tool_call_id=tc_id,
                            run_id=run_id,
                        )
                        yield self._dispatch_event(
                            ToolCallEndEvent(
                                type=EventType.TOOL_CALL_END,
                                tool_call_id=tc_id,
                            )
                        )
                        self.messages_in_process[run_id] = None

    async def _clamp_strict_persona_text(self, buffered_text: str) -> str:
        """Run the strict-persona clamp on a fully-buffered text reply.

        Called from the TEXT_MESSAGE_END branch when
        ``self._strict_persona_active`` is True. The buffered_text is
        the FULL model reply (with ``<agent_metadata>`` envelope already
        removed by the metadata stripper). We classify it via the
        regex+LLM tier and render the canonical persona-compliant
        token / escape sentence.

        Records a Phoenix span attribute for each clamp so the rate
        of clamps and the classifier-path mix are observable in
        production. Failures (classifier RPC error, etc.) downgrade to
        the buffered text unchanged so the user is never starved of a
        reply on a clamp hiccup.
        """
        if not buffered_text:
            return ""

        try:
            from ...persona.strict_enforcement import clamp_final_answer

            result = await clamp_final_answer(
                answer=buffered_text,
                template_prompt=self._strict_persona_template_prompt,
                question=self._strict_persona_question,
            )
        except Exception as exc:  # noqa: BLE001 — never starve the FE
            logger.warning(
                "strict_persona_clamp_failed_passthrough",
                error=str(exc)[:200],
                error_type=type(exc).__name__,
                buffered_chars=len(buffered_text),
            )
            return buffered_text

        if result.applied:
            try:
                from ...observability.attributes import add_node_attributes

                add_node_attributes(
                    "persona_strict_enforcement",
                    **{
                        "persona.strict.applied": True,
                        "persona.strict.verdict": result.verdict or "",
                        "persona.strict.classifier_path": result.classifier_path or "",
                        "persona.strict.original_length": result.original_length,
                        "persona.strict.clamped_length": len(result.text),
                        "persona.strict.surface": "copilot_sse",
                    },
                )
            except Exception:  # noqa: BLE001 — observability never blocks
                logger.debug("strict_persona_span_attr_failed", exc_info=True)

        return result.text

    async def prepare_stream(
        self,
        input: Any,  # noqa: A002 - must match parent signature
        agent_state: Any,
        config: Any,
    ) -> dict[str, Any] | None:
        """Prevent false-positive regeneration detection (ag-ui#706).

        The parent compares ``len(checkpoint_messages)`` vs
        ``len(frontend_messages)`` to detect regeneration.  Two things
        inflate the checkpoint count beyond what the frontend sends back:

        1. Internal messages (``system_reflect``, ``document_metadata``)
           that are stripped from ``MessagesSnapshotEvent``.
        2. ToolMessages and intermediate AIMessages that the AG-UI
           frontend client does not include in ``input.messages``.

        Fix (two layers):
        - Filter internal messages from checkpoint (fixes #1).
        - If count still mismatches, check whether the frontend's last
          HumanMessage ID exists in the checkpoint.  If it does NOT,
          this is a new message (not regeneration) — flatten checkpoint
          to the frontend's prior messages so the parent takes the
          normal "start" path.  If it DOES exist, it's genuine
          regeneration — let the parent handle it.

        Matches upstream PR #1099.  Can be simplified once merged.
        """
        from ag_ui_langgraph.utils import agui_messages_to_langchain
        from langchain_core.messages import HumanMessage as _HumanMessage
        from langchain_core.messages import SystemMessage as _SystemMessage

        original = agent_state.values.get("messages", [])
        thread_prefix = getattr(input, "thread_id", "")[:_THREAD_ID_LOG_PREFIX]

        # Layer 1: strip internal messages the frontend never sees
        visible = [m for m in original if getattr(m, "name", None) not in _INTERNAL_MSG_NAMES]

        # Layer 2: if visible count still exceeds frontend count,
        # check message IDs to distinguish new-message vs regeneration
        frontend_lc = agui_messages_to_langchain(input.messages or [])
        non_system = [m for m in frontend_lc if not isinstance(m, _SystemMessage)]

        if len(visible) > len(non_system):
            last_human = next(
                (m for m in reversed(frontend_lc) if isinstance(m, _HumanMessage)),
                None,
            )
            visible_ids = {getattr(m, "id", None) for m in visible}

            is_genuine_regenerate = (
                last_human is not None
                and last_human.id is not None
                and last_human.id in visible_ids
            )

            if not is_genuine_regenerate:
                # New message on an existing thread — not regeneration.
                # Replace checkpoint with frontend's prior messages so
                # len(prior) < len(non_system) → parent skips regeneration.
                visible = non_system[:-1] if non_system else []
                logger.debug(
                    "prepare_stream_false_regenerate_bypassed",
                    thread_id=thread_prefix,
                    checkpoint_count=len(original),
                    frontend_count=len(non_system),
                    effective_count=len(visible),
                )

        agent_state.values["messages"] = visible
        try:
            return await super().prepare_stream(
                input=input,
                agent_state=agent_state,
                config=config,
            )
        finally:
            agent_state.values["messages"] = original

    async def run_with_context(
        self,
        input_data: RunAgentInput,
        validated_props: ValidatedUserProps | None = None,
    ) -> AsyncGenerator[Any]:
        """Run the agent with AppContext injection.

        Native AG-UI Protocol Flow:
        - tools: AG-UI agent puts into state["tools"] and state["ag-ui"]["tools"]
        - context: AG-UI agent puts into state["ag-ui"]["context"]
        - Orchestrator reads from these state fields directly

        Args:
            input_data: AG-UI RunAgentInput with native tools/context/state
            validated_props: Pre-validated user props (avoids re-extraction)

        Yields:
            AG-UI events (TEXT_MESSAGE_*, TOOL_CALL_*, STATE_*, CUSTOM, etc.)
        """
        app_context = _create_app_context_from_input(input_data, validated_props)
        props = input_data.forwarded_props or {}

        # Extract tool names for logging
        tool_names = _extract_tool_names(input_data.tools)

        template_id = props.get("template_id", "")
        logger.debug(
            "copilot_request_received",
            user_id=props.get("user_id", ""),
            department=props.get("department", ""),
            template_id=template_id or "(none)",
            tools=tool_names,
            tool_count=len(tool_names),
            context_count=len(input_data.context or []),
            thread_id=input_data.thread_id,
        )

        # Store context for get_stream_kwargs injection
        self._request_context = app_context
        # Reset any leftover from a previous request (per-instance reuse).
        self._request_span_id = None
        # Capture wall-clock at request entry so finalize can stamp the
        # AI message with turn-start time (not finalize-time, which is
        # ~minutes off for long skill turns). Threaded via
        # ``configurable.request_started_at`` in get_stream_kwargs.
        from datetime import datetime as _dt

        self._request_started_at = _dt.now(UTC).isoformat()

        # AI-595 follow-up — server-side strict-persona enforcement.
        # When the persona text matches a canonical strict pattern,
        # buffer TEXT_MESSAGE_CONTENT deltas during streaming and emit a
        # single clamped delta at TEXT_MESSAGE_END. This prevents the FE
        # flash-and-erase that would happen if the model's full reply
        # streamed out and was then replaced via STATE_SNAPSHOT.
        from ...persona.strict_enforcement import is_strict_persona

        template_prompt_for_strict = (
            validated_props.template_prompt if validated_props else ""
        ) or ""
        question_for_strict = _extract_last_user_question(input_data)
        self._strict_persona_template_prompt = template_prompt_for_strict
        self._strict_persona_question = question_for_strict
        self._strict_persona_active = is_strict_persona(template_prompt_for_strict)
        self._strict_persona_buffer = {}
        if self._strict_persona_active:
            logger.info(
                "strict_persona_run_active",
                thread_id=input_data.thread_id,
                template_prompt_chars=len(template_prompt_for_strict),
            )

        # Build trace tags for Phoenix
        trace_tags: list[str] = ["copilot"]
        user_dept = props.get("department", "")
        if user_dept:
            trace_tags.append(f"dept:{user_dept}")

        try:
            # Wrap with trace context so Phoenix traces carry user/session metadata
            async with with_trace_context(
                user_id=props.get("user_id"),
                session_id=input_data.thread_id,
                tags=trace_tags,
                metadata={"department": user_dept} if user_dept else None,
            ):
                # Capture run_id → span_id for the feedback endpoint
                from ...observability.spans import get_current_span_id
                from .feedback import record_run_span

                span_id = get_current_span_id()
                if span_id and input_data.run_id:
                    record_run_span(input_data.run_id, span_id)
                # Spec 022 §contracts: stash root span_id so get_stream_kwargs
                # can thread it into configurable.request_span_id for
                # finalize_node / cost_records persistence.
                self._request_span_id = span_id

                # Inherited from LangGraphAgent base class
                # AG-UI agent handles tools/context → state mapping automatically
                async for event in self.run(input_data):  # type: ignore[attr-defined]
                    # Before RUN_FINISHED reaches the client, close any text
                    # messages still open due to run_id clobbering (Bug #1).
                    if (
                        hasattr(event, "type")
                        and event.type == EventType.RUN_FINISHED
                        and self._yielded_text_msg_ids
                    ):
                        for msg_id in list(self._yielded_text_msg_ids):
                            logger.info(
                                "closing_text_message_before_run_finished",
                                message_id=msg_id,
                            )
                            yield self._dispatch_event(
                                TextMessageEndEvent(
                                    type=EventType.TEXT_MESSAGE_END,
                                    message_id=msg_id,
                                )
                            )
                        self._yielded_text_msg_ids.clear()
                    yield event
        finally:
            self._request_context = None
            self._request_span_id = None

    def get_stream_kwargs(  # noqa: A002 - must match parent signature
        self,
        input: Any,  # noqa: A002 - must match parent signature
        subgraphs: bool = False,
        version: str = "v2",
        config: Any = None,
        context: Any = None,
        fork: Any = None,
    ) -> dict[str, Any]:
        """Override to inject our AppContext and debug callbacks."""
        kwargs = super().get_stream_kwargs(
            input=input,  # noqa: A002
            subgraphs=subgraphs,
            version=version,  # type: ignore[arg-type]
            config=config,
            context=context,
            fork=fork,
        )

        # Inject our typed AppContext if available from current request
        if hasattr(self, "_request_context") and self._request_context:
            kwargs["context"] = self._request_context

            # Bridge forwarded_props → state["user_context"]
            # AG-UI maps tools/context to state, but forwarded_props are NOT
            # mapped automatically.  Without this, tool_node_fn reads an empty
            # user_context and personal_rag fails with "No user_id".
            inp = kwargs.get("input")
            if isinstance(inp, dict):
                ctx = self._request_context
                user_context: dict[str, str] = {
                    "user_id": ctx.user_id,
                    "department": ctx.department,
                    "role": ctx.role,
                }
                template_id = ctx.metadata.get("template_id", "")
                template_name = ctx.metadata.get("template_name", "")
                template_prompt = ctx.metadata.get("template_prompt", "")
                if template_id:
                    user_context["template_id"] = template_id
                if template_name:
                    user_context["template_name"] = template_name
                if template_prompt:
                    user_context["template_prompt"] = template_prompt
                inp["user_context"] = user_context

        # Set recursion_limit to prevent infinite tool-calling loops (ReAct pattern)
        # Each cycle is 2 nodes (agent + tools), so 25 allows ~12 tool rounds
        from ...core.config import get_graph_config

        existing_config = kwargs.get("config", {}) or {}
        kwargs["config"] = {
            **existing_config,
            "recursion_limit": get_graph_config().recursion_limit,
        }

        # Thread the per-request root span_id into configurable for
        # lra_span_id on AI messages (feedback flow → Phoenix annotation).
        # Note: cost_records uses correlation_id (X-Correlation-ID),
        # not this span — see finalize_node. Captured before the
        # LangGraph instrumentor displaces the OTEL async context.
        request_span_id = getattr(self, "_request_span_id", None)
        request_started_at = getattr(self, "_request_started_at", None)
        if request_span_id or request_started_at:
            existing_config = kwargs.get("config", {}) or {}
            existing_configurable = dict(existing_config.get("configurable") or {})
            if request_span_id:
                existing_configurable["request_span_id"] = request_span_id
            if request_started_at:
                # Wall-clock turn-start, captured at /copilot request entry
                # in _register. finalize_node uses it as ``lra_created_at``
                # so history reload renders the assistant timestamp at
                # turn-start rather than finalize-time (~minutes later for
                # long skill turns).
                existing_configurable["request_started_at"] = request_started_at
            kwargs["config"] = {
                **existing_config,
                "configurable": existing_configurable,
            }

        # Inject debug callbacks if debug mode is enabled
        from ...core.debug_callback import get_debug_callbacks

        debug_callbacks = get_debug_callbacks()
        if debug_callbacks:
            existing_config = kwargs.get("config", {}) or {}
            existing_callbacks = existing_config.get("callbacks", []) or []
            kwargs["config"] = {
                **existing_config,
                "callbacks": existing_callbacks + debug_callbacks,
            }

        # Inject _graph_start_time for the finalize node's latency calculation
        graph_input = kwargs.get("input")
        if isinstance(graph_input, dict):
            graph_input["_graph_start_time"] = time.monotonic()

            # Stamp ``lra_created_at`` on the latest HumanMessage so
            # history reload renders user messages with their actual
            # send time (not ``new Date()`` at convert time, which makes
            # every prior turn look like it was just sent after a
            # refresh). Pre-existing kwargs are preserved; only stamps
            # when missing so re-run / regeneration doesn't rewrite the
            # original timestamp. Best-effort — wrapped so a malformed
            # message can never block the request.
            if request_started_at:
                try:
                    from langchain_core.messages import HumanMessage as _Human

                    msgs = graph_input.get("messages") or []
                    for i in range(len(msgs) - 1, -1, -1):
                        m = msgs[i]
                        if not isinstance(m, _Human) or getattr(m, "name", None):
                            continue
                        existing = m.additional_kwargs or {}
                        if existing.get("lra_created_at"):
                            break  # already stamped — preserve
                        msgs[i] = m.model_copy(
                            update={
                                "additional_kwargs": {
                                    **existing,
                                    "lra_created_at": request_started_at,
                                }
                            }
                        )
                        break
                except Exception:  # noqa: BLE001 — stamp is best-effort
                    logger.warning("user_msg_timestamp_stamp_failed", exc_info=True)

        return kwargs


def _extract_tool_names(tools: list[Any] | None) -> list[str]:
    """Extract tool names from AG-UI tools array for logging.

    Args:
        tools: AG-UI tools array (Tool objects or dicts with 'name' key)

    Returns:
        List of tool names
    """
    if not tools:
        return []

    names: list[str] = []
    for tool in tools:
        if isinstance(tool, str):
            names.append(tool)
        elif hasattr(tool, "name"):
            names.append(tool.name)
        elif isinstance(tool, dict) and "name" in tool:
            names.append(tool["name"])
    return names


def _extract_last_user_question(input_data: Any) -> str:
    """Extract the most recent user-text question from a RunAgentInput.

    Used by strict-persona enforcement: the Tier-2 LLM classifier
    needs the question to decide whether the model's free-text answer
    can collapse to YES/NO or has to use the escape sentence (e.g.
    a "Where?" question with persona "ANSWER ONLY YES OR NO" → ESCAPE).

    Returns the empty string when no user message is found — the
    classifier still works without the question, just slightly less
    accurate on borderline cases.
    """
    messages = getattr(input_data, "messages", None) or []
    for msg in reversed(messages):
        role = getattr(msg, "role", None) or (msg.get("role") if isinstance(msg, dict) else None)
        if role != "user":
            continue
        content = getattr(msg, "content", None)
        if content is None and isinstance(msg, dict):
            content = msg.get("content")
        if isinstance(content, str) and content.strip():
            return content
        if isinstance(content, list):
            text_parts: list[str] = []
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    text = block.get("text")
                    if isinstance(text, str):
                        text_parts.append(text)
            joined = " ".join(text_parts).strip()
            if joined:
                return joined
    return ""


def _get_all_tool_definitions() -> list[dict[str, Any]]:
    """Get executable tool definitions for the /tools endpoint.

    Returns tool definitions in AG-UI format. Excludes metadata-only
    entries (tool is None) because this list feeds CopilotKit which
    may attempt to invoke them.
    """
    from ...tools import get_tool_registry

    registry = get_tool_registry()
    tools = []

    for metadata in registry.list_all():
        if not metadata.is_visible_to_frontend:
            continue
        if not registry.is_executable(metadata.id):
            continue
        tools.append(
            {
                "name": metadata.id,
                "description": metadata.description,
                "parameters": {
                    "type": "object",
                    "properties": {},
                },
                "category": metadata.category,
            }
        )

    return tools


# AG-UI defines display-only message types (``ReasoningMessage``,
# ``ActivityMessage``) that the FE renders inline as thinking blocks /
# progress indicators. Some FE implementations replay these into the
# next turn's ``messages`` array, but ``ag_ui_langgraph.agui_messages_to_langchain``
# only knows the four classical roles (``user``/``assistant``/``system``/
# ``tool``) and raises ``ValueError("Unsupported message role: ...")``
# on anything else — which then surfaces to the user as a generic
# "An error occurred processing your request" and breaks every subsequent
# turn in the affected thread (observed across 3 distinct user threads
# in 7d, 10 retry attempts in 6 minutes on the worst-affected one).
#
# These are UI rendering artifacts, not load-bearing conversation state,
# so we drop them at the AG-UI boundary.
_DISPLAY_ONLY_MESSAGE_ROLES = frozenset({"reasoning", "activity"})


def _filter_display_only_messages(input_data: RunAgentInput) -> None:
    """Drop AG-UI display-only messages (``reasoning``, ``activity``).

    Mutates ``input_data.messages`` in place so downstream
    ``prepare_stream`` and the agent runner both see the filtered list.
    No-op when no messages match.
    """
    messages = input_data.messages or []
    if not messages:
        return

    filtered = [m for m in messages if getattr(m, "role", None) not in _DISPLAY_ONLY_MESSAGE_ROLES]
    dropped = len(messages) - len(filtered)
    if dropped > 0:
        logger.info(
            "filtered_display_only_messages",
            thread_id=input_data.thread_id,
            dropped_count=dropped,
            kept_count=len(filtered),
            roles=sorted(
                {
                    getattr(m, "role", "")
                    for m in messages
                    if getattr(m, "role", None) in _DISPLAY_ONLY_MESSAGE_ROLES
                }
            ),
        )
        input_data.messages = filtered


def _validate_input_bounds(input_data: RunAgentInput) -> None:
    """Validate AG-UI input bounds to prevent DoS attacks.

    Limits are read from settings.yaml under copilotkit.validation.

    Raises:
        HTTPException: If any input exceeds allowed limits
    """
    config = _get_validation_config()

    # Validate array sizes
    tools_count = len(input_data.tools or [])
    if tools_count > config.max_tools_per_request:
        logger.warning(
            "input_validation_failed",
            reason="too_many_tools",
            count=tools_count,
            max=config.max_tools_per_request,
        )
        raise HTTPException(
            status_code=400,
            detail=f"Too many tools ({tools_count}). Maximum allowed: {config.max_tools_per_request}",
        )

    context_count = len(input_data.context or [])
    if context_count > config.max_context_items:
        logger.warning(
            "input_validation_failed",
            reason="context_too_large",
            count=context_count,
            max=config.max_context_items,
        )
        raise HTTPException(
            status_code=400,
            detail=f"Context too large ({context_count} items). Maximum allowed: {config.max_context_items}",
        )

    # Validate thread_id length
    if input_data.thread_id and len(input_data.thread_id) > config.max_thread_id_length:
        logger.warning(
            "input_validation_failed",
            reason="thread_id_too_long",
            length=len(input_data.thread_id),
            max=config.max_thread_id_length,
        )
        raise HTTPException(
            status_code=400,
            detail=f"thread_id too long. Maximum allowed: {config.max_thread_id_length} characters",
        )


def _extract_validated_user_props(input_data: RunAgentInput) -> ValidatedUserProps:
    """Extract and validate user properties from forwarded_props.

    Provides defense-in-depth validation for user context fields.
    See ValidatedUserProps docstring for security notes.

    Args:
        input_data: The AG-UI RunAgentInput containing forwarded_props

    Returns:
        Validated user properties with safe defaults

    Raises:
        HTTPException: If validation fails (e.g., fields exceed max length)
    """
    raw_props = input_data.forwarded_props or {}

    try:
        return ValidatedUserProps(**raw_props)
    except ValidationError as e:
        # Strip the offending value from each error before logging or echoing
        # back: ``input`` carries the user-supplied string, which can be a
        # multi-KB persona body. Echoing it bloats the 400 response, leaks
        # potentially sensitive prompt content into the GBBE error path, and
        # blows up structured-log payloads. We keep loc / type / msg, which
        # are sufficient for the FE to render a field-level error.
        sanitized = [
            {
                "field": ".".join(str(p) for p in err.get("loc", ())),
                "type": err.get("type", ""),
                "msg": err.get("msg", ""),
            }
            for err in e.errors()
        ]
        logger.warning(
            "forwarded_props_validation_failed",
            errors=sanitized,
            thread_id=input_data.thread_id,
        )
        raise HTTPException(
            status_code=400,
            detail={
                "message": "Invalid forwarded_props",
                "errors": sanitized,
            },
        ) from e


def _create_app_context_from_input(
    input_data: RunAgentInput,
    validated_props: ValidatedUserProps | None = None,
) -> AppContext:
    """Create AppContext with dependencies and user context from AG-UI input.

    Args:
        input_data: The AG-UI RunAgentInput containing forwarded_props
        validated_props: Pre-validated user props (if None, extracts from input_data)

    Returns:
        AppContext with KB client, LLM generator, and user context
    """
    # Use pre-validated props if provided, otherwise extract with fallback truncation
    if validated_props is None:
        config = _get_validation_config()
        props = input_data.forwarded_props or {}
        # Fallback truncation using config limits (defense-in-depth)
        user_id = str(props.get("user_id", ""))[: config.max_user_id_length]
        department = str(props.get("department", ""))[: config.max_department_length]
        role = str(props.get("role", ""))[: config.max_role_length]
        template_id = str(props.get("template_id", ""))[: config.max_template_id_length]
        template_name = str(props.get("template_name", ""))[: config.max_template_name_length]
        template_prompt = str(props.get("template_prompt", ""))[: config.max_template_prompt_length]
    else:
        user_id = validated_props.user_id
        department = validated_props.department
        role = validated_props.role
        template_id = validated_props.template_id
        template_name = validated_props.template_name
        template_prompt = validated_props.template_prompt

    metadata: dict[str, str] = {}
    if template_id:
        metadata["template_id"] = template_id
    if template_name:
        metadata["template_name"] = template_name
    if template_prompt:
        metadata["template_prompt"] = template_prompt

    return AppContext(
        kb_client=get_kb_client(),
        llm_generator=get_llm_generator(),
        user_id=user_id,
        department=department,
        role=role,
        metadata=metadata,
    )


def _strip_checkpoint_messages(event: Any) -> Any:
    """Remove internal messages + ``<agent_metadata>`` blocks from AG-UI events.

    Strips ``HumanMessage`` types listed in ``_INTERNAL_MSG_NAMES`` before
    they reach the SSE stream.  They are persisted in the checkpoint but
    should not render as user bubbles in the frontend.

    Also removes ``<agent_metadata>…</agent_metadata>`` blocks from the text
    content of any AIMessage / message dict so the FE never sees them in the
    final ``MESSAGES_SNAPSHOT`` / ``STATE_SNAPSHOT``.

    These messages remain visible via ``GET /threads/{id}/state`` so
    downstream consumers (e.g. GlassBox FE) can read attachment metadata.
    """

    def _field(value: Any, *names: str) -> Any:
        """Read a field from a dict or Pydantic content model."""
        for name in names:
            if isinstance(value, dict) and name in value:
                return value[name]
            if not isinstance(value, dict) and hasattr(value, name):
                return getattr(value, name)
        return None

    def _parse_data_url(url: str) -> tuple[str, str] | None:
        """Return ``(mime_type, base64_data)`` for a data URL."""
        if not url.startswith("data:"):
            return None
        header, _, data = url.partition(",")
        if not data:
            return None
        mime_type = header.removeprefix("data:").split(";", 1)[0] or "application/octet-stream"
        return mime_type, data

    def _binary_part(
        *,
        mime_type: str | None = None,
        data: str | None = None,
        url: str | None = None,
        content_id: str | None = None,
        filename: str | None = None,
    ) -> BinaryInputContent | None:
        """Build FE-compatible AG-UI binary content if it has a usable source."""
        if url:
            parsed = _parse_data_url(url)
            if parsed:
                parsed_mime, parsed_data = parsed
                return BinaryInputContent(
                    mimeType=mime_type or parsed_mime,
                    data=parsed_data,
                    filename=filename,
                )
            return BinaryInputContent(
                mimeType=mime_type or "application/octet-stream",
                url=url,
                filename=filename,
            )
        if data:
            return BinaryInputContent(
                mimeType=mime_type or "application/octet-stream",
                data=data,
                filename=filename,
            )
        if content_id:
            return BinaryInputContent(
                mimeType=mime_type or "application/octet-stream",
                id=content_id,
                filename=filename,
            )
        return None

    def _normalise_snapshot_content_part(part: Any) -> TextInputContent | BinaryInputContent | None:
        """Coerce LangChain/provider media blocks to FE-compatible AG-UI parts.

        UAT currently uses an AG-UI client whose user-message schema accepts
        only ``text`` and legacy ``binary`` parts in ``MESSAGES_SNAPSHOT``.
        LangChain/provider round trips may leave ``image``, ``image_url`` or
        ``media`` blocks in checkpointed HumanMessages, so normalize them here
        before the SSE event is encoded.
        """
        if isinstance(part, str):
            return TextInputContent(text=part)

        part_type = _field(part, "type")
        filename = _field(part, "filename", "name")

        if part_type == "text":
            text = _field(part, "text")
            return TextInputContent(text=text if isinstance(text, str) else "")

        if part_type == "binary":
            return _binary_part(
                mime_type=_field(part, "mimeType", "mime_type") or "application/octet-stream",
                data=_field(part, "data"),
                url=_field(part, "url"),
                content_id=_field(part, "id"),
                filename=filename,
            )

        if part_type == "image_url":
            image_url = _field(part, "image_url")
            url = _field(image_url, "url") if image_url is not None else None
            if isinstance(image_url, str):
                url = image_url
            return _binary_part(
                mime_type=_field(image_url, "mimeType", "mime_type"),
                url=url,
                filename=filename,
            )

        source = _field(part, "source")
        if source is not None:
            source_type = _field(source, "type")
            mime_type = _field(source, "mimeType", "mime_type", "media_type") or _field(
                part, "mimeType", "mime_type", "media_type"
            )
            if source_type in {"data", "base64"}:
                return _binary_part(
                    mime_type=mime_type,
                    data=_field(source, "value", "data"),
                    filename=filename,
                )
            if source_type == "url":
                return _binary_part(
                    mime_type=mime_type,
                    url=_field(source, "value", "url"),
                    filename=filename,
                )

        if part_type in {"image", "audio", "video", "document", "media"}:
            return _binary_part(
                mime_type=_field(part, "mimeType", "mime_type", "media_type"),
                data=_field(part, "data"),
                url=_field(part, "url", "file_uri"),
                content_id=_field(part, "id"),
                filename=filename,
            )

        logger.debug(
            "dropping_unsupported_snapshot_content_part",
            part_type=part_type,
            part_class=type(part).__name__,
        )
        return None

    def _normalise_user_snapshot_content(content: Any) -> Any:
        """Ensure user snapshot content is ``str`` or ``text``/``binary`` parts only."""
        if not isinstance(content, list):
            return content

        normalised: list[TextInputContent | BinaryInputContent] = []
        mutated = False
        for part in content:
            new_part = _normalise_snapshot_content_part(part)
            if new_part is None:
                mutated = True
                continue
            if new_part is not part:
                mutated = True
            normalised.append(new_part)

        return normalised if mutated else content

    def _is_user_message(msg: Any) -> bool:
        role = _field(msg, "role")
        if role == "user":
            return True
        return type(msg).__name__ in {"HumanMessage", "HumanMessageChunk"}

    def _sanitise_payload(content: Any) -> Any:
        """Strip ``<agent_metadata>`` from a message ``content`` payload.

        Handles both ``str`` and the list-of-content-blocks shape returned
        by Anthropic Claude with extended thinking; the tag lives inside a
        ``text`` block in the latter case.
        """
        if isinstance(content, str):
            if "<agent_metadata>" in content.lower():
                return strip_agent_metadata_text(content)
            return content

        if isinstance(content, list):
            new_blocks: list[Any] = []
            mutated = False
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    text = block.get("text")
                    if isinstance(text, str) and "<agent_metadata>" in text.lower():
                        new_block = dict(block)
                        new_block["text"] = strip_agent_metadata_text(text)
                        new_blocks.append(new_block)
                        mutated = True
                        continue
                new_blocks.append(block)
            return new_blocks if mutated else content

        return content

    def _sanitise_message_content(msg: Any) -> None:
        """Strip metadata tag and normalize user content in place.

        The caller is responsible for ensuring ``msg`` is not shared with
        the live LangGraph state — see ``_clone_state_message`` below and
        the ``StateSnapshotEvent`` branch.  Mutating a shared
        ``BaseMessage`` corrupts state for every subsequent node (e.g.
        flips a multimodal user turn from LangChain ``image_url`` blocks
        back to AG-UI ``BinaryInputContent`` objects, which then crash
        the msgpack checkpoint serializer and the LLM provider — see
        AI-643).
        """
        content = getattr(msg, "content", None)
        if content is None:
            return
        try:
            cleaned = (
                _normalise_user_snapshot_content(content) if _is_user_message(msg) else content
            )
            cleaned = _sanitise_payload(cleaned)
            if cleaned is not content:
                msg.content = cleaned
        except Exception:  # noqa: BLE001 - best effort
            pass

    def _sanitise_message_dict(d: dict) -> None:
        content = d.get("content")
        if content is None:
            return
        cleaned = _normalise_user_snapshot_content(content) if _is_user_message(d) else content
        cleaned = _sanitise_payload(cleaned)
        if cleaned is not content:
            d["content"] = cleaned

    def _clone_state_message(m: Any) -> Any:
        """Return a snapshot-only copy of *m* safe to mutate.

        ``StateSnapshotEvent.snapshot["messages"]`` carries the same
        ``BaseMessage`` instances that LangGraph holds in its running
        state — ``ag_ui_langgraph.LangGraphAgent.get_state_snapshot``
        only filters dict keys, never deep-copies. Sanitising those
        messages in place therefore mutates the live graph state, with
        downstream consequences observed in AI-643:

        * The first STATE_SNAPSHOT fires between graph entry and the
          ``conversational_gate`` / ``agent`` nodes. We rewrite the
          user message's ``image_url`` blocks to legacy AG-UI
          ``BinaryInputContent`` for FE compatibility.
        * Every subsequent node now sees ``HumanMessage.content =
          [BinaryInputContent(...)]``. The LLM provider rejects that
          shape, and ormsgpack can't serialise it for the checkpointer.
        * The exception bubbles up to ``_stream_copilot_events``'s
          generic ``Exception`` handler, surfacing as the
          ``"An unexpected error occurred. Please try again."``
          RunErrorEvent the user sees.

        A *shallow* ``model_copy`` is sufficient — ``_sanitise_payload``
        and ``_normalise_user_snapshot_content`` build fresh content
        lists rather than mutating in place, so rebinding
        ``msg.content`` only on the clone leaves the live message's
        ``content`` reference intact. We avoid ``deep=True`` so the
        per-snapshot allocation cost stays bounded for large image
        base64 payloads — content is reused by reference until (and
        unless) one of the helpers actually rebinds it.
        """
        if isinstance(m, dict):
            return dict(m)
        if hasattr(m, "model_copy"):
            return m.model_copy()
        return m

    if isinstance(event, MessagesSnapshotEvent):
        if event.messages:
            filtered = [
                m for m in event.messages if getattr(m, "name", None) not in _INTERNAL_MSG_NAMES
            ]
            for m in filtered:
                _sanitise_message_content(m)
            event.messages = filtered
    elif isinstance(event, StateSnapshotEvent):
        snapshot = event.snapshot
        if isinstance(snapshot, dict) and "messages" in snapshot:
            sanitised: list[Any] = []
            for m in snapshot["messages"]:
                if isinstance(m, dict):
                    if m.get("name") in _INTERNAL_MSG_NAMES:
                        continue
                    m_copy = _clone_state_message(m)
                    _sanitise_message_dict(m_copy)
                    sanitised.append(m_copy)
                else:
                    if getattr(m, "name", None) in _INTERNAL_MSG_NAMES:
                        continue
                    m_copy = _clone_state_message(m)
                    _sanitise_message_content(m_copy)
                    sanitised.append(m_copy)
            snapshot["messages"] = sanitised
    return event


async def _upsert_conversation_metadata(
    thread_id: str | None,
    user_id: str,
    checkpointer: Any,
) -> None:
    """Fire-and-forget: upsert conversation_metadata after a successful run.

    Runs as an asyncio task so it never blocks the SSE response stream.
    Uses the shared async metadata pool (initialised in server.py lifespan)
    so the DB write is fully non-blocking with connection reuse and
    semaphore-based concurrency control.

    Only works with the postgres backend (metadata table lives in postgres).
    """
    if not thread_id:
        return

    from ..metadata_pool import execute_metadata, is_pool_available

    if not is_pool_available():
        return

    try:
        # Count messages and extract title from latest AI message
        config = create_thread_config(thread_id)
        tup = await checkpointer.aget_tuple(config)
        messages = (
            tup.checkpoint.get("channel_values", {}).get("messages", [])
            if tup and tup.checkpoint
            else []
        )
        msg_count = len(messages)
        channel_values = tup.checkpoint.get("channel_values", {}) if tup and tup.checkpoint else {}
        execution_meta = channel_values.get("execution_meta", {})

        # Extract title from the latest AIMessage content (first 100 chars)
        # This matches glass-box-be's finalizeResponse() behavior
        title = f"Chat {thread_id[:_THREAD_ID_LOG_PREFIX]}"
        from langchain_core.messages import AIMessage as _AIMessage

        from ..helpers import coerce_message_text as _coerce

        for msg in reversed(messages):
            if isinstance(msg, _AIMessage):
                text = _coerce(msg.content)
                if text and text.strip():
                    clean = strip_agent_metadata_text(text).strip()
                    if clean:
                        title = clean[:_TITLE_MAX_CHARS]
                        break

        has_execution_meta = isinstance(execution_meta, dict) and bool(execution_meta)
        run_entry: dict[str, Any] | None = None
        if has_execution_meta:
            run_entry = {
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "total_latency_ms": execution_meta.get("total_latency_ms"),
                "retrieval_latency_ms": execution_meta.get("retrieval_latency_ms"),
                "generation_latency_ms": execution_meta.get("generation_latency_ms"),
                "total_tokens": execution_meta.get("total_tokens"),
                "input_tokens": execution_meta.get("input_tokens"),
                "output_tokens": execution_meta.get("output_tokens"),
                "tool_rounds": execution_meta.get("tool_rounds"),
                "max_tool_rounds": execution_meta.get("max_tool_rounds"),
                "confidence": execution_meta.get("confidence"),
                "confidence_score": execution_meta.get("confidence_score"),
                "intent_type": execution_meta.get("intent_type"),
                "intent_label": execution_meta.get("intent_label"),
                "source_count": execution_meta.get("source_count"),
                "model_id": execution_meta.get("model_id"),
                "model_display_name": execution_meta.get("model_display_name"),
                "had_errors": bool(channel_values.get("errors", [])),
            }

        execution_meta_json = json.dumps(execution_meta if has_execution_meta else None)
        run_entry_json = json.dumps(run_entry) if run_entry is not None else None

        success, rowcount = await execute_metadata(
            """
            INSERT INTO conversation_metadata
                (conversation_id, user_id, message_count, metadata)
            VALUES (
                %s,
                %s,
                %s,
                jsonb_build_object(
                    'title', %s::text,
                    'analytics',
                    jsonb_build_object(
                        'last_execution_meta', %s::jsonb,
                        'runs',
                        CASE
                            WHEN %s::jsonb IS NULL THEN '[]'::jsonb
                            ELSE jsonb_build_array(%s::jsonb)
                        END
                    )
                )
            )
            ON CONFLICT (conversation_id) DO UPDATE SET
                user_id = EXCLUDED.user_id,
                message_count = EXCLUDED.message_count,
                metadata = jsonb_set(
                    jsonb_set(
                        COALESCE(conversation_metadata.metadata, '{}'::jsonb),
                        '{title}',
                        to_jsonb(%s::text),
                        true
                    ),
                    '{analytics}',
                    (
                        COALESCE(conversation_metadata.metadata->'analytics', '{}'::jsonb)
                        || jsonb_build_object(
                            'last_execution_meta', %s::jsonb,
                            'runs',
                            CASE
                                WHEN %s::jsonb IS NULL THEN
                                    COALESCE(
                                        conversation_metadata.metadata #> '{analytics,runs}',
                                        '[]'::jsonb
                                    )
                                ELSE
                                    COALESCE(
                                        conversation_metadata.metadata #> '{analytics,runs}',
                                        '[]'::jsonb
                                    ) || jsonb_build_array(%s::jsonb)
                            END
                        )
                    ),
                    true
                ),
                last_activity_at = CURRENT_TIMESTAMP
            """,
            (
                thread_id,
                user_id,
                msg_count,
                title,
                execution_meta_json,
                run_entry_json,
                run_entry_json,
                title,
                execution_meta_json,
                run_entry_json,
                run_entry_json,
            ),
        )

        if success:
            logger.debug(
                "conversation_metadata_upserted",
                thread_id=thread_id,
                user_id=user_id,
                message_count=msg_count,
                rowcount=rowcount,
                title=title[:50],
                has_execution_meta=has_execution_meta,
            )
        else:
            logger.warning(
                "conversation_metadata_upsert_not_persisted",
                thread_id=thread_id,
                user_id=user_id,
                reason="execute_metadata_failed",
            )
    except Exception as e:
        # Never let metadata upsert failures affect the user experience
        logger.warning(
            "conversation_metadata_upsert_failed",
            thread_id=thread_id,
            error=str(e),
        )


async def _run_copilot_online_eval(
    thread_id: str,
    query: str,
    span_id: str | None,
    checkpointer: Any,
) -> None:
    """Fire-and-forget: run online evaluation on copilot stream results.

    Extracts the final answer and retrieved contexts from the checkpointer,
    builds a RAGSample, and runs the same online evaluation pipeline used
    by the sync /query endpoint.
    """
    try:
        from ...evaluation.config import get_eval_settings
        from ...evaluation.online import extract_rag_sample, run_online_evaluation

        eval_settings = get_eval_settings()
        logger.info(
            "copilot_online_eval_start", thread_id=thread_id, query=query[:80], span_id=span_id
        )

        if not eval_settings.online_eval.enabled:
            logger.debug("copilot_online_eval_skip", reason="disabled")
            return

        config = create_thread_config(thread_id)
        tup = await checkpointer.aget_tuple(config)
        if not tup or not tup.checkpoint:
            logger.warning("copilot_online_eval_skip", reason="no_checkpoint", thread_id=thread_id)
            return

        channel_values = tup.checkpoint.get("channel_values", {})
        messages = channel_values.get("messages", [])
        if not messages:
            logger.warning("copilot_online_eval_skip", reason="no_messages", thread_id=thread_id)
            return

        # FR-019: slash-driven skill turn — skip online eval. See the
        # matching check in ``query.py``; mirror it here so the copilot
        # surface doesn't pollute the eval dataset with synthetic
        # artifact-turn samples.
        if channel_values.get("was_skill_dispatch", False):
            logger.info(
                "copilot_online_eval_skip",
                reason="skill_dispatch",
                thread_id=thread_id,
            )
            return

        # Extract answer from last AIMessage (same pattern as _upsert_conversation_metadata)
        from langchain_core.messages import AIMessage as _AIMessage

        from ..helpers import coerce_message_text as _coerce

        answer = ""
        for msg in reversed(messages):
            if isinstance(msg, _AIMessage) and not msg.tool_calls:
                text = _coerce(msg.content)
                if text and text.strip():
                    answer = strip_agent_metadata_text(text).strip()
                    break

        if not answer:
            logger.warning("copilot_online_eval_skip", reason="no_answer", thread_id=thread_id)
            return

        # Forward the gate classification so the online-eval scheduler can
        # distinguish substantive no-retrieval answers (still hallucination-
        # risky → run answer_relevancy) from pure greetings (skip every
        # evaluator). See ``_response_category`` in evaluation/online.py.
        final_state = {
            "messages": messages,
            "gate_classification": channel_values.get("gate_classification"),
        }
        eval_sample = extract_rag_sample(query, answer, final_state, span_id)
        logger.info(
            "copilot_online_eval_running",
            thread_id=thread_id,
            context_count=len(eval_sample.retrieved_contexts),
            answer_len=len(answer),
            gate_classification=eval_sample.gate_classification,
        )
        # Spec 022 follow-up — pull total_cost_usd off the persisted
        # execution_meta so the cost-vs-quality scatter has a value.
        execution_meta = channel_values.get("execution_meta", {}) or {}
        total_cost_usd = float(execution_meta.get("total_cost_usd") or 0.0)
        await run_online_evaluation(
            eval_sample,
            eval_settings.online_eval,
            eval_settings=eval_settings,
            total_cost_usd=total_cost_usd,
        )

    except Exception as exc:  # noqa: BLE001
        logger.error(
            "copilot_online_eval_failed",
            thread_id=thread_id,
            error=str(exc),
            exc_info=True,
        )


@dataclass
class StreamOutcome:
    """Out-of-band signal back to the closure that drives fire-and-forget tasks.

    ``stream_ok`` mirrors the prior local-variable semantics — set to
    ``True`` when the agent's event stream completed (or when a
    post-content failure was suppressed under AI-635, see below) so the
    caller knows it is safe to schedule conversation-metadata upsert and
    online-evaluation tasks.

    ``content_delivered`` is ``True`` once we have yielded any AG-UI
    event whose presence means the user has actionable assistant
    content rendered (see :data:`_CONTENT_DELIVERED_EVENT_TYPES`).  This
    is the AI-635 hinge: late ValueErrors / Pydantic snapshot
    serialization errors / AG-UI lifecycle cleanup glitches that fire
    AFTER content has been delivered are downgraded from a generic
    user-facing ``RUN_ERROR`` toast to a structured-log warning.  The
    user already has their answer; surfacing a late error is misleading.
    """

    stream_ok: bool = False
    content_delivered: bool = False


async def _stream_copilot_events(
    agent: "ContextAwareLangGraphAgent",
    input_data: RunAgentInput,
    validated_props: ValidatedUserProps,
    encoder: EventEncoder,
    *,
    outcome: StreamOutcome,
) -> AsyncGenerator[str]:
    """Drive ``agent.run_with_context`` and yield encoded SSE event strings.

    Centralises the AI-635 control flow:

    - tracks ``outcome.content_delivered`` based on the AG-UI event type
      observed in the stream;
    - on ``ValueError`` / ``ConnectionError`` / ``TimeoutError`` /
      catch-all ``Exception``, emits a user-facing ``RUN_ERROR`` only
      when the failure is **pre-content**.  Post-content failures are
      logged at the appropriate level and treated as successful streams
      (``outcome.stream_ok = True``) so that the user sees the answer
      they already received and the side-effect tasks (conversation
      metadata upsert, online eval) still run.

    Pre-existing user-facing failure semantics are preserved:

    - ``"Message ID not found in history"`` ValueError → friendly toast.
    - All other pre-content errors → existing user-facing error events.
    """
    from ag_ui.core.events import RunErrorEvent

    try:
        async for event in agent.run_with_context(input_data, validated_props):
            event = _strip_checkpoint_messages(event)
            yield encoder.encode(event)
            if (
                not outcome.content_delivered
                and getattr(event, "type", None) in _CONTENT_DELIVERED_EVENT_TYPES
            ):
                outcome.content_delivered = True

        outcome.stream_ok = True

        # Force-flush traces to Phoenix so the root span exists before
        # fire-and-forget eval tasks try to annotate it.  Wrapped in
        # to_thread because force_flush is sync.
        from ...observability import flush

        await asyncio.to_thread(flush)

    except ValueError as e:
        error_msg = str(e)
        if "Message ID not found in history" in error_msg:
            # Defensive: prepare_stream filters internal messages so
            # this should no longer trigger (see ag-ui#706).  Kept as
            # a safety net in case an edge case slips through.
            logger.error(
                "checkpoint_history_mismatch_unexpected",
                thread_id=input_data.thread_id,
                error=error_msg,
            )
            yield encoder.encode(
                RunErrorEvent(
                    message="Conversation history not found. Please start a new conversation.",
                    code="HISTORY_NOT_FOUND",
                )
            )
        elif outcome.content_delivered:
            # AI-635: post-content ValueError — typically a Pydantic
            # snapshot serialization error or AG-UI lifecycle cleanup
            # glitch on multimodal follow-ups.  The user has already
            # seen the assistant's answer rendered; emitting a generic
            # RUN_ERROR after the fact poisons an otherwise successful
            # stream and surfaces as the misleading "An error occurred
            # processing your request." toast.  Log loudly so the
            # underlying defect remains observable, then treat the
            # stream as successful for the purposes of fire-and-forget
            # post-stream tasks.
            logger.warning(
                "copilot_post_content_value_error_suppressed",
                thread_id=input_data.thread_id,
                error=error_msg,
                error_type=type(e).__name__,
                exc_info=True,
            )
            outcome.stream_ok = True
        else:
            # Pre-content ValueError — log and emit generic error.
            logger.error(
                "copilot_value_error",
                thread_id=input_data.thread_id,
                error=error_msg,
                error_type="ValueError",
            )
            yield encoder.encode(
                RunErrorEvent(
                    message="An error occurred processing your request.",
                    code="VALUE_ERROR",
                )
            )

    except ConnectionError as e:
        if outcome.content_delivered:
            # AI-635: post-content connection failures (e.g. Phoenix
            # flush hiccup) must not surface as a user-facing toast —
            # the answer was already rendered.
            logger.warning(
                "copilot_post_content_connection_error_suppressed",
                thread_id=input_data.thread_id,
                error=str(e),
                error_type="ConnectionError",
            )
            outcome.stream_ok = True
        else:
            # Pre-content KB / external service connection failure.
            logger.error(
                "copilot_connection_error",
                thread_id=input_data.thread_id,
                error=str(e),
                error_type="ConnectionError",
            )
            yield encoder.encode(
                RunErrorEvent(
                    message="Unable to connect to backend services. Please try again later.",
                    code="CONNECTION_ERROR",
                )
            )

    except TimeoutError as e:
        if outcome.content_delivered:
            # AI-635: same as above — late timeout (e.g. on a
            # post-stream cleanup hop) must not poison an
            # already-rendered answer.
            logger.warning(
                "copilot_post_content_timeout_error_suppressed",
                thread_id=input_data.thread_id,
                error=str(e),
                error_type="TimeoutError",
            )
            outcome.stream_ok = True
        else:
            # Pre-content request timeout.
            logger.error(
                "copilot_timeout_error",
                thread_id=input_data.thread_id,
                error=str(e),
                error_type="TimeoutError",
            )
            yield encoder.encode(
                RunErrorEvent(
                    message="Request timed out. Please try again.",
                    code="TIMEOUT_ERROR",
                )
            )

    except Exception as e:
        if outcome.content_delivered:
            # AI-635: same defensive treatment as the ValueError branch
            # — a post-content unexpected exception (e.g. background
            # task fault during the post-stream flush) must not poison
            # an already successful stream with a misleading
            # user-facing toast.  Log at error so the underlying defect
            # remains observable.
            logger.error(
                "copilot_post_content_unexpected_error_suppressed",
                thread_id=input_data.thread_id,
                error=str(e),
                error_type=type(e).__name__,
                exc_info=True,
            )
            outcome.stream_ok = True
        else:
            # Catch-all for unexpected pre-content errors.  Log full
            # details for debugging, but don't expose to client.
            logger.error(
                "copilot_unexpected_error",
                thread_id=input_data.thread_id,
                error=str(e),
                error_type=type(e).__name__,
                exc_info=True,
            )
            yield encoder.encode(
                RunErrorEvent(
                    message="An unexpected error occurred. Please try again.",
                    code="INTERNAL_ERROR",
                )
            )


def register_copilot_endpoint(app: FastAPI, path: str = "/copilot") -> None:
    """Register AG-UI endpoint with proper context injection.

    Uses ContextAwareLangGraphAgent to inject AppContext that our graph nodes
    require for accessing the KB client and LLM generator.

    Must be called after checkpointer initialization (in lifespan handler).

    Args:
        app: The main FastAPI application
        path: The path prefix for the AG-UI endpoint (default: "/copilot")

    Creates:
        POST {path}        - Main agent invocation endpoint
        GET  {path}/health - Health check endpoint
    """
    # Get initialized checkpointer for conversation continuity
    checkpointer = get_checkpointer()

    # Compile graph once (expensive, stateless — safe to share).
    # The agent wrapper is created per-request because LangGraphAgent
    # stores mutable instance state (active_run, messages_in_process)
    # that would cause race conditions under concurrent requests.
    graph_cfg = get_settings().graph.cross_session_memory
    store = get_store() if graph_cfg.enabled else None
    graph = compile_retrieval_graph(checkpointer=checkpointer, store=store)

    @app.post(path)
    async def copilot_agent_endpoint(input_data: RunAgentInput, request: Request):
        """AG-UI compatible endpoint for agent invocation.

        Receives RunAgentInput from CopilotKit Runtime and streams AG-UI events back.

        The forwarded_props field contains properties from CopilotKit
        provider component (properties prop), which can include
        user context (user_id, department, role, etc.).

        Security:
            - Input bounds validated (tools, context, thread_id sizes)
            - forwarded_props sanitized via ValidatedUserProps
            - Note: Department-based access control should be enforced at auth layer
        """
        # =================================================================
        # Input Validation (defense-in-depth)
        # =================================================================
        # Validate array sizes and string lengths to prevent DoS attacks.
        # This is application-level validation; infrastructure-level limits
        # (API Gateway, nginx) provide additional protection.
        _validate_input_bounds(input_data)

        # Drop AG-UI display-only messages (``reasoning``, ``activity``)
        # before the inbound history reaches ``ag_ui_langgraph``'s message
        # converter, which only knows the four classical roles. Without
        # this, every subsequent turn in a thread that produced extended
        # thinking output crashes at ``agui_messages_to_langchain`` with
        # ``ValueError: Unsupported message role: reasoning``.
        _filter_display_only_messages(input_data)

        # Validate and sanitize user properties from forwarded_props.
        # Note: This does NOT validate authorization - the auth layer should
        # verify the user is allowed to claim the specified department.
        # Raises HTTPException if validation fails; validated values are used
        # later in _create_app_context_from_input with fallback truncation.
        validated_props = _extract_validated_user_props(
            input_data
        )  # raises HTTPException on failure

        accept_header = request.headers.get("accept", "text/event-stream")
        encoder = EventEncoder(accept=accept_header)

        # Per-request agent: LangGraphAgent stores mutable state
        # (active_run, messages_in_process) on the instance.
        # Creating per-request avoids race conditions under concurrency.
        # The compiled graph (expensive) is shared; agent wrapper is cheap.
        agent = ContextAwareLangGraphAgent(
            name=_AGENT_NAME,
            description=_AGENT_DESCRIPTION,
            graph=graph,
        )

        async def event_generator():
            # Capture span_id here — inside event_generator but before
            # the streaming loop, the FastAPI root span is still active.
            copilot_span_id = get_current_span_id()

            outcome = StreamOutcome()
            try:
                async for chunk in _stream_copilot_events(
                    agent,
                    input_data,
                    validated_props,
                    encoder,
                    outcome=outcome,
                ):
                    yield chunk
            finally:
                # Fire-and-forget: update conversation_metadata after the stream.
                # ``stream_ok`` is True both for genuinely successful streams
                # and for the AI-635 "post-content failure suppressed" path —
                # in both cases the user has the assistant's answer, so the
                # downstream metadata / online-eval tasks should still run.
                if outcome.stream_ok and input_data.thread_id:
                    from ..task_manager import get_task_manager

                    task_mgr = get_task_manager()
                    props = input_data.forwarded_props or {}
                    user_id = str(props.get("user_id") or props.get("userId") or "")
                    task_mgr.create_task(
                        _upsert_conversation_metadata(
                            thread_id=input_data.thread_id,
                            user_id=user_id,
                            checkpointer=checkpointer,
                        ),
                        name="upsert_conversation_metadata",
                    )
                    # Fire-and-forget: run online evaluation on copilot results.
                    # Coerce ``last_msg.content`` through ``coerce_message_text``
                    # because AG-UI multimodal turns deliver content as a
                    # ``list[TextInputContent | ImageInputContent | ...]`` —
                    # ``RAGSample.question`` is typed ``str`` and Pydantic
                    # rejected the list outright, dropping every multimodal
                    # turn out of online eval (hallucination / qa /
                    # relevance / faithfulness all silently skipped).
                    from ..helpers import coerce_message_text as _coerce

                    query = ""
                    if input_data.messages:
                        last_msg = input_data.messages[-1]
                        raw = last_msg.content if hasattr(last_msg, "content") else str(last_msg)
                        query = _coerce(raw) if raw else ""
                    if query:
                        task_mgr.create_task(
                            _run_copilot_online_eval(
                                thread_id=input_data.thread_id,
                                query=query,
                                span_id=copilot_span_id,
                                checkpointer=checkpointer,
                            ),
                            name="copilot_online_eval",
                        )

        return StreamingResponse(
            event_generator(),
            media_type=encoder.get_content_type(),
        )

    @app.get(f"{path}/tools")
    def copilot_tools():
        """Get available tool definitions in AG-UI format.

        Frontend can call this to get tool definitions for the `tools` array.
        Each tool has: name, description, parameters, category.

        Returns:
            List of tool definitions ready for AG-UI protocol
        """
        tools = _get_all_tool_definitions()
        return {
            "tools": tools,
            "count": len(tools),
        }

    @app.get(f"{path}/health")
    def copilot_health():
        """Health check endpoint for CopilotKit."""
        return {
            "status": "ok",
            "agent": {
                "name": _AGENT_NAME,
            },
        }

    @app.get(f"{path}/info")
    def copilot_info():
        """Info endpoint for CopilotKit agent discovery.

        CopilotKit queries this endpoint to discover available agents
        and their capabilities.
        """
        return {
            "agents": [
                {
                    "name": _AGENT_NAME,
                    "description": "LangGraph retrieval agent with hybrid search capabilities",
                }
            ],
            "default_agent": _AGENT_NAME,
        }

    logger.info(
        "copilot_endpoint_registered",
        agent_name=_AGENT_NAME,
        post_path=path,
        tools_path=f"{path}/tools",
        health_path=f"{path}/health",
        info_path=f"{path}/info",
    )
