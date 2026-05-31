# Spec 015: State Distillation — Sliding Context Compression

**Created:** 2026-04-16
**Last Updated:** 2026-04-16
**Status:** IMPLEMENTED (Phases 1–3 Complete)
**Priority:** HIGH — Directly mitigates latency and quality degradation at scale
**Parent:** Christian's Architecture Review — Item D (State Distillation / Rolling Memory)
**Branch:** `feature/015-state-distillation` (merged to `main`)
**Jira:** [AI-516](https://emagineconsulting.atlassian.net/browse/AI-516) (sub-task of [AI-130](https://emagineconsulting.atlassian.net/browse/AI-130))

---

## Table of Contents

- [Problem Statement](#problem-statement)
- [Root Cause Analysis](#root-cause-analysis)
- [Design Principles](#design-principles)
- [Solution Architecture](#solution-architecture)
- [Implementation Plan](#implementation-plan)
- [Configuration](#configuration)
- [Observability](#observability)
- [Risk Analysis](#risk-analysis)
- [Testing Strategy](#testing-strategy)
- [Migration & Rollout](#migration--rollout)

---

## Problem Statement

### The Context Bloat Problem

In long enterprise conversations with heavy tool usage, the LangGraph `messages` state
grows unboundedly. A single ReAct turn can produce:

| Message Type | Typical Size | Per Turn |
|---|---|---|
| HumanMessage | 50–500 chars | 1 |
| SystemMessage (planner) | 500–2,000 chars | 1 |
| AIMessage (tool calls) | 200–1,000 chars | 1–3 |
| ToolMessage (SQL results) | 2,000–15,000 chars | 1–8 |
| ToolMessage (vector search) | 3,000–10,000 chars | 1–4 |
| ToolMessage (web extract) | 5,000–15,000 chars | 1–3 |
| SystemMessage (reflect checkpoint) | 500–2,000 chars | 1 |
| AIMessage (final answer) | 500–5,000 chars | 1 |

**After 5 multi-turn exchanges**, the message list can reach **150,000–300,000 characters**
(~40k–80k tokens), causing:

1. **Latency spikes**: Linear token cost for every LLM call. Gemini 2.5 Flash at 80k
   input tokens takes ~4–8 seconds for just the prompt processing.
2. **Quality degradation**: The "Lost in the Middle" phenomenon — LLMs attend poorly to
   information in the middle of long contexts. Tool results from turn 2 of 8 get ignored
   even when critical.
3. **Cost escalation**: Input tokens are billed per-call. With 3 agent iterations per turn
   (agent → tools → reflect → agent → tools → reflect → agent → verify), 80k tokens ×
   3 iterations = 240k input tokens per turn. At Gemini rates, this adds up quickly.
4. **Context window exhaustion**: While Gemini supports 1M tokens, Claude Sonnet (used for
   agent/verify) has a 200k limit. Deep conversations can hit this hard limit.

### What We Have Today

The current `agent.py` (line 1760) passes the **entire** `messages` list to the LLM:

```python
response = await asyncio.wait_for(
    model.ainvoke(
        [system_msg, *doc_messages, *messages],
        config=config,
    ),
    timeout=llm_timeout,
)
```

There is an existing `format_history_for_prompt()` function in `state.py` that truncates
to 5 turns × 500 chars, but it is NOT used by the agent node. It was designed for the
legacy orchestrate node and is unused in the current ReAct architecture.

The `generation.yaml` has `max_tool_results_turns: 1` and `max_tool_history_turns: 10`,
but these configs are also unused by the agent node — they were designed for the legacy
(pre-ReAct) pipeline.

### Why This Matters Now

- Users are conducting 10+ turn conversations in production (GlassBox)
- Enterprise queries often trigger 4–8 tool calls per turn
- Web research tools (`web_research`, `tavily_crawl`) return 10k+ chars per result
- SQL results with large tables can be 15k+ chars
- The verify node re-reads the entire context to check grounding

---

## Root Cause Analysis

The bloat comes from three distinct sources, each requiring different treatment:

### Source 1: Raw Tool Outputs (Biggest Offender)

Tool results are stored verbatim as `ToolMessage.content` strings. A single `web_research`
call can return 15k characters of raw HTML-to-text conversion. SQL tables include full
column headers repeated per row. These raw payloads serve the CURRENT turn's agent but
have rapidly diminishing value for FUTURE turns.

**Key Insight**: The agent already has the reflect node's checkpoint summary (300 chars
per tool) — the raw 15k content is only needed for the turn that immediately follows.

### Source 2: Intermediate Reasoning Messages

Each ReAct cycle produces: AIMessage(tool_calls) → ToolMessages → SystemMessage(checkpoint).
The checkpoint summarizes what tools returned. Once the agent produces its final answer,
the intermediate tool_calls and checkpoints become redundant — the final AIMessage IS the
distilled knowledge.

### Source 3: Stale Conversation History

In a 10-turn conversation, turns 1–3 may be completely superseded by turns 8–10. But the
full history persists because the checkpointer stores all messages.

---

## Design Principles

### Principle 1: Full History in Checkpoints, Compressed View for LLM

The checkpointer MUST retain the complete, unmodified message history. State distillation
operates at the LLM-invocation layer only — it controls what the LLM **sees**, not what
is **stored**. This preserves:
- Full audit trail for compliance
- Debug capability via Phoenix traces
- Online evaluation accuracy
- Ability to replay conversations

### Principle 2: Sliding Window + Summary, Not Hard Truncation

Hard truncation (drop messages beyond N) risks losing critical context. Instead:
- Recent messages: kept verbatim (high-fidelity window)
- Older messages: compressed into a running summary (distilled context)
- Tool results: aggressively truncated after their turn ends

### Principle 3: Deterministic First, LLM-Based Compression Optional

The primary mechanism is deterministic (no LLM call needed):
- Token counting with `count_tokens_approximately` from `langchain_core`
- Sliding window based on turn boundaries
- Tool result truncation using simple string slicing

LLM-based summarization is an optional enhancement that can be enabled later.

### Principle 4: Configuration-Driven with Safe Defaults

All thresholds are configurable via `infra.yaml` with conservative defaults that
won't break existing behavior. The feature can be disabled entirely with a single flag.

### Principle 5: Transparent — Never Silently Lose Information

When distillation compresses messages, the compressed messages MUST be identifiable.
The LLM should know it's working with summarized history (via a system message prefix)
so it can request re-retrieval if needed.

---

## Solution Architecture

### High-Level Design

```
┌─────────────────────────────────────────────────────────┐
│ agent_node (agent.py)                                   │
│                                                         │
│  state["messages"] ──→ distill_messages() ──→ LLM       │
│       (full)              (compressed)       (sees less)│
│                                                         │
│  Checkpointer stores full messages (unchanged)          │
│  LLM receives distilled view only                       │
└─────────────────────────────────────────────────────────┘
```

### Distillation Strategy: Three-Zone Approach

The message list is split into three zones based on recency:

```
┌─────────────────────────────────────────────────────────┐
│                    Messages List                        │
│                                                         │
│  Zone A: HOT (current turn)                             │
│  ┌─────────────────────────────────────┐                │
│  │ Last HumanMessage → end            │  VERBATIM      │
│  │ All tool calls, results, checkpoints│  No changes    │
│  └─────────────────────────────────────┘                │
│                                                         │
│  Zone B: WARM (recent turns, N-1 to N-K)                │
│  ┌─────────────────────────────────────┐                │
│  │ Human + AI final answers: verbatim  │  SELECTIVE     │
│  │ Tool calls: kept (names + args)     │  Tool results  │
│  │ Tool results: TRUNCATED to M chars  │  compressed    │
│  │ Reflect checkpoints: REMOVED        │                │
│  └─────────────────────────────────────┘                │
│                                                         │
│  Zone C: COLD (oldest turns)                            │
│  ┌─────────────────────────────────────┐                │
│  │ Replaced with a single summary      │  DISTILLED     │
│  │ SystemMessage containing:           │  One message   │
│  │ - Key Q&A pairs                     │                │
│  │ - Important facts established       │                │
│  │ - User preferences expressed        │                │
│  └─────────────────────────────────────┘                │
│                                                         │
└─────────────────────────────────────────────────────────┘
```

### Zone Boundaries

| Zone | Scope | Treatment | Rationale |
|------|-------|-----------|-----------|
| A (Hot) | Current turn only | Verbatim, no changes | Agent needs full tool results for current reasoning |
| B (Warm) | Previous `warm_turns` turns (default: 2) | Selective compression | Recent context matters but raw tool output doesn't |
| C (Cold) | Everything before Zone B | Single summary message | Old details rarely matter; key facts are enough |

### Token Budget

The distillation function targets a configurable maximum token budget for the entire
message list sent to the LLM. Default: `50,000 tokens` (well within Claude Sonnet's
200k and Gemini's 1M limits, leaving room for the system prompt and response).

If the three-zone approach still exceeds the budget, the warm zone shrinks (tool results
are truncated further) before the hot zone is touched. The hot zone is NEVER compressed
during the current turn.

### Detailed Algorithm

```python
def distill_messages(
    messages: list[BaseMessage],
    *,
    max_tokens: int = 50_000,
    warm_turns: int = 2,
    warm_tool_result_chars: int = 500,
    cold_summary_max_chars: int = 2000,
) -> list[BaseMessage]:
    """Compress message list for LLM while preserving key context.

    The checkpointer retains all original messages. This function
    returns a VIEW for the LLM only.
    """
    # 1. Identify turn boundaries (each HumanMessage starts a new turn)
    # 2. Classify zones: hot (last turn), warm (previous N), cold (rest)
    # 3. Zone A: keep verbatim
    # 4. Zone B: keep Human+AI, truncate ToolMessage content, remove checkpoints
    # 5. Zone C: replace with deterministic summary
    # 6. If over budget: shrink warm zone tool results further
    # 7. Prepend distillation notice SystemMessage
```

### Message Classification

Messages are classified by type and role in the distillation:

| Message Type | Zone A | Zone B | Zone C |
|---|---|---|---|
| HumanMessage (real user) | Keep | Keep | → Summary |
| AIMessage (final answer, no tool_calls) | Keep | Keep | → Summary |
| AIMessage (tool_calls) | Keep | Keep (names only) | Drop |
| ToolMessage | Keep | Truncate to N chars | Drop |
| SystemMessage (reflect checkpoint) | Keep | Drop | Drop |
| SystemMessage (planner) | Keep | Drop | Drop |
| HumanMessage (document_metadata) | Keep | Keep | Keep |

### Integration Points

#### 1. Agent Node (`agent.py`, line 1760)

The distillation function is called BEFORE `model.ainvoke()`:

```python
# Current (line 1760):
response = await model.ainvoke(
    [system_msg, *doc_messages, *messages],
    config=config,
)

# After distillation:
from ..distillation import distill_messages

distilled = distill_messages(
    messages,
    max_tokens=distillation_cfg.max_context_tokens,
    warm_turns=distillation_cfg.warm_turns,
    warm_tool_result_chars=distillation_cfg.warm_tool_result_chars,
)

response = await model.ainvoke(
    [system_msg, *doc_messages, *distilled],
    config=config,
)
```

#### 2. Verify Node (`verify.py`)

The verify node also reads the full message list to extract the final answer and tool
results for grounding assessment. It should use the SAME distillation to avoid checking
grounding against evidence the agent couldn't see:

```python
# verify.py: also use distilled messages for grounding check
distilled = distill_messages(messages, ...)
```

#### 3. Finalize Node (`finalize.py`)

The finalize node computes confidence and collects metadata. It should read from the
FULL message list (not distilled) because it needs accurate source counts.

#### 4. Reflect Node (`reflect.py`)

No change needed. The reflect node already operates on the latest tool batch only and
injects a single SystemMessage checkpoint. It doesn't read old history.

### File Structure

```
src/retrieval_agent/graph/
├── distillation.py          # NEW — distill_messages() + helpers
├── nodes/
│   ├── agent.py             # MODIFIED — call distill_messages before LLM
│   └── verify.py            # MODIFIED — use distilled view
└── ...
```

---

## Implementation Plan

### Phase 1: Core Distillation Engine (MVP) — COMPLETED

**Status:** Done
**Files:** `src/retrieval_agent/graph/distillation.py` (new, 409 lines)

1. `_is_real_human_message()` — filters system checkpoints, document metadata, verify msgs
2. `_find_turn_boundaries()` — identifies real user turn start indices
3. `_compress_warm_messages()` — truncates tool results, removes checkpoints/planner/verify msgs
4. `_build_cold_summary()` — deterministic Q&A-pair extraction with char budget
5. `distill_messages()` — three-zone orchestration returning `DistillationResult`
6. `count_tokens_approximately()` from `langchain_core` for budget enforcement

All critical edge cases handled:
- First turn / single-turn → no-op, returns messages unchanged
- No tool calls → minimal Human/AI compression only
- Document metadata messages → preserved across ALL zones
- Short conversations → returned unchanged (below threshold)

**Tests:** 32 unit tests in `tests/unit/test_distillation.py` — all passing

### Phase 2: Integration — COMPLETED

**Status:** Done
**Files:** `agent.py`, `verify.py`, `core/config.py`, `configs/infra.yaml`

1. `StateDistillationConfig` added to `GraphConfig` in `core/config.py`
2. `state_distillation:` section added to `configs/infra.yaml`
3. `distill_messages()` called in `agent_node()` before `model.ainvoke()` — LLM receives compressed view
4. `distill_messages()` called in `verify_node()` for evidence collection — ensures verify sees same context as agent
5. Distillation metrics added to Phoenix span attributes on agent node

**Key design**: Checkpointer always stores full unmodified history. Distillation is a read-time view transformation only.

### Phase 3: Observability & Logging — COMPLETED

**Status:** Done

1. Structured logging: `state_distillation_applied` with message counts, zone stats, tokens saved, savings %
2. Phoenix span attributes: `distillation.enabled`, `distillation.original_messages`, `distillation.distilled_messages`, `distillation.tokens_saved_pct`, `distillation.cold_summary_generated`
3. Debug-level logging for cold zone summary content

### Phase 4: LLM-Based Summarization — DEFERRED

**Status:** Deferred indefinitely
**Reason:** Deterministic cold-zone summaries are proving sufficient in production. LLM-based summarization would add latency (extra Haiku call per turn) and cost for marginal quality improvement. Will reconsider only if monitoring shows information loss from deterministic summaries causing incorrect follow-up answers.

---

## Configuration

### `infra.yaml` additions

```yaml
graph:
  # ... existing config ...

  # State Distillation (Context Compression)
  state_distillation:
    enabled: true
    # Maximum tokens for the message list sent to the LLM.
    # Does NOT affect checkpointer storage (always stores full history).
    max_context_tokens: 50000
    # Number of recent turns to keep with selective compression (Zone B).
    # Tool results are truncated, but Q&A pairs are preserved verbatim.
    warm_turns: 2
    # Maximum characters per tool result in the warm zone.
    # Full results are in the checkpointer; the LLM sees this truncated view.
    warm_tool_result_chars: 500
    # Maximum characters for the cold zone summary.
    # Older turns are replaced with a single deterministic summary.
    cold_summary_max_chars: 2000
    # Whether to include a notice to the LLM that history was compressed.
    # Helps the LLM know to re-search if it needs details from old turns.
    include_distillation_notice: true
```

### Environment Variable Overrides

```bash
GRAPH__STATE_DISTILLATION__ENABLED=true
GRAPH__STATE_DISTILLATION__MAX_CONTEXT_TOKENS=50000
GRAPH__STATE_DISTILLATION__WARM_TURNS=2
GRAPH__STATE_DISTILLATION__WARM_TOOL_RESULT_CHARS=500
```

---

## Observability

### Structured Logs

```python
logger.info(
    "state_distillation_applied",
    original_message_count=len(messages),
    distilled_message_count=len(distilled),
    hot_zone_messages=hot_count,
    warm_zone_messages=warm_count,
    cold_zone_messages=cold_count,
    cold_summary_chars=len(cold_summary),
    original_approx_tokens=original_tokens,
    distilled_approx_tokens=distilled_tokens,
    tokens_saved=original_tokens - distilled_tokens,
    savings_pct=round((1 - distilled_tokens / max(original_tokens, 1)) * 100, 1),
)
```

### Phoenix Span Attributes

```python
add_node_attributes(
    "agent",
    **{
        "distillation.enabled": True,
        "distillation.original_messages": original_count,
        "distillation.distilled_messages": distilled_count,
        "distillation.original_tokens": original_tokens,
        "distillation.distilled_tokens": distilled_tokens,
        "distillation.tokens_saved_pct": savings_pct,
        "distillation.cold_summary_generated": cold_zone_exists,
    },
)
```

---

## Risk Analysis

### Risk 1: Information Loss Causes Wrong Answers

**Severity:** HIGH | **Likelihood:** MEDIUM

A truncated tool result in the warm zone might remove the exact number the agent needs
for a follow-up question.

**Mitigation:**
- The distillation notice tells the LLM it can re-search if needed
- Warm zone preserves Q&A pairs verbatim — only raw tool output is truncated
- The agent system prompt's `<follow_up_questions>` section already instructs the agent
  to re-search for new angles, which naturally compensates
- Feature is configurable: `warm_tool_result_chars` can be increased per-environment

### Risk 2: Cold Zone Summary Misses Key Facts

**Severity:** MEDIUM | **Likelihood:** LOW

Deterministic summary might miss nuanced context from early turns.

**Mitigation:**
- Default `warm_turns=2` means only conversations with 4+ turns have a cold zone
- Cold summary extracts Q&A pairs, not raw tool data
- LLM-based summarization (Phase 4) can replace deterministic if needed

### Risk 3: Token Counting Inaccuracy

**Severity:** LOW | **Likelihood:** MEDIUM

`count_tokens_approximately` may over- or under-count by 10–20%.

**Mitigation:**
- Use conservative budget (50k target leaves large headroom to 200k limit)
- The function is a soft target, not a hard limit — slight overages are safe
- Observability logs actual vs target for tuning

### Risk 4: Verify Node Disagrees with Agent

**Severity:** MEDIUM | **Likelihood:** LOW

If verify sees different messages than the agent, it might flag correctly-grounded claims.

**Mitigation:**
- Both agent and verify use the SAME `distill_messages()` call
- Verify checks grounding against what the agent SAW, not what exists in full history
- This is actually more correct than the current behavior (verify re-reads full history
  that the agent may not have fully attended to)

### Second-Order Consequences

1. **Prompt caching interaction**: Distillation changes the message list per-turn, which
   may reduce cache hit rates for the system prompt prefix. However, the system prompt is
   sent as a separate `SystemMessage` with `cache_control` and is NOT affected by message
   list changes. No impact expected.

2. **Online evaluation**: The evaluation pipeline reads from checkpointer (full history),
   not from distilled messages. No impact on evaluation accuracy.

3. **Conversation metadata**: The `_upsert_conversation_metadata` function reads from
   checkpointer. No impact.

4. **State snapshots (AG-UI)**: `PublicState` exposes `messages` from the full state, not
   the distilled view. Frontend sees all messages. No impact.

---

## Testing Strategy

### Unit Tests

1. **Turn boundary detection**: Messages with 0, 1, 3, 7 turns
2. **Zone classification**: Correct assignment with various `warm_turns` values
3. **Warm zone compression**: ToolMessages truncated, checkpoints removed, Q&A preserved
4. **Cold zone summary**: Extracts user questions and AI answers
5. **Edge cases**: Empty messages, single message, no tool calls, all tool calls
6. **Token budget enforcement**: Verify distilled output stays under target
7. **Document metadata preservation**: `document_metadata` messages survive all zones

### Integration Tests

1. **Multi-turn conversation**: 5-turn conversation with tool calls, verify distillation
   reduces token count by >50% while preserving current-turn fidelity
2. **Agent produces correct answer**: Same query with/without distillation produces
   equivalent final answers
3. **Verify consistency**: Verify node and agent node see the same distilled view

### Golden Query Suite Updates

Add 2–3 test cases with multi-turn context to the golden query suite to validate that
distillation doesn't degrade answer quality.

---

## Migration & Rollout

### Rollout Status: DEPLOYED

Deployed with production-ready defaults:
- `enabled: true`
- `max_context_tokens: 50000` (generous budget)
- `warm_turns: 2`
- `warm_tool_result_chars: 500`
- `cold_summary_max_chars: 2000`
- `include_distillation_notice: true`

Docker container validated with these settings. Graph compilation confirms distillation is active.

### Next Steps (Future Tuning)

Monitor Phoenix traces for:
- `distillation.tokens_saved_pct` — should be >30% in 4+ turn conversations
- Verify rejection rate — if it increases, bump `warm_turns` or `warm_tool_result_chars`
- Follow-up quality — if "I don't have that information" appears on follow-ups, check cold summary coverage

---

## Appendix: LangGraph Native Primitives

The following LangGraph primitives were evaluated during research:

| Primitive | Package | Use Case | Decision |
|---|---|---|---|
| `trim_messages` | `langchain_core.messages.utils` | Windowed message trimming | Not used — too blunt, no zone awareness |
| `count_tokens_approximately` | `langchain_core.messages.utils` | Token estimation | **Used** for budget enforcement |
| `RemoveMessage` | `langchain_core.messages.modifier` | Physical message deletion from state | Not used — we preserve full history |
| `REMOVE_ALL_MESSAGES` | `langgraph.graph.message` | Clear all messages | Not used — too destructive |
| `SummarizationNode` | `langmem.short_term` | LLM-based summarization node | Deferred to Phase 4, requires `langmem` dep |
| `add_messages` reducer | `langgraph.graph.message` | Message list management | Already in use, unchanged |

**Design choice**: Pre-LLM view transformation (not state mutation) is the safest and
most reversible approach. It requires no new dependencies and preserves the full audit
trail in checkpoints.
