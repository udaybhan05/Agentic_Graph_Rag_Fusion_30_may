"""Main LangGraph retrieval workflow — lean ReAct + conversational gate.

Three execution paths, chosen by the entry router + conversational gate:

1. Tools enabled, substantive message (the common case for knowledge queries):
    START -> conversational_gate -> agent ->
        (tool_calls? -> tools -> reflect -> agent)* -> finalize -> END

2. Tools enabled, pure greeting / acknowledgement (detected by the gate):
    START -> conversational_gate -> direct_response -> finalize -> END

    The gate is a single cheap structured LLM call (~200 tokens in / ~20
    tokens out) that keeps the big Sonnet system prompt and all tool
    schemas off the wire when the user just says "hi" or "thanks".

3. Tools disabled entirely (caller opted out of retrieval):
    START -> direct_response -> finalize -> END

    Fast direct completion, no gate — saves one LLM hop when the caller
    has already decided no tools should be involved.

Runtime Context:
    Uses LangGraph's native ``context_schema`` for typed dependency injection:
    >>> context = AppContext(kb_client=client, llm_generator=generator)
    >>> result = await graph.ainvoke(state, context=context)
"""

from collections.abc import AsyncGenerator
from typing import Any, Literal, Protocol

import structlog
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import RetryPolicy

from .checkpointer import get_checkpointer
from .context import AppContext
from .nodes import (
    agent_node,
    conversational_gate_node,
    direct_response_node,
    finalize_node,
    reflect_node,
    slash_dispatch_node,
    tool_node_fn,
)
from .state import PublicState, RetrievalState

logger = structlog.get_logger()


# ---------------------------------------------------------------------------
# Retry policies (from infra.yaml → retry_policies)
# ---------------------------------------------------------------------------


def _build_retry_policy(name: str) -> RetryPolicy:
    """Build a LangGraph RetryPolicy from config.

    Args:
        name: Policy name — "llm" or "retrieval"

    Returns:
        Configured RetryPolicy instance
    """
    from ..core.config import get_retry_policies_config

    policies = get_retry_policies_config()
    cfg = getattr(policies, name)
    return RetryPolicy(
        max_attempts=cfg.max_attempts,
        initial_interval=cfg.initial_interval,
        backoff_factor=cfg.backoff_factor,
        max_interval=cfg.max_interval,
        jitter=True,
    )


LLM_RETRY_POLICY = _build_retry_policy("llm")
RETRIEVAL_RETRY_POLICY = _build_retry_policy("retrieval")


# ---------------------------------------------------------------------------
# Routing
# ---------------------------------------------------------------------------


def route_entry(
    state: RetrievalState,
) -> Literal["slash_dispatch", "direct_response"]:
    """First-hop router.

    If the caller provided zero tools we skip everything downstream and
    go straight to ``direct_response`` (the caller already decided
    retrieval is not needed; a classifier / slash check buys nothing).

    Otherwise we enter ``slash_dispatch``, which looks for a Case-2
    FE slash command (``/create-deck …``) in the latest user message
    and, when it matches a catalog-bound Thinky Actions skill, routes
    straight to the ``tools`` node — bypassing the agent LLM's
    tool-picking pass. On any non-match the dispatch node defers to
    ``conversational_gate`` with zero added latency.
    """
    tools = state.get("tools", [])
    if not tools:
        logger.info("route_entry_direct", reason="no_tools_in_request")
        return "direct_response"
    logger.info("route_entry_slash_dispatch", tool_count=len(tools))
    return "slash_dispatch"


# Graph execution limits (from infra.yaml → graph)
# Uses a one-time initializer to avoid E402 (deferred import).


def _init_graph_limits() -> tuple[int, set[str], set[str]]:
    from ..core.config import get_graph_config

    cfg = get_graph_config()
    return (
        cfg.max_tool_iterations,
        set(cfg.zero_cost_tools),
        set(cfg.non_retrieval_tools),
    )


MAX_TOOL_ITERATIONS, _ZERO_COST_TOOLS, _NON_RETRIEVAL_TOOLS = _init_graph_limits()
del _init_graph_limits  # cleanup: used exactly once


def _is_checkpoint_message(msg: Any) -> bool:
    """Check if a message is a system checkpoint injected by the reflect node."""
    from .nodes.reflect import CHECKPOINT_MSG_NAME

    return (
        type(msg).__name__ == "HumanMessage" and getattr(msg, "name", None) == CHECKPOINT_MSG_NAME
    )


def _get_current_turn_messages(messages: list) -> list:
    """Get messages from the current user turn only.

    Finds the last *real* HumanMessage (ignoring system checkpoints
    injected by the reflect node) and returns everything from that point
    forward.  This ensures iteration counts reset per turn so follow-up
    questions in the same thread aren't blocked by earlier rounds.
    """
    last_human_idx = -1
    for i, msg in enumerate(messages):
        if type(msg).__name__ == "HumanMessage" and not _is_checkpoint_message(msg):
            last_human_idx = i
    if last_human_idx < 0:
        return messages
    return messages[last_human_idx:]


def _is_zero_cost_tool(tool_name: str) -> bool:
    """Return True when a tool id should NOT count toward the iteration budget.

    Two sources, unioned:

    * Static config: ``graph.zero_cost_tools`` (today: ``analyze_and_plan``).
    * Dynamic registry: Thinky Actions skills are production tools, not
      retrieval tools — slash-dispatched skill calls consume an agent
      round in the graph flow (slash_dispatch → agent → tools → reflect
      → agent → finalize) and would otherwise burn 1 of 3
      max_tool_iterations before any recovery retry got a chance.
      Thinky tools register with ``source="thinky_actions"`` so we
      recognise them without enumerating skill ids in config — new
      skills added to the catalog at runtime inherit the exemption
      automatically.
    """
    if tool_name in _ZERO_COST_TOOLS:
        return True
    # Registry lookup: cheap (dict hit) and deferred to call-time so
    # graph construction doesn't depend on registry readiness.
    from ..tools import get_tool_registry  # local import avoids cycle

    registered = get_tool_registry().get(tool_name)
    if registered is None:
        return False
    return registered.metadata.source == "thinky_actions"


def _count_productive_rounds(messages: list) -> int:
    """Count tool-calling rounds in the CURRENT TURN that contain
    at least one productive tool.

    Rounds that ONLY contain zero-cost reasoning tools (``analyze_and_plan``
    or catalog-driven Thinky Actions skills) don't count toward the
    iteration limit.
    """
    turn_messages = _get_current_turn_messages(messages)
    count = 0
    for msg in turn_messages:
        if hasattr(msg, "tool_calls") and msg.tool_calls:
            tool_names = {tc.get("name", "") for tc in msg.tool_calls}
            productive = {name for name in tool_names if not _is_zero_cost_tool(name)}
            if productive:
                count += 1
    return count


# Short-circuit ``tools -> finalize``. Tools here terminate the turn as
# soon as the ToolNode returns — the graph skips ``reflect`` and the
# subsequent agent hop entirely.
#
# - ``request_clarification``: fires a structured clarification card.
#   The turn is blocked on user input; any prose the agent writes after
#   the tool call is either empty or duplicates the card contents. Going
#   straight to ``finalize`` saves one agent LLM hop per clarification.
#
# Names here are a reserved FE contract — collisions silently skip
# ``reflect``, so do not reuse these names for other registered or
# request-body tools.
_TERMINAL_TOOLS: frozenset[str] = frozenset({"request_clarification"})


def _last_tool_call_names(messages: list[Any]) -> set[str]:
    # Walk backwards — ``tools`` round just appended ToolMessages, so the
    # invoking AIMessage with ``tool_calls`` is a few steps up, not at the tail.
    for msg in reversed(messages):
        tc = getattr(msg, "tool_calls", None)
        if tc:
            return {call.get("name", "") for call in tc}
    return set()


def route_after_tools(state: RetrievalState) -> Literal["reflect", "finalize"]:
    """Finalize on terminal-only batches; otherwise reflect.

    Mixed batches (terminal + substantive) still reflect — losing the
    substantive results would be worse than paying the extra hop.
    """
    messages = state.get("messages", [])
    names = _last_tool_call_names(messages)
    if names and names.issubset(_TERMINAL_TOOLS):
        logger.info("routing_to_finalize_terminal_tool", tools=sorted(names))
        return "finalize"
    return "reflect"


def _recent_thinky_skill_failed(messages: list[Any]) -> str:
    """Return the failed skill id if a Thinky skill 504'd this turn, else ''.

    Skills are zero-cost in the iteration budget (see ``_is_zero_cost_tool``)
    so the LLM can chain multiple skill calls back-to-back. When a skill
    times out at ``budget_ms`` (typically 240s), retrying with another
    skill on the *same* brief almost always also times out — the prod
    pattern is 240s + 240s = 480s of user-visible 'Generating' before a
    final failure (corr 5916a410-...).

    A single 504 on this turn is the hard signal to stop trying skills
    and route to finalize so the user gets the "narrow your brief"
    message in seconds, not minutes.
    """
    import json

    turn_messages = _get_current_turn_messages(messages)
    for msg in reversed(turn_messages):
        if type(msg).__name__ != "ToolMessage":
            continue
        content = getattr(msg, "content", "") or ""
        if not isinstance(content, str) or "http_504" not in content:
            continue
        try:
            payload = json.loads(content)
        except (json.JSONDecodeError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        if payload.get("status") != "failure":
            continue
        err = payload.get("error") or {}
        if isinstance(err, dict) and err.get("code") == "http_504":
            return str(payload.get("skill") or getattr(msg, "name", "") or "skill")
    return ""


def should_continue(state: RetrievalState) -> Literal["tools", "finalize"]:
    """Route based on whether the agent generated tool_calls.

    If the last message has ``tool_calls`` and we are under the
    iteration budget, go to ``tools``.  Otherwise route straight to
    ``finalize`` (the agent has produced its final answer with its
    self-review ``<agent_metadata>`` block).
    """
    messages = state.get("messages", [])
    if not messages:
        return "finalize"

    last_msg = messages[-1]
    if hasattr(last_msg, "tool_calls") and last_msg.tool_calls:
        productive_rounds = _count_productive_rounds(messages)

        if productive_rounds > MAX_TOOL_ITERATIONS:
            logger.warning(
                "routing_to_finalize_max_iterations",
                productive_rounds=productive_rounds,
                limit=MAX_TOOL_ITERATIONS,
            )
            return "finalize"

        # Hard-stop on chained skill timeouts. After one skill 504 in this
        # turn, the LLM almost always picks another skill ("let me try HTML
        # instead") which also burns the full 240s budget. Cut the loop —
        # finalize emits the friendly "narrow your brief" envelope.
        failed_skill = _recent_thinky_skill_failed(messages)
        if failed_skill:
            logger.warning(
                "routing_to_finalize_skill_504",
                failed_skill=failed_skill,
                productive_rounds=productive_rounds,
            )
            return "finalize"

        tool_names = [tc.get("name", "?") for tc in last_msg.tool_calls]
        logger.info(
            "routing_to_tools",
            tool_count=len(last_msg.tool_calls),
            productive_round=productive_rounds,
            max_iterations=MAX_TOOL_ITERATIONS,
            tools=tool_names,
        )
        return "tools"
    logger.info("routing_to_finalize", reason="agent_produced_final_response")
    return "finalize"


# ---------------------------------------------------------------------------
# Graph protocol
# ---------------------------------------------------------------------------


class CompiledGraph(Protocol):
    """Protocol for compiled LangGraph graphs."""

    async def ainvoke(
        self,
        input_state: dict[str, Any],
        *,
        config: dict[str, Any] | None = None,
        context: Any = None,
    ) -> dict[str, Any]: ...

    def astream(
        self,
        input_state: dict[str, Any],
        *,
        config: dict[str, Any] | None = None,
        context: Any = None,
        stream_mode: str = "values",
    ) -> AsyncGenerator[dict[str, Any]]: ...


# ---------------------------------------------------------------------------
# Graph construction
# ---------------------------------------------------------------------------


def create_retrieval_graph() -> Any:
    """Create the lean ReAct retrieval graph with conversational gate.

    Path 1 (tools enabled, substantive message):
        START -> conversational_gate -> agent ->
            (tools -> reflect -> agent)* -> finalize -> END

    Path 2 (tools enabled, pure greeting/acknowledgement):
        START -> conversational_gate -> direct_response -> finalize -> END

    Path 3 (zero tools — caller opted out of retrieval):
        START -> direct_response -> finalize -> END

    AG-UI Protocol:
        Uses PublicState as output schema to filter STATE_SNAPSHOT events.
        Exposes query, messages, errors, and execution_meta to the frontend.
    """
    graph = StateGraph(
        RetrievalState,
        context_schema=AppContext,
        output_schema=PublicState,
    )

    # Nodes
    # The gate is a structured LLM classifier — transient provider errors
    # should retry like any other LLM hop, hence LLM_RETRY_POLICY.
    # slash_dispatch is a deterministic, no-LLM node that lives in front
    # of the gate; it either short-circuits to ``tools`` on a Thinky
    # Actions slash-command hit, or passes through to the gate unchanged.
    graph.add_node("slash_dispatch", slash_dispatch_node)
    graph.add_node("conversational_gate", conversational_gate_node, retry_policy=LLM_RETRY_POLICY)
    graph.add_node("agent", agent_node, retry_policy=LLM_RETRY_POLICY)
    graph.add_node("tools", tool_node_fn, retry_policy=RETRIEVAL_RETRY_POLICY)
    graph.add_node("reflect", reflect_node)
    graph.add_node("direct_response", direct_response_node, retry_policy=LLM_RETRY_POLICY)
    graph.add_node("finalize", finalize_node)

    # Edges:
    #   START -> slash_dispatch | direct_response (based on tools presence)
    #   slash_dispatch Command returns
    #     ``goto="agent"`` (matched slash — rewrite intent + skip gate;
    #       the agent decides research vs direct dispatch),
    #     ``goto="conversational_gate"`` (no slash / unknown), or
    #     ``goto="direct_response"`` (defensive — never hit in practice).
    #   conversational_gate uses Command returns ``goto="agent"`` or
    #     ``goto="direct_response"`` — no static edges needed.
    #   agent -> tools | finalize (tool_calls? under budget?)
    #   tools -> reflect -> agent (ReAct loop)
    #   direct_response -> finalize -> END
    graph.add_conditional_edges(START, route_entry)
    graph.add_conditional_edges("agent", should_continue)
    # Terminal tools short-circuit to ``finalize``; see ``route_after_tools``.
    graph.add_conditional_edges("tools", route_after_tools)
    graph.add_edge("reflect", "agent")
    graph.add_edge("direct_response", "finalize")
    graph.add_edge("finalize", END)

    logger.info(
        "graph_created",
        flow=(
            "START -> ("
            "slash_dispatch -> agent -> (tools -> reflect -> agent)* -> finalize | "
            "slash_dispatch -> conversational_gate -> agent -> "
            "(tools -> reflect -> agent)* -> finalize | "
            "slash_dispatch -> conversational_gate -> direct_response -> finalize | "
            "direct_response -> finalize"
            ") -> END"
        ),
    )

    return graph


def compile_retrieval_graph(
    checkpointer: Any = None,
    store: Any = None,
    use_memory: bool = True,
) -> Any:
    """Compile the graph for execution with optional checkpointing.

    Args:
        checkpointer: Optional custom checkpointer instance.
        store: Optional LangGraph Store instance for cross-session memory.
        use_memory: If True and no checkpointer provided, use in-memory
                   checkpointer for conversation history.

    Returns:
        Compiled graph ready for ``.ainvoke()`` or ``.astream()``
    """
    graph = create_retrieval_graph()

    if checkpointer is not None:
        cp = checkpointer
    elif use_memory:
        try:
            cp = get_checkpointer()
        except RuntimeError:
            cp = MemorySaver()
    else:
        cp = None

    compile_kwargs: dict[str, Any] = {}
    if cp is not None:
        compile_kwargs["checkpointer"] = cp
    if store is not None:
        compile_kwargs["store"] = store

    logger.info(
        "graph_compiled",
        has_checkpointer=cp is not None,
        has_store=store is not None,
    )
    return graph.compile(**compile_kwargs)
