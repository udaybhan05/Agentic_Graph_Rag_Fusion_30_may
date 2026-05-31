"""Analyze-and-plan tool — zero-cost strategic-reasoning primitive.

Inspired by Anthropic's "think" tool research (March 2025) which showed
a 54% improvement on complex tool-calling benchmarks (τ-bench).

Renamed from "think" to "analyze_and_plan" because Gemini models
treat tools named "think" as no-ops and skip them, whereas an
action-sounding name causes the model to call it reliably.

The tool performs no I/O, no LLM calls, no API requests. It simply
logs the agent's analysis and returns a confirmation. The value is
purely in the reasoning the agent generates when calling it — forcing
a deliberate strategic step when the right next move is genuinely
non-obvious from the deterministic reflection checkpoint alone.

It is intentionally *not* a per-round ritual. The graph already injects
a structured ``[CHECKPOINT — Round X/Y]`` system message after every
tool round (see ``reflect_node``) summarising tool statuses, gaps,
fallback suggestions, repeated-source warnings, and budget state.
``analyze_and_plan`` is for the cases the checkpoint alone cannot
resolve: multi-source conflicts, branching strategy decisions, and
last-round allocation of a single remaining call.

Zero-cost: listed in ``graph.zero_cost_tools`` so the call does NOT
count against the agent's ``max_tool_iterations`` budget.

Cost to the user: ~50-200 extra tokens for the thought text. Zero
latency for execution.
"""

import structlog
from langchain_core.tools import tool

logger = structlog.get_logger()


@tool("analyze_and_plan")
def think_tool(analysis: str) -> str:
    """Think through a non-obvious strategic decision before your next action.

    Use this zero-cost primitive when the right next move isn't clear from
    the deterministic reflection checkpoint alone. It is NOT required after
    every tool round — most rounds don't need it.

    Call it when:
    - Tool results conflict across sources (SQL vs vector vs web) and you
      need to decide whose answer to trust.
    - The checkpoint shows partial success and you are choosing between
      (a) synthesising from what you have, (b) retrying with a reshaped
      query, or (c) escalating to a different tool family.
    - You are on the last round of your budget and picking the single most
      valuable remaining call.
    - You are about to call more than two tools in parallel and want to
      justify the fan-out.

    Skip it when:
    - First round of a simple question whose answer is obvious once a
      tool returns data.
    - The checkpoint already named a concrete next step (empty result +
      fallback tool suggested, or sources_digest repeated).
    - You have enough to answer now — go straight to the final message.

    Never use it as a stall:
    - It is not a substitute for the final answer. After calling it you
      still MUST either (a) call another tool or (b) write the final
      no-tool-calls response this turn or next. Do not close a turn with
      `analyze_and_plan` as the last action.
    - It is not a substitute for `request_clarification` when the gap is
      user-owned, nor for synthesising a partial answer when tool data is
      already on the table (see <tool_policy> post-tool commitment).

    What to include in the analysis string:
    - Which tool results you are actually relying on, by [1], [2] indices.
    - The specific conflict, gap, or branching decision.
    - Your chosen next action and a one-line reason.

    Args:
        analysis: Structured strategic reasoning, ~50-200 words. Be
            concrete: name tools, cite result indices, state the decision.

    Returns:
        Confirmation with a summary of your analysis.
    """
    # Log the thought for observability — this is the only side effect
    logger.info(
        "agent_thinking",
        thought_preview=analysis[:300],
        thought_length=len(analysis),
    )

    return f"Analysis recorded ({len(analysis)} chars). Proceed with your planned next action."
