# Spec 012: Query Understanding & Intent-Aware Routing

**Created:** 2026-03-18
**Last Updated:** 2026-03-18
**Status:** IMPLEMENTED — Phases 1A-1D complete, testing & tuning remaining
**Repo:** `langgraph-retrieval-agents`
**Priority:** HIGH — directly impacts response quality and token efficiency
**Depends on:** Spec 004 (Claude Hybrid Model Strategy) for multi-model infrastructure

---

## Implementation Status

| Phase | Description | Status | Notes |
|-------|-------------|--------|-------|
| 1D | Per-task model routing config | **DONE** | All 7 per-task model fields in `generation.yaml` + `GenerationConfig`, wired in all nodes |
| 1A | Fast conversational gate | **DONE** | `conversational_gate_node`, state field, graph wiring, finalize skip, regression golden query |
| 1B | Enhanced planner with entity resolution | **DONE** | `ResolvedEntity`, self-contained sub-questions/query_variants, per-task model routing |
| 1C | Strengthened reflect node | **DONE** | `RecoveryAction` replaces advisory fields, planner context injection, per-task model routing |
| — | Classification accuracy tests (§11.1) | **DONE** | `tests/unit/test_conversational_gate.py` — 4 categories, 20+ cases |
| — | Entity resolution tests (§11.2) | **DONE** | `tests/unit/test_planner_entity_resolution.py` — render, prioritize, build guidance |
| — | Recovery action tests (§11.3) | **DONE** | `tests/unit/test_reflect_recovery.py` — sufficient/insufficient/failure/disabled |
| — | End-to-end conversation flow tests (§11.4) | **DONE** (partial) | `tests/unit/test_gate_finalize_integration.py` — gate-to-finalize unit path; full multi-turn requires live LLM |
| — | Latency & token benchmarks (§11.1) | **Covered by CI** | CI acceptance gates measure p95 latency; no separate benchmark needed |
| — | Analytics documentation (§14.2) | **DONE** | `docs/observability/conversational-intent.md` |

---

## Table of Contents

1. [Problem Statement](#1-problem-statement)
2. [Current Architecture & Token Waste Analysis](#2-current-architecture--token-waste-analysis)
3. [Inversion Analysis — What Can Go Wrong](#3-inversion-analysis--what-can-go-wrong)
4. [Design: Three-Phase Implementation](#4-design-three-phase-implementation)
5. [Phase 1A: Fast Conversational Gate (LLM-based)](#5-phase-1a-fast-conversational-gate-llm-based)
6. [Phase 1B: Enhanced Planner with Entity Resolution](#6-phase-1b-enhanced-planner-with-entity-resolution)
7. [Phase 1C: Strengthened Reflect Node](#7-phase-1c-strengthened-reflect-node)
8. [Phase 1D: Model Routing Infrastructure](#8-phase-1d-model-routing-infrastructure)
9. [What We Killed (And Why)](#9-what-we-killed-and-why)
10. [Files to Modify](#10-files-to-modify)
11. [Testing Strategy](#11-testing-strategy)
12. [Risks and Mitigations](#12-risks-and-mitigations)
13. [Implementation Order](#13-implementation-order)
14. [Second-Order Effects](#14-second-order-effects)
15. [Appendix: Token Cost Comparison](#15-appendix-token-cost-comparison)

---

## 1. Problem Statement

### 1.1 Core Issue: Greetings Waste Tokens and Time

When a user sends "Hey there", "How are you?", or "Thanks!" with tools enabled, the current system:

1. Enters the **full agent node** — loads the ~230-line `AGENT_SYSTEM_PROMPT` with tool policies, retrieval frameworks, grounding rules, parallel calling instructions, etc.
2. **Binds all enabled tools** to the LLM via `bind_tools()` — tool schemas are serialized into the prompt (each tool = ~200-500 tokens of JSON schema).
3. The LLM processes the entire prompt + tool schemas + conversation history just to produce "Hello! How can I help you today?"
4. Passes through `verify_node` (another LLM call for grounding assessment) and `finalize_node` (another LLM call for confidence scoring).

**Cost of a "Hello" today (tools enabled path):**

| Component | Estimated tokens | Why |
|-----------|-----------------|-----|
| System prompt | ~3,000 | Full `AGENT_SYSTEM_PROMPT` with all XML blocks |
| Tool schemas (8+ tools) | ~2,000-4,000 | Each tool's JSON schema bound via `bind_tools` |
| Conversation history | ~200 | Minimal for first message |
| Agent response | ~50 | "Hello! How can I help..." |
| Verify node (grounding) | ~2,000+ | Full structured LLM call with `GroundingAssessment` |
| Confidence scoring | ~1,000+ | Structured LLM call with `ConfidenceAssessment` |
| **Total** | **~8,000-10,000** | For a greeting that needs ~50 output tokens |

**Latency:** 2-5 seconds for 3+ serial LLM calls (agent → verify → confidence).

**What it should cost:**

| Component | Estimated tokens |
|-----------|-----------------|
| Lightweight system prompt | ~100 |
| Classification output | ~20 |
| Direct response (if conversational) | ~200 |
| **Total** | **~320** | 

**That's a 25-30x reduction.**

### 1.2 Broader Issue: Intent Understanding Is Implicit

Beyond greetings, the system has no explicit intent classification before acting. The agent must infer intent from a 230-line system prompt while simultaneously deciding which tools to call, how to decompose the query, and how to format the response. This leads to:

- **Misrouted simple questions** — "What time is it?" triggers vector/SQL/graph searches before the agent realizes only `date_time` is needed.
- **No coreference resolution** — "Tell me more about their rates" loses "their" reference from prior turns.
- **Planner runs once** — at iteration 0, never re-evaluates if tool results don't match expectations.
- **Post-hoc intent** — `finalize_node._derive_intent()` infers intent from tools that were already called, not from the query itself. Intent labels are for observability, not routing.

### 1.3 What This Spec Covers

Three complementary improvements that survived rigorous inversion analysis:

| Phase | What | Token impact | Latency impact |
|-------|------|-------------|----------------|
| 1A | Fast conversational gate | -8K tokens for greetings | -2-4 seconds |
| 1B | Enhanced planner with entity resolution | Net neutral (replaces existing planner) | +200ms (Haiku is fast) |
| 1C | Strengthened reflect node | Net neutral (replaces existing reflect) | Minimal (Haiku for reflect) |
| 1D | Model routing infrastructure | N/A (enables 1A-1C) | N/A |

---

## 2. Current Architecture & Token Waste Analysis

### 2.1 Current Entry Routing

```
route_entry(state):
    if state.tools is empty → direct_response  (no tools = conversational)
    if state.tools is present → agent          (tools = full pipeline)
```

The **only** routing decision is whether tools exist in the request — a frontend UI decision, not a semantic one. When the frontend sends tools (which it does by default for all messages), every query — including "hi" — goes through the full agent pipeline.

### 2.2 Current Direct Response Path

`direct_response_node` is designed for conversational replies but is **only reachable when the frontend sends zero tools**. This is a UI toggle, not an intelligent decision:

```
Frontend toggles off ALL tools → direct_response (fast, cheap)
Frontend has ANY tool on → agent (full pipeline, even for "hello")
```

### 2.3 The Greeting Problem in Detail

When tools are enabled (the default), a greeting traverses:

```
START → route_entry("agent") → agent_node (full system prompt + bound tools)
      → should_continue("verify") → verify_node (grounding LLM call)
      → should_continue_after_verify("finalize") → finalize_node (confidence LLM call)
      → END
```

That's **3 LLM calls** for "Hey there!":
1. `agent_node`: Full `ChatLiteLLM.ainvoke` with 5K+ token system prompt + tool schemas
2. `verify_node`: `LLMGenerator.generate_structured(GroundingAssessment)` 
3. `finalize_node._compute_llm_confidence`: `LLMGenerator.generate_structured(ConfidenceAssessment)`

### 2.4 Where Intent Classification Should Happen

The system already has intent-adjacent logic, but it's all in the wrong place:

| Current location | What it does | When it runs | Problem |
|-----------------|-------------|-------------|---------|
| `finalize._derive_intent()` | Labels intent from tool names | After all work is done | Post-hoc; doesn't influence execution |
| `_resolve_tools_for_request()` | Keyword matching for personal docs | At API entry | Hardcoded markers, not LLM-based |
| `agent_node` planner | Query decomposition | Iteration 0 only | Runs inside the full agent context |
| `reflect_node` | Evidence assessment | After each tool round | Advisory only, not actionable |

None of these classify intent **before** the expensive work begins.

---

## 3. Inversion Analysis — What Can Go Wrong

Every proposed improvement was stress-tested with "what would make this actively harmful?" Here's what survived and what was killed.

### 3.1 Few-Shot Examples in Tool Guides — KILLED

**Original proposal:** Add 5-10 example queries per tool in `configs/tools.yaml`.

**What goes wrong:**
- **Anchoring bias.** If SQL tool guide shows "average hourly rate for Java developers in Netherlands", the LLM pattern-matches similar queries toward SQL and away from queries that don't resemble examples — even when SQL is the right tool.
- **Example rot.** Tool capabilities evolve (new SQL tables, new graph labels) but YAML examples become stale. Stale examples are worse than none — they teach the model to query for things that no longer exist.
- **Prompt bloat.** 5 examples × 8 tools × ~40 tokens = ~1,600 extra input tokens on every request. The system prompt is already ~3,000 tokens.
- **False confidence.** The model sees queries that "work well" and assumes similar queries will work, but SQL schema constraints aren't captured by examples. The model tries a query that *looks like* an example but fails because the underlying data doesn't support it.

**Better alternative already exists:** The `description_template` system with `{sql_categories}` and `{node_labels}` placeholders already injects live schema metadata. This is dynamic, accurate, and doesn't anchor.

### 3.2 Separate Query Rewriting Node — KILLED

**Original proposal:** A dedicated LLM node that resolves coreferences ("their" → "Denmark") and completes ellipsis before the agent.

**What goes wrong:**
- **Over-rewriting.** "Tell me about their rates" → rewriter resolves "their" to "Denmark" from history, but the user actually switched context and means "Germany" now. The rewritten query is confidently wrong with no recovery path — the agent never sees the original.
- **Invisible mutations.** The user types one thing, the agent searches for something different. Debugging becomes impossible: "why did it answer about Denmark when I asked about Germany?"
- **Pronoun resolution is unsolved.** Even frontier models get coreference wrong ~10-15% of the time. An error injected *before* reasoning poisons everything downstream.

**Better alternative:** Merge resolution into the enhanced planner as **context enrichment** — keep original query, add resolved context alongside. The agent sees both and chooses.

### 3.3 Adaptive Re-planning — KILLED (as separate node)

**Original proposal:** A separate re-planning LLM call between tool rounds when results don't match expectations.

**What goes wrong:**
- **Latency compounding.** Re-planning = another LLM call between tool rounds. With 3-5 rounds, that's 1.5-7.5 seconds added.
- **Planning loops.** Plan says "reformulate" → tools return empty → re-plan → "reformulate again" → repeat until budget exhausted.
- **Contradicts reflect.** The reflect node already does evidence assessment + `suggested_queries` + `recommended_next_tools`. A re-planner produces a second set of recommendations, potentially contradicting reflect.

**Better alternative:** Strengthen reflect's outputs to be more actionable rather than adding a parallel planning mechanism.

### 3.4 Cross-Conversation Memory (LangGraph Store) — DEFERRED

**Original proposal:** Use LangGraph's `BaseStore` with `SearchOp` for long-term user preferences and entity resolution caching.

**What goes wrong:**
- **Stale memory poisoning.** User asked about Denmark 3 weeks ago. Memory stores "user cares about Denmark." Next unrelated conversation biases toward Denmark.
- **Privacy leakage.** Cross-conversation memory means information from one session bleeds into another. Different conversations may involve different confidentiality levels.
- **Cold start asymmetry.** New users get no benefit. Power users get better results. Inconsistent experience.

**Decision:** Phase 2 after core understanding is solid. The immediate pain is within-conversation context, not cross-conversation memory.

### 3.5 LangGraph 1.0.6 → 1.1 Upgrade — SEPARATE TASK

**What goes wrong:**
- Breaking changes, untested with current Pydantic/LiteLLM/Instructor stack.
- `pre_model_hook`/`post_model_hook` only work with `create_react_agent`, not our custom `StateGraph`.

**Decision:** Upgrade separately as maintenance, not coupled to this improvement.

### 3.6 Conversational Gate — Specific Risks

**What could go wrong with Phase 1A (the thing we ARE building):**

- **False positive: classifies a real question as conversational.** "Hey, what are the rates in NL?" contains "hey" but is a knowledge query. If the gate routes this to direct response, the user gets a generic answer with no data.
  - **Mitigation:** The classification model receives the full message, not keywords. LLMs are excellent at distinguishing "Hey, what are the rates in NL?" from "Hey there!". The classification schema requires `confidence` — low-confidence classifications fall through to the full agent path.
  
- **Context-dependent follow-ups misclassified.** "Cool, and what about Denmark?" sounds conversational in isolation but is a substantive follow-up referencing prior turns. Similarly, "Yeah, show me that" or "OK" after the assistant suggests a comparison are confirmations that should trigger tool execution, not get treated as pleasantries.
  - **Mitigation:** The gate receives **recent conversation history** (last 3 turns via `_extract_recent_user_queries`), not just the isolated message. The gate prompt explicitly instructs: "A message that CONTINUES a prior topic, CONFIRMS a prior suggestion, CORRECTS a prior answer, or REFERENCES prior data is NOT conversational." The confidence threshold (0.85) means any ambiguity falls through to the full agent.
  
- **Added latency for non-conversational queries.** Every request pays the gate cost (~200-400ms for a Haiku call) even when the query is obviously a knowledge question.
  - **Mitigation:** Haiku on Vertex AI or direct API is very fast (~150-300ms for a 20-token structured output). The savings on greetings (2-4 seconds) far outweigh the cost on knowledge queries.

- **Gate model disagrees with agent model.** Gate says "conversational", routes to direct response. But the user's persona prompt (from `template_prompt`) expects tool-augmented behavior.
  - **Mitigation:** The conversational path still uses the persona prompt. And the gate only routes truly conversational messages — "hello", "thanks", "how are you" — which don't require tools regardless of persona.

### 3.7 Enhanced Planner — Sub-question Detail Loss

**What could go wrong with Phase 1B's query decomposition:**

- **Stripped-down sub-questions.** The planner decomposes "Compare Java rates in NL and Denmark" into bare fragments like "rates in NL" and "Denmark rates". These fragments lose the comparison intent, the specific role (Java), and the metric type (hourly billing rates). Tool calls with these vague queries return generic results.
  - **Mitigation:** The planner prompt explicitly requires each sub-question to be **self-contained** — a complete query that makes sense without seeing the original question. Bad: "rates in NL". Good: "What is the average hourly billing rate for Java developers in the Netherlands?". See section 6.4.

- **Entity resolution not propagated to tool call arguments.** The planner resolves "their" → "Denmark" in the `resolved_query` field, but the agent still sends "their rates" as the tool call's `query` argument because it reads the original message, not the resolved plan.
  - **Mitigation:** The resolved entities and enriched sub-questions appear in the `<execution_plan>` section of the agent's system prompt. Each `PlannedToolCall.query_variants` already contains the resolved form ("Denmark rates", not "their rates"). The agent uses these variants when constructing tool calls. See section 6.5.

- **Abbreviation expansion inconsistency.** "NL" gets expanded to "Netherlands" in the plan but the tool query still says "NL", which the SQL/vector search may not match.
  - **Mitigation:** The planner prompt requires abbreviation expansion in `query_variants`: "NL" → "Netherlands". The agent sees both the original and expanded forms and uses the expanded form in tool calls.

---

## 4. Design: Three-Phase Implementation

```
┌──────────────────────────────────────────────────────────────────┐
│                        CURRENT FLOW                              │
│                                                                  │
│  START → route_entry (tools empty?) → agent → tools → reflect   │
│                                       → agent → verify → final  │
│                                  or → direct_response → final    │
└──────────────────────────────────────────────────────────────────┘

                            ↓ becomes ↓

┌──────────────────────────────────────────────────────────────────┐
│                        NEW FLOW                                  │
│                                                                  │
│  START → route_entry (tools empty?) ─no─→ direct_response       │
│                    │                                             │
│                   yes (tools present)                            │
│                    │                                             │
│                    ▼                                             │
│         ┌─ conversational_gate ─┐                                │
│         │    (Claude Haiku)     │                                │
│         │  ~200ms, ~320 tokens  │                                │
│         └───────┬───────────────┘                                │
│                 │                                                │
│         conversational?                                          │
│          yes │        │ no                                       │
│              ▼        ▼                                          │
│     direct_response  agent (enhanced planner at iter 0)          │
│              │        │                                          │
│              │        ▼                                          │
│              │    tools → reflect (strengthened) → agent         │
│              │        │                                          │
│              │        ▼                                          │
│              │     verify → finalize                             │
│              │        │                                          │
│              └────────┴──→ END                                   │
└──────────────────────────────────────────────────────────────────┘
```

---

## 5. Phase 1A: Fast Conversational Gate (LLM-based)

### 5.1 The Problem in Detail

A greeting like "Hey there" currently costs ~8,000-10,000 tokens and 2-5 seconds across 3 LLM calls. It should cost ~320 tokens and <1 second.

### 5.2 Design: New `conversational_gate` Node

A lightweight LLM call that runs **before** the agent when tools are present. Uses a tiny prompt and structured output to classify intent.

**Key design decisions:**

1. **LLM-based, not hardcoded.** No keyword lists, no regex. The LLM handles nuance: "Hey, what are the rates?" is NOT conversational despite containing "hey".
2. **Fast model.** Claude Haiku 4.5 (~150-300ms for structured output) — cheaper and faster than running the full agent for a greeting.
3. **Binary classification with confidence.** `is_conversational: bool` + `confidence: float`. Low confidence → fall through to agent (safe default).
4. **Minimal prompt.** ~100 tokens of instruction, not the 230-line agent prompt.
5. **Preserves persona.** If `template_prompt` exists (user has a persona), it's passed through to the direct response path.
6. **Skips verify + confidence.** Conversational responses don't need grounding verification or confidence scoring — those are for tool-grounded answers.

### 5.3 Classification Schema

```python
class ConversationalGateResult(BaseModel):
    """Fast intent classification for the conversational gate."""
    is_conversational: bool = Field(
        description=(
            "True if the message is a greeting, pleasantry, farewell, "
            "acknowledgment, or casual chat that requires NO data lookup, "
            "NO tool usage, and NO knowledge retrieval. "
            "False for ANY question that could benefit from tools or data."
        )
    )
    confidence: float = Field(
        ge=0.0, le=1.0,
        description="How certain you are. Below 0.85 → route to full agent."
    )
```

### 5.4 Gate System Prompt

The gate receives **both the current message AND recent conversation history** so it can detect context-dependent follow-ups that sound conversational in isolation but carry substantive intent from prior turns.

```
Classify whether this user message is purely conversational (greeting,
farewell, thanks, small talk) or a substantive question that needs
data lookup or tool usage.

You will see the user's current message AND the last 3 conversation turns
for context. Use the history to detect follow-ups that reference prior topics.

Rules:
- "Hey" / "Hello" / "How are you?" / "Thanks!" (standalone) → conversational
- "Hey, what are rates in NL?" → NOT conversational (contains a question)
- "Can you help me with something?" → NOT conversational (implies upcoming question)
- "Cool, and what about Denmark?" → NOT conversational (follow-up referencing prior topic)
- "Yeah, show me that" → NOT conversational (request for action from prior context)
- "OK" / "Sure" / "Go ahead" → NOT conversational if prior turn asked user to confirm
- "Thanks but can you also check NL?" → NOT conversational (thanks + follow-up question)
- "Interesting" / "I see" → conversational ONLY if no implied follow-up from prior turn
- "That's wrong" / "Not what I meant" → NOT conversational (correction implies re-execution)

CRITICAL: A message that looks short or casual but CONTINUES a prior topic,
CONFIRMS a prior suggestion, CORRECTS a prior answer, or REFERENCES prior data
is NOT conversational — it requires the full agent pipeline with prior context.

When in doubt, classify as NOT conversational (safe default).
```

~200 tokens. Compare to the current agent system prompt at ~3,000 tokens.

### 5.5 Routing Logic

The gate receives **recent conversation history** (last 3 turns, same as the existing `_extract_recent_user_queries` helper) so it can detect context-dependent follow-ups. This is the critical safeguard against misclassifying "Cool, and Denmark?" as conversational.

```python
CONVERSATIONAL_CONFIDENCE_THRESHOLD = 0.85
GATE_HISTORY_TURNS = 3

async def conversational_gate_node(
    state: RetrievalState,
    config: RunnableConfig,
) -> Command[Literal["direct_response", "agent"]]:
    messages = state.get("messages", [])
    query = _extract_query_from_messages(messages)
    
    # Build compact conversation context for the gate.
    # The gate needs to see prior turns to detect follow-ups like
    # "Cool, and what about Denmark?" which sound conversational
    # in isolation but are substantive in context.
    recent_history = _extract_recent_user_queries(messages, GATE_HISTORY_TURNS)
    # Separate the current query from prior turns
    prior_turns = recent_history[:-1] if len(recent_history) > 1 else []
    
    history_block = ""
    if prior_turns:
        formatted = "\n".join(f"- {q}" for q in prior_turns)
        history_block = f"\n\nRecent conversation turns:\n{formatted}"
    
    result = await gate_generator.generate_structured(
        response_model=ConversationalGateResult,
        prompt=f"User message: {query}{history_block}",
        system_prompt=GATE_SYSTEM_PROMPT,
        model=gate_model,  # from generation.gate_model config
    )
    
    if result.is_conversational and result.confidence >= CONVERSATIONAL_CONFIDENCE_THRESHOLD:
        return Command(
            update={"execution_meta": {"intent_type": "conversational", ...}},
            goto="direct_response",
        )
    
    return Command(goto="agent")
```

### 5.6 Graph Changes

```python
# Before
graph.add_conditional_edges(START, route_entry)  # → agent or direct_response

# After
graph.add_conditional_edges(START, route_entry)  # → conversational_gate or direct_response
graph.add_node("conversational_gate", conversational_gate_node)
# conversational_gate returns Command → direct_response or agent
```

When `route_entry` detects tools are present, it routes to `conversational_gate` instead of directly to `agent`. The gate then decides: conversational → `direct_response`, substantive → `agent`.

When `route_entry` detects NO tools (frontend toggled everything off), it still goes directly to `direct_response` as today — no gate needed.

### 5.7 Direct Response for Gated Messages

When the gate routes to `direct_response`, the direct response node uses:
- Its existing `DIRECT_SYSTEM_PROMPT` (lightweight conversational prompt)
- The user's `template_prompt` persona (if any)
- No tool binding, no verify, no confidence scoring
- Finalize node still runs (for observability metadata) but skips the confidence LLM call when `intent_type == "conversational"`

### 5.8 Token Savings

| Scenario | Before (tokens) | After (tokens) | Saving |
|----------|----------------|----------------|--------|
| "Hey there" (tools on) | ~8,000-10,000 | ~320 (gate) + ~200 (response) = ~520 | **~95%** |
| "What are rates in NL?" (tools on) | ~8,000-10,000 | ~320 (gate) + ~8,000-10,000 (agent) = ~8,500-10,500 | **-4% overhead** |
| "Thanks for the info!" (tools on) | ~8,000-10,000 | ~520 | **~95%** |
| "Hello" (no tools) | ~1,000 (direct) | ~1,000 (direct, unchanged) | **0%** |

The gate adds ~320 tokens of overhead to substantive queries (~4% increase) but saves ~95% on conversational messages. Given that ~10-20% of messages in a typical session are greetings/pleasantries/acknowledgments, the net effect is significant.

---

## 6. Phase 1B: Enhanced Planner with Entity Resolution

### 6.1 Current Planner Limitations

The existing planner (`_build_model_driven_plan_guidance` in `agent.py`) runs at iteration 0 and produces:

```python
class QueryExecutionPlan(BaseModel):
    understanding: str
    subquestions: list[str]
    tool_calls: list[PlannedToolCall]
    no_data_recovery: list[str]
    max_parallel_calls: int
    sufficiency_signals: list[str]
```

**What's missing:**
- No coreference resolution — "their rates" stays as "their rates"
- No entity extraction — "NL" isn't resolved to "Netherlands"
- No temporal anchoring — "last quarter" isn't resolved to a date range
- No explicit intent category — just a free-text `understanding` field
- No ambiguity flagging — model silently picks one interpretation

### 6.2 Enhanced Schema

```python
class ResolvedEntity(BaseModel):
    text: str                     # Original text span
    resolved_value: str           # Resolved value
    entity_type: str              # person, country, org, technology, time_period
    confidence: float             # 0-1

class EnhancedQueryPlan(BaseModel):
    # New: Understanding enrichment
    original_query: str           # Preserved as-is
    resolved_query: str           # Coreference resolved (agent sees BOTH)
    intent_category: str          # data_lookup, comparison, exploration, procedural, conversational
    extracted_entities: list[ResolvedEntity]
    temporal_context: str | None  # "Q1 2026", "last 30 days", etc.
    ambiguities: list[str]        # Flagged, not silently resolved
    
    # Existing fields (preserved)
    understanding: str
    subquestions: list[str]
    tool_calls: list[PlannedToolCall]
    no_data_recovery: list[str]
    max_parallel_calls: int
    sufficiency_signals: list[str]
```

### 6.3 Key Design Constraint: Agent Sees Both Queries

The agent's system prompt receives:

```
User's original query: "Tell me about their rates"
Resolved query (from planner): "Tell me about Denmark's rates"
Resolved entities: [{"text": "their", "resolved_value": "Denmark", "confidence": 0.82}]
Ambiguities: ["'their' was resolved to 'Denmark' from prior context — verify this matches user intent"]
```

The agent can:
- Use the resolved query for tool calls (better results)
- Fall back to the original if resolution seems wrong
- Surface ambiguities to the user ("I'm interpreting 'their' as Denmark based on our earlier conversation — is that right?")

### 6.4 Critical: Sub-questions and Tool Calls Must Be Self-Contained

**Problem with current planner:** When decomposing "Compare Java rates in NL and Denmark and show their team sizes", the sub-questions may be:
- "Java rates in NL" (missing: "compare" context, "hourly rates" vs "annual")
- "Denmark team sizes" (missing: what kind of team? engineering? total headcount?)

These stripped-down sub-questions lose the detail that makes tool calls return useful results. SQL search for "Java rates in NL" returns different results than "What is the average hourly billing rate for Java developers in the Netherlands?".

**Design rule: Each sub-question must be a fully self-contained query that a tool can execute without seeing the original question.**

The enhanced planner prompt explicitly instructs this:

```
When decomposing a query into sub-questions:
- Each sub-question MUST be a complete, self-contained question that makes
  sense without seeing the original query.
- BAD:  "rates in NL" (too vague — which rates? what format?)
- GOOD: "What is the average hourly billing rate for Java developers in the Netherlands?"
- Include all relevant entities, filters, and context from the original query
  AND from resolved conversation history.
- Each PlannedToolCall.query_variants must also be self-contained — a tool
  receiving this query should know exactly what data to return.

When generating tool call query_variants:
- BAD:  query_variants: ["Denmark rates"]
- GOOD: query_variants: ["hourly billing rates for Java developers in Denmark",
                          "Java developer rate Denmark 2026"]
- Expand abbreviations: "NL" → "Netherlands", "DE" → "Germany"
- Include resolved entities from the enhanced plan
- If the user said "their rates" and resolution identified "their" = Denmark,
  the query_variant MUST say "Denmark", NOT "their"
```

### 6.5 How Resolved Context Flows Into Tool Calls

The enhanced planner produces `resolved_query` and `extracted_entities`. These flow into tool calls through two mechanisms:

**Mechanism 1: Sub-question enrichment.**
Sub-questions in the plan are already resolved — they contain "Denmark" not "their". When the agent generates tool calls, the `<execution_plan>` in its system prompt shows these enriched sub-questions as guidance.

**Mechanism 2: Query variant enrichment.**
Each `PlannedToolCall` has `query_variants` that are fully resolved. When the agent creates a tool call, it uses these variants (or close derivations) as the `query` argument. The variant already contains resolved entities and expanded abbreviations.

**Example flow:**

```
User: "Compare their rates with Germany"
Prior context: Discussed Denmark in turn 2

Enhanced plan output:
  original_query: "Compare their rates with Germany"
  resolved_query: "Compare Denmark's billing rates with Germany's billing rates"
  extracted_entities:
    - {text: "their", resolved_value: "Denmark", entity_type: "country", confidence: 0.88}
    - {text: "Germany", resolved_value: "Germany", entity_type: "country", confidence: 1.0}
  subquestions:
    1. "What are the average hourly billing rates for consultants in Denmark?"
    2. "What are the average hourly billing rates for consultants in Germany?"
    3. "How do Denmark and Germany billing rates compare across job categories?"
  tool_calls:
    - tool_name: emagine_sql_search
      query_variants:
        - "average hourly billing rates Denmark consultants"
        - "billing rates by job category Denmark"
    - tool_name: emagine_sql_search
      query_variants:
        - "average hourly billing rates Germany consultants"
        - "billing rates by job category Germany"
    - tool_name: emagine_vector_search
      query_variants:
        - "Denmark Germany billing rate comparison analysis"

Agent system prompt includes:
  <execution_plan>
  Intent understanding: User wants a comparative rate analysis between Denmark
  and Germany (resolved from "their" = Denmark based on prior conversation).
  Sub-questions:
  1. What are the average hourly billing rates for consultants in Denmark?
  2. What are the average hourly billing rates for consultants in Germany?
  3. How do Denmark and Germany billing rates compare across job categories?
  Suggested tool fanout:
  1. emagine_sql_search (must) — exact rate data for Denmark
     - query variant: average hourly billing rates Denmark consultants
  2. emagine_sql_search (must) — exact rate data for Germany
     - query variant: average hourly billing rates Germany consultants
  3. emagine_vector_search (optional) — qualitative comparison analysis
     - query variant: Denmark Germany billing rate comparison analysis
  </execution_plan>
```

The agent now generates tool calls with fully resolved, detailed queries — not bare fragments.

### 6.6 Inversion Protection: Ambiguity Surfacing

The critical mitigation against over-resolution: **ambiguities are flagged, never silently resolved.**

If `confidence < 0.9` on any entity resolution, it appears in `ambiguities[]`. The agent's system prompt instruction:

```
When the planner flags ambiguities, DO NOT silently pick one interpretation.
Either:
1. Search from multiple angles in parallel (one per interpretation)
2. Ask the user for clarification if the ambiguity would significantly change the answer
```

### 6.7 Model Choice

Enhanced planner uses the per-task `planner_model` config (default: **Claude Haiku 4.5**) — fast structured output, excellent at entity extraction and coreference. The existing planner already uses the same model as the agent (currently Gemini); switching to Haiku for planning is a net improvement in quality and likely latency. Can be independently changed via `generation.planner_model` without affecting other tasks.

---

## 7. Phase 1C: Strengthened Reflect Node

### 7.1 Current Reflect Limitations

`reflect_node` produces a `ReflectionAssessment` that's injected as a checkpoint message. But the agent treats it as advisory text — there's no structured mechanism to force re-evaluation.

Current fields:
```python
class ReflectionAssessment(BaseModel):
    evidence_level: str           # "strong", "partial", "no_data"
    key_findings: list[str]       # What tools returned
    gaps: list[str]               # What's still missing
    suggested_queries: list[str]  # Re-search suggestions
    recommended_next_tools: list[str]
    should_stop: bool
```

**Problem:** `suggested_queries` and `recommended_next_tools` are text in a system message. The agent may ignore them, repeat failed searches, or miss the suggestions entirely.

### 7.2 Strengthened Assessment

```python
class ReflectionAssessment(BaseModel):
    evidence_level: str
    key_findings: list[str]
    gaps: list[str]
    
    # Strengthened: Concrete recovery actions (not advisory text)
    recovery_actions: list[RecoveryAction]
    should_stop: bool

class RecoveryAction(BaseModel):
    action_type: str              # "reformulate", "try_alternative_tool", "broaden_search", "accept_partial"
    tool_name: str | None         # Which tool to use
    suggested_query: str | None   # Specific query text
    reasoning: str                # Why this action
```

### 7.3 Injection Format

Instead of prose-style checkpoint text, inject structured guidance:

```
=== REFLECTION CHECKPOINT (Round 2/5) ===
Evidence: PARTIAL — found rates data but missing comparison benchmarks.
Key findings: [1] Java developer rate in NL: €85/hr (SQL), [2] Market context partial (vector).
Gaps: Market comparison data, trend analysis.

RECOVERY ACTIONS (follow these):
1. [reformulate] web_search: "Java developer market rates Netherlands 2026 comparison"
   Reason: Vector search had thin results; web may have market benchmarks.
2. [accept_partial] If round 3 also returns thin results, answer with available data + caveat.
===
```

### 7.4 Model Choice

Reflect uses the per-task `reflect_model` config (default: **Claude Haiku 4.5**) — the assessment is a bounded structured task that doesn't need the main model's full reasoning depth. Can be independently changed via `generation.reflect_model`.

---

## 8. Phase 1D: Per-Task Model Routing

### 8.1 Relationship to Spec 004

Spec 004 (Claude Hybrid Model Strategy) defines the primary/structured model split:
- **Primary:** Claude Sonnet 4.6 for critical reasoning (agent, verify, Cypher)
- **Structured:** Gemini 2.5 Flash for lightweight tasks (confidence, summarize, mermaid)

This spec adds **per-task model assignment** — each graph task gets an explicit model
field rather than sharing a single generic "scaffolding" model. This gives direct
control over which model runs each task, enables independent tuning, and makes the
config self-documenting.

### 8.2 Per-Task Model Assignment

| Task | Config field | Current model | Reasoning | Typical latency |
|------|-------------|---------------|-----------|-----------------|
| Agent (primary reasoning) | `agent_model` | Claude Sonnet 4.6 | Critical reasoning + tool calling — shapes downstream quality | 1-3s |
| Query planner | `planner_model` | Claude Sonnet 4.6 | Entity resolution + decomposition — bad plans cascade into bad retrievals | 200-400ms |
| Verify (grounding) | `verify_model` | Claude Sonnet 4.6 | Catches hallucinations before they reach the user | 200-400ms |
| Conversational gate | `gate_model` | Claude Haiku 4.5 | Fast binary classification — latency matters more than depth | 150-300ms |
| Direct response | `direct_response_model` | Claude Haiku 4.5 | Lightweight conversational replies, no downstream dependencies | 200-400ms |
| Reflect assessment | `reflect_model` | Claude Haiku 4.5 | Advisory recovery actions between tool rounds | 200-400ms |
| Finalize (confidence) | `finalize_model` | Claude Haiku 4.5 | Post-answer confidence scoring, no correction opportunity | 200-400ms |

### 8.3 Configuration

```yaml
generation:
  # Primary model (fallback when per-task model is empty)
  model: "vertex_ai/gemini-2.5-flash"
  reasoning_effort: "medium"

  # Per-task model overrides — each falls back to primary `model` when empty
  # Sonnet 4.6 — critical tasks whose output directly shapes downstream quality
  agent_model: "vertex_ai/claude-sonnet-4-6"
  planner_model: "vertex_ai/claude-sonnet-4-6"
  verify_model: "vertex_ai/claude-sonnet-4-6"
  # Haiku 4.5 — lightweight, latency-sensitive, or advisory tasks
  gate_model: "vertex_ai/claude-haiku-4-5"
  direct_response_model: "vertex_ai/claude-haiku-4-5"
  reflect_model: "vertex_ai/claude-haiku-4-5"
  finalize_model: "vertex_ai/claude-haiku-4-5"
```

### 8.4 Why Per-Task Instead of a Single Scaffolding Model

- **Independent tuning.** Gate classification may benefit from a different model than entity resolution. Per-task config enables A/B testing each task independently.
- **Self-documenting.** `gate_model: "vertex_ai/claude-haiku-4-5"` is immediately clear about what it controls. `scaffolding_model` requires looking up which tasks use it.
- **Graceful migration.** Each task can be migrated to a different model independently — e.g., move gate to a cheaper model while keeping planner on Haiku.
- **Explicit fallback.** Each field defaults to the primary `model` when empty, so the system works with zero per-task config.

### 8.5 Why Claude Haiku 4.5 for Gate / Planner / Reflect

- **Structured output quality.** Haiku excels at Pydantic-schema structured output — better than Gemini Flash for classification and entity extraction tasks.
- **Instruction following.** The gate and planner need precise instruction following (e.g., "when in doubt, classify as NOT conversational"). Claude models have stronger instruction adherence.
- **Speed.** Haiku is one of the fastest frontier models (~150-300ms for small structured outputs). The gate call is so small it's practically free in latency terms.
- **Cost.** Haiku is extremely cheap — ~$0.25/M input, $1.25/M output. The gate call (~320 tokens total) costs ~$0.00008.

### 8.6 Fallback Chain (per task)

```
agent_model          → model (primary)
direct_response_model → model (primary)
gate_model           → model (primary)
planner_model        → model (primary)
reflect_model        → model (primary)
verify_model         → model (primary)
finalize_model       → model (primary)
```

If any per-task field is empty or unset, that task falls back to the primary model. This means the system works with zero per-task config — just less efficiently.

---

## 9. What We Killed (And Why)

| Proposal | Verdict | Reason |
|----------|---------|--------|
| Few-shot examples in tool guides | **KILLED** | Anchoring bias, example rot, prompt bloat. Dynamic schema metadata already exists and is better. |
| Separate query rewriting node | **KILLED** | Over-rewriting risk (silently changes user intent), invisible mutations, pronoun resolution is unsolved (~10-15% error rate). Merged into planner as context enrichment instead. |
| Separate re-planning node | **KILLED** | Latency compounding, planning loops, contradicts reflect node. Strengthened reflect instead. |
| Cross-conversation memory (LangGraph Store) | **DEFERRED** | Stale memory poisoning, privacy leakage, cold start asymmetry. Phase 2 after core understanding is solid. |
| LangGraph upgrade (1.0.6 → 1.1) | **SEPARATE** | Useful hooks (`pre_model_hook`) only work with `create_react_agent`, not our custom StateGraph. Upgrade as maintenance, not coupled to this work. |

---

## 10. Files to Modify

### 10.1 New Files

| File | Purpose |
|------|---------|
| `src/retrieval_agent/graph/nodes/conversational_gate.py` | Gate node: classification + routing |

### 10.2 Modified Files

| File | Change | Reason |
|------|--------|--------|
| `configs/generation.yaml` | Add per-task model fields (all 7 tasks + reasoning efforts) | Phase 1D: per-task model routing |
| `src/retrieval_agent/core/config.py` | Add per-task model fields to `GenerationConfig` | Phase 1D: per-task model routing |
| `src/retrieval_agent/graph/retrieval_graph.py` | Add `conversational_gate` node, update `route_entry` to route tools-present → gate | Phase 1A: gate routing |
| `src/retrieval_agent/graph/nodes/agent.py` | Enhanced `QueryExecutionPlan` schema, use per-task `planner_model` + `agent_model` | Phase 1B + 1D |
| `src/retrieval_agent/graph/nodes/reflect.py` | Strengthened `ReflectionAssessment` with `RecoveryAction`, per-task reflect model; inject planner resolved context into reflect prompt (§14.7) | Phase 1C + second-order fix |
| `src/retrieval_agent/graph/nodes/finalize.py` | Skip confidence LLM call when `gate_classification == "conversational"`; set `intent_type="conversational"` and `confidence="not_applicable"` (§14.1) | Phase 1A + second-order fix |
| `src/retrieval_agent/graph/nodes/direct_response.py` | Add logging for entry reason (`conversational_gate` vs `no_tools`) (§14.6) | Second-order: dual-entry observability |
| `src/retrieval_agent/graph/state.py` | Add `gate_classification` field (§14.4) | Second-order: avoid stale `execution_meta` |
| `scripts/golden_query_suite.py` | Add regression golden query with greeting prefix (§14.10) | Second-order: CI validation |

### 10.3 Estimated Lines Changed

| File | Lines |
|------|-------|
| `conversational_gate.py` (new) | ~120 |
| `generation.yaml` | ~6 |
| `config.py` | ~4 |
| `retrieval_graph.py` | ~15 |
| `agent.py` | ~40 (enhanced plan schema + per-task model wiring) |
| `reflect.py` | ~35 (recovery actions + per-task model + planner context injection) |
| `finalize.py` | ~20 (conditional confidence skip + gate_classification check + intent override) |
| `direct_response.py` | ~5 (entry reason logging) |
| `state.py` | ~3 |
| `golden_query_suite.py` | ~10 (regression test case) |
| **Total** | **~258 lines** |

---

## 11. Testing Strategy

### 11.1 Phase 1A: Conversational Gate

**Classification accuracy tests (most critical):**

*Category A: True conversational (should be gated)*

| Input | Prior context | Expected | Why |
|-------|--------------|----------|-----|
| "Hey there" | (none) | `conversational=True, conf≥0.95` | Pure greeting, no prior context |
| "How are you?" | (none) | `conversational=True, conf≥0.95` | Social pleasantry |
| "Thanks for the info!" | Prior: rates data shown | `conversational=True, conf≥0.90` | Pure acknowledgment, no follow-up |
| "Bye" | (any) | `conversational=True, conf≥0.95` | Farewell |
| "Hi! 😊" | (none) | `conversational=True, conf≥0.90` | Emoji greeting |
| "No worries" | (any) | `conversational=True, conf≥0.90` | Casual acknowledgment |

*Category B: Context-dependent follow-ups (must NOT be gated)*

| Input | Prior context | Expected | Why |
|-------|--------------|----------|-----|
| "Cool, and what about Denmark?" | Prior: discussed NL rates | `conversational=False` | "and what about" = follow-up question referencing prior topic |
| "Yeah, show me that" | Prior: assistant suggested a comparison | `conversational=False` | Confirmation of prior suggestion — triggers action |
| "OK" | Prior: "Should I also check Germany?" | `conversational=False` | Confirming assistant's proposed action |
| "Sure, go ahead" | Prior: "Want me to search deeper?" | `conversational=False` | Explicit action confirmation |
| "That's wrong" | Prior: showed rates data | `conversational=False` | Correction — implies re-execution needed |
| "Not what I meant" | Prior: answered about NL | `conversational=False` | Correction — agent should re-interpret |
| "Interesting, and their team size?" | Prior: discussed Denmark | `conversational=False` | "Interesting" + follow-up question |
| "More detail please" | Prior: summary shown | `conversational=False` | Request for elaboration on prior data |
| "Compare those two" | Prior: discussed two countries | `conversational=False` | References prior entities |
| "Can you put that in a table?" | Prior: data shown in text | `conversational=False` | Formatting request on prior data |

*Category C: Mixed messages (must NOT be gated)*

| Input | Prior context | Expected | Why |
|-------|--------------|----------|-----|
| "Hey, what are the rates in NL?" | (any) | `conversational=False` | Greeting + data question |
| "Thanks but can you also check NL?" | (any) | `conversational=False` | Thanks + follow-up question |
| "Can you help me with something?" | (none) | `conversational=False` | Implies upcoming question |
| "What's up? Also check Java rates" | (any) | `conversational=False` | Greeting + data question |
| "I didn't understand that" | Prior: showed complex data | `conversational=False` | Needs clarification/retry |

**Latency tests:**
- Gate-to-response for greetings: < 1.5 seconds (down from 2-5)
- Gate overhead for knowledge queries: < 400ms additional

**Token tests:**
- Greeting total tokens: < 600 (down from ~8,000-10,000)
- Knowledge query overhead: < 400 additional tokens

### 11.2 Phase 1B: Enhanced Planner

**Entity resolution tests:**

| Conversation context | Current query | Expected resolution |
|---------------------|---------------|-------------------|
| "Tell me about Denmark rates" → (response) | "And their headcount?" | `their` → Denmark, confidence ≥ 0.85 |
| No prior context | "What about NL?" | `NL` → Netherlands, confidence ≥ 0.90 |
| Prior: "Denmark team" | "How much do they earn?" | `they` → Denmark team, confidence ≥ 0.80 |
| Prior: "Java in Denmark" then "Python in NL" | "Compare both" | `both` → [Java/Denmark, Python/NL], ambiguity flagged |

**Ambiguity flagging tests:**
- "Tell me about emagine" → should flag ambiguity (company vs. other meanings)
- "What's the rate?" (no prior context) → should flag "which role/country?"

**Sub-question self-containment tests (critical for tool call quality):**

| Original query | BAD sub-question (fail) | GOOD sub-question (pass) |
|---------------|------------------------|-------------------------|
| "Compare Java rates in NL and Denmark" | "rates in NL" | "What is the average hourly billing rate for Java developers in the Netherlands?" |
| "Compare Java rates in NL and Denmark" | "Denmark rates" | "What is the average hourly billing rate for Java developers in Denmark?" |
| "How does their team size compare to Germany?" (prior: Denmark) | "their team size" | "What is the total headcount or team size for Denmark?" |
| "Show me rates for last quarter" | "rates last quarter" | "What are the billing rates for Q4 2025 (October-December 2025)?" |

Each sub-question must pass this litmus test: *"Could a tool execute this query and return useful, specific results without seeing the original question or conversation history?"* If not, it's insufficiently detailed.

**Query variant resolution tests:**

| Original user text | Resolved entity | BAD variant (fail) | GOOD variant (pass) |
|-------------------|-----------------|-------------------|---------------------|
| "their rates" (their=Denmark) | Denmark | "their rates" | "billing rates Denmark" |
| "NL headcount" | Netherlands | "NL headcount" | "Netherlands total headcount" |
| "Compare both" (both=DK+DE) | Denmark, Germany | "compare both" | "Denmark vs Germany billing rate comparison" |

The planner must ensure that `PlannedToolCall.query_variants` contain resolved entities, not raw pronouns/abbreviations.

### 11.3 Phase 1C: Strengthened Reflect

**Recovery action tests:**
- Empty vector search results → recovery action: `reformulate` with broader terms
- SQL returns data but no comparison → recovery action: `try_alternative_tool` (web_search for benchmarks)
- All tools return good data → `should_stop=True`, no recovery actions

### 11.4 End-to-End Conversation Flow

**Scenario A: Mixed greetings + questions + follow-ups**
```
Turn 1: "Hey there!" → gate=conversational (conf≥0.95) → direct_response
Turn 2: "What are Java rates in NL?" → gate=NOT conversational → agent (full pipeline)
         Planner: subquestion = "What is the average hourly billing rate for Java developers in the Netherlands?"
         Tool call query = "average hourly billing rate Java developers Netherlands" (NOT "Java rates NL")
Turn 3: "And for Denmark?" → gate=NOT conversational (sees prior context about NL rates)
         Planner: resolved_query = "What are Java rates in Denmark?" (resolves "and for" from context)
         Tool call query = "average hourly billing rate Java developers Denmark"
Turn 4: "Thanks, that's helpful!" → gate=conversational (conf≥0.90) → direct_response
Turn 5: "Actually, compare both countries" → gate=NOT conversational
         Planner: resolves "both countries" → [Netherlands, Denmark] from turns 2-3
         Tool calls: parallel SQL for NL rates + SQL for DK rates + vector for comparison
```

**Scenario B: Tricky context-dependent messages**
```
Turn 1: "Tell me about Denmark team" → agent → shows team data
Turn 2: "Cool" → gate=conversational (conf≥0.90, no follow-up implied) → direct_response
Turn 3: "Cool, and their revenue?" → gate=NOT conversational (follow-up question, "their"=Denmark)
         Planner: resolves "their" → Denmark, produces self-contained subquestion
Turn 4: "Yeah show me a breakdown" → gate=NOT conversational (references prior data)
         Agent uses prior context for breakdown
Turn 5: "That's wrong, it should be higher" → gate=NOT conversational (correction)
```

**Scenario C: Confirmation flow**
```
Turn 1: "What are rates in NL?" → agent → shows rates, ends with "Should I also check Germany?"
Turn 2: "Sure" → gate=NOT conversational (conf<0.85, sees prior suggestion)
         Agent interprets "Sure" as confirming the Germany comparison suggestion
Turn 3: "OK thanks" → gate=conversational (conf≥0.90, prior turn was a complete answer)
```

**Verification criteria:**
- Turns routed to direct_response: < 600 tokens and < 1.5s
- Turns routed to agent: full pipeline, tool calls contain resolved entities (not pronouns)
- No turn with a follow-up question or confirmation gets gated as conversational
- Sub-questions in planner output are self-contained (pass litmus test from 11.2)

---

## 12. Risks and Mitigations

| Risk | Likelihood | Impact | Mitigation |
|------|-----------|--------|------------|
| Gate misclassifies a question as conversational | Low | High | Confidence threshold (0.85). Low confidence → falls through to agent. Test suite covers edge cases. |
| Gate adds latency to all requests | Certain | Low | Haiku is ~150-300ms. Savings on greetings (~3-4s) far outweigh the overhead. |
| Enhanced planner resolves entity wrong | Medium | Medium | Agent sees BOTH original and resolved query. Ambiguities are flagged, not silently resolved. |
| Claude Haiku unavailable on Vertex AI | Low | Medium | Fallback chain: per-task model → primary model. System works without Haiku, just less efficiently. |
| Strengthened reflect recovery actions confuse agent | Low | Low | Recovery actions are structured and specific. Agent's system prompt already follows checkpoint instructions. |
| Gate + reflect + finalize + direct_response all using Haiku increases Haiku quota pressure | Low | Low | Haiku has very high rate limits. Total Haiku usage per request is ~800 tokens across all lightweight calls. |
| Spec 004 not implemented yet when this lands | Medium | Medium | Graceful degradation: per-task model defaults to primary model if unset. Gate works with any model. |
| Finalize still runs confidence LLM for gated messages (§14.1) | Certain if unfixed | Medium | Finalize must check `gate_classification` before calling `_compute_llm_confidence`. |
| Analytics `intent_type="conversational"` not recognized by FE (§14.2) | Medium | Low | Document new intent type; FE should handle unknown types gracefully. |
| Reflect recovery queries use unresolved pronouns (§14.7) | Medium | Medium | Inject planner's resolved context into reflect prompt; instruct recovery queries to use resolved names. |
| Stale `execution_meta` from gate persists across turns (§14.4) | Low if using separate field | High if not | Use `gate_classification` state field instead of writing to `execution_meta` directly. |
| Golden suite query with greeting prefix gets gated (§14.10) | Low | Medium | Add regression test with "Hey, what are billing rates in NL?" to golden suite. |

---

## 13. Implementation Order

### Dependency Chain

```
Phase 1D (model routing config) ← prerequisite for everything
    ↓
Phase 1A (conversational gate) ← highest standalone value, can ship independently
    ↓
Phase 1B (enhanced planner) ← depends on 1D for per-task model
    ↓
Phase 1C (strengthened reflect) ← depends on 1D, benefits from 1B's enriched state
```

### Recommended Sequence

1. **1D first** — add per-task model config fields (30 min, zero risk)
2. **1A second** — conversational gate node (2-4 hours, highest ROI)
3. **1B third** — enhanced planner (4-6 hours, moderate complexity)
4. **1C fourth** — reflect strengthening (2-3 hours, lowest risk)

### Estimated Total Effort

| Phase | Effort | Risk |
|-------|--------|------|
| 1D: Config | 30 min | None |
| 1A: Gate | 2-4 hours | Low (well-scoped, easy to test) |
| 1B: Planner | 4-6 hours | Medium (schema changes, prompt tuning) |
| 1C: Reflect | 2-3 hours | Low (existing node, additive changes) |
| Testing | 2-3 hours | — |
| **Total** | **~11-16 hours** | — |

---

## 14. Second-Order Effects

Everything below is a consequence of the primary changes that — if not addressed — would cause bugs, misleading analytics, or degraded UX. Each effect is listed with its root cause, blast radius, and the required fix.

### 14.1 Finalize Node: Confidence + Intent for Gated Messages

**Root cause:** The spec says finalize "skips the confidence LLM call when `intent_type == conversational`". But `finalize_node` unconditionally calls `_compute_llm_confidence()` today — there's no conditional path. And `_derive_intent()` derives intent from tool messages, so a gated greeting (no tools called) always returns `("general", "General Query")`.

**What breaks if ignored:**
- Gated greetings still pay the confidence LLM call (~1,000 tokens, ~300ms). Half the latency saving evaporates.
- Analytics dashboard shows `intent_type="general"` for greetings, indistinguishable from non-tool agent responses. No way to know the gate fired.

**Fix required in `finalize_node`:**

```python
# Check if conversational gate already set intent
existing_meta = state.get("execution_meta", {})
if isinstance(existing_meta, dict) and existing_meta.get("intent_type") == "conversational":
    # Gate already classified — skip confidence LLM and preserve gate's intent
    confidence = "not_applicable"
    confidence_score = None
    reason = "Conversational message — confidence assessment not applicable"
    intent_type = "conversational"
    intent_label = "Conversational"
else:
    # Normal path — compute confidence and derive intent
    confidence, confidence_score, reason = await _compute_llm_confidence(state)
    intent_type, intent_label = _derive_intent(messages)
```

**Files affected:** `src/retrieval_agent/graph/nodes/finalize.py`

### 14.2 Analytics: `intent_type` Breakdown With New Category

**Root cause:** The analytics endpoint (`api/routes/analytics.py`) aggregates `intent_type` from `execution_meta` for dashboard breakdowns. The new `"conversational"` value appears in production data. The existing SQL query `GROUP BY intent_type` handles this automatically (no hardcoded enum). However:

**What breaks if ignored:**
- Analytics consumers (Glass Box FE dashboard) may not recognize `"conversational"` as a valid intent type and either ignore it or show "unknown".
- The confidence breakdown chart shows `"not_applicable"` as a confidence level alongside `"high"`, `"medium"`, `"low"`, `"unknown"`.

**Fix required:**
- Document the new `intent_type="conversational"` and `confidence="not_applicable"` values in the API contract.
- Glass Box FE must handle these gracefully (display as a known category, not "unknown").
- The `confidence_score` will be `null` for conversational messages — frontend charts should filter these out of confidence distribution visualizations.

**Files affected:** `docs/` (API contract documentation), Glass Box FE (separate repo, out of scope for this spec but must be communicated).

### 14.3 Conversation Metadata: Gated Messages in Run History

**Root cause:** After finalize, `copilot.py` extracts `execution_meta` from the checkpoint and writes it to `conversation_metadata` as a run entry. Each run entry includes `intent_type`, `confidence`, `confidence_score`, `total_tokens`, `tool_rounds`.

**What breaks if ignored:**
- Run history for gated messages shows `tool_rounds=0`, `confidence=not_applicable`, `confidence_score=null`. This is correct but may confuse analysts looking at per-run token efficiency.
- The `total_tokens` for gated messages will be very low (~540), which skews average tokens-per-run downward. This is actually a positive signal (efficiency gain), but dashboard owners should understand why the average dropped.

**Fix required:** No code change — the data is correct. But the analytics dashboard documentation should note that conversational messages have a distinct token/confidence profile.

### 14.4 Checkpointing: Gate Result Stored But Not Restored

**Root cause:** The `conversational_gate_node` returns a `Command` with `update={"execution_meta": {"intent_type": "conversational"}}`. This partial `execution_meta` is stored in the checkpoint. On the next turn, `execution_meta` from the prior checkpoint persists in state.

**What breaks if ignored:**
- Turn 1: "Hey" → gate sets `execution_meta.intent_type = "conversational"`.
- Turn 2: "What are rates in NL?" → gate routes to agent. But `execution_meta` from turn 1 still has `intent_type = "conversational"` in the state until finalize overwrites it. If any intermediate node reads `execution_meta.intent_type` before finalize, it sees stale data.

**Fix required:** Finalize must **always overwrite** `execution_meta` completely (which it already does — it constructs a fresh `ExecutionMeta` object). No code change needed, but verify that no intermediate node reads `execution_meta` before finalize. Currently only `finalize_node` writes `execution_meta`, so this is safe. But the gate's partial update should use a separate state field (e.g., `gate_classification`) instead of writing to `execution_meta` directly, to avoid any confusion.

**Revised gate return:**

```python
return Command(
    update={"gate_classification": "conversational"},
    goto="direct_response",
)
```

Then finalize reads `gate_classification` to decide whether to skip confidence:

```python
gate_result = state.get("gate_classification")
if gate_result == "conversational":
    confidence = "not_applicable"
    ...
```

**Files affected:** `state.py` (add `gate_classification` field), `conversational_gate.py`, `finalize.py`

### 14.5 Phoenix Tracing: Gate Node as a New Span

**Root cause:** Every LangGraph node creates a Phoenix/OTel span. The new `conversational_gate` node will appear in traces.

**What breaks if ignored:**
- Trace visualizations show a new `conversational_gate` span in every request. This is fine for knowledge queries (it's a fast span). But for gated greetings, the trace is: `conversational_gate → direct_response → finalize` instead of the current `direct_response → finalize`. Phoenix users need to know this is intentional.
- The gate's Haiku LLM call appears as a LiteLLM/Instructor span, which adds a child span to the trace. This is desirable (observability) but slightly changes trace topology.

**Fix required:** Add `add_node_attributes("conversational_gate", ...)` in the gate node to emit:
- `gate.classification`: "conversational" or "substantive"
- `gate.confidence`: the confidence score
- `gate.model`: the model used for classification

This enables Phoenix filtering/alerting on gate accuracy.

**Files affected:** `conversational_gate.py`

### 14.6 Direct Response Node: Handling Both Entry Paths

**Root cause:** `direct_response_node` currently assumes it's reached because no tools were present (frontend toggle). With the gate, it can also be reached because the gate classified the message as conversational — even though tools ARE present in state.

**What breaks if ignored:**
- Nothing immediately — `direct_response_node` doesn't check `state.tools`. It just builds a prompt and calls the LLM.
- But future code that adds conditional logic to `direct_response_node` based on "are tools present?" would behave unexpectedly. A gated greeting has tools in state but should not use them.

**Fix required:** Document this dual-entry behavior. Optionally, add logging:

```python
gate_result = state.get("gate_classification")
logger.info(
    "direct_response_start",
    entry_reason="conversational_gate" if gate_result == "conversational" else "no_tools",
    ...
)
```

**Files affected:** `direct_response.py` (logging only)

### 14.7 Planner ↔ Reflect Feedback Loop Consistency

**Root cause:** The enhanced planner (Phase 1B) produces `intent_category` and `extracted_entities`. The strengthened reflect (Phase 1C) produces `recovery_actions`. If the planner resolves "their" → "Denmark" but a recovery action says `reformulate` with a query that uses "their", the agent receives contradictory guidance.

**What breaks if ignored:**
- Round 1: Planner says resolved_query = "Denmark rates". Agent searches for "Denmark rates".
- Round 1 results: thin data.
- Reflect recovery action: `reformulate` with suggested_query = "their rates in the EU region" (reflect doesn't see the planner's resolution).
- Round 2: Agent uses "their rates" — the pronoun is unresolved, search quality degrades.

**Fix required:** The reflect node's prompt must include the planner's resolved context:

```python
# In reflect_node, inject planner context into the reflection prompt
plan_context = ""
gate_result = state.get("gate_classification")
# If we have an enhanced plan in the messages (from the execution_plan block),
# the reflect prompt should reference it so recovery queries stay resolved
if plan_context:
    reflect_prompt += f"\n\nPlanner's resolved entities: {plan_context}"
    reflect_prompt += "\nIMPORTANT: Recovery queries MUST use resolved entity names, not pronouns."
```

**Files affected:** `reflect.py`

### 14.8 AG-UI Streaming Events: Gate Creates No Text Events

**Root cause:** The agent path streams `TEXT_MESSAGE_CONTENT` events via `ChatLiteLLM(streaming=True)`. The gate node is a structured LLM call (Instructor), not a streaming call — it produces no SSE events. After the gate routes to `direct_response`, streaming resumes normally.

**What breaks if ignored:**
- Between the user's message and the first streamed token, there's a gap while the gate runs (~200ms). The frontend shows no activity indicator during this time.
- For knowledge queries, the gap is: gate (~200ms) + agent warmup. This is slightly longer than today's agent-only warmup. Not a bug, but noticeable.

**Fix required:** No code change needed — the delay is small (~200ms) and the frontend already handles inter-node gaps via the SSE protocol's `node_start`/`node_end` events. But if the frontend has a "typing indicator" that starts on node_start, verify it appears for the gate node too.

### 14.9 Model Override (`configurable.model_override`) Interaction

**Root cause:** The system supports per-request `model_override` via `config["configurable"]["model_override"]`. The agent node and direct response node both respect this. But the gate uses its per-task `gate_model` unconditionally.

**What breaks if ignored:**
- A/B testing scenarios send `model_override=vertex_ai/gemini-2.5-flash`. The gate still uses Haiku. The gate's classification quality might differ between Haiku and Gemini. If the gate falsely gates a query with Gemini that it would have correctly passed with Haiku, the A/B test produces inconsistent results.

**Fix required:** The gate should always use its configured per-task model regardless of `model_override`. The override is for the agent's reasoning, not for infrastructure classification. Document this explicitly: "model_override applies to agent_node and direct_response_node only; gate, planner, reflect, verify, and finalize use their configured per-task models."

### 14.10 Acceptance Gates / Golden Query Suite

**Root cause:** The CI acceptance pipeline (`scripts/run_agentic_acceptance.py`) runs golden queries and validates response quality. Adding the gate changes the execution path for any golden query that looks conversational.

**What breaks if ignored:**
- If any golden query starts with a greeting pattern ("Hello, tell me about..."), the gate might route it to direct_response, producing a generic answer that fails the golden suite's quality checks.

**Fix required:** Review golden queries for conversational prefixes. Currently the golden suite queries are substantive (e.g., "What are the billing rates...", "List all consultants...") — none start with greetings. But add a regression test: include one golden query with a greeting prefix ("Hey, what are billing rates in NL?") that must NOT be gated.

**Files affected:** `scripts/golden_query_suite.py` (add regression case)

---

## 15. Appendix: Token Cost Comparison

### Greeting "Hey there!" — Before vs After

**Before (tools enabled):**
```
agent_node:
  System prompt:          ~3,000 tokens
  Tool schemas (8 tools): ~3,000 tokens
  Conversation history:     ~200 tokens
  Output:                    ~50 tokens
  Subtotal:               ~6,250 tokens

verify_node:
  Prompt + schema:        ~1,500 tokens
  Output:                   ~100 tokens
  Subtotal:               ~1,600 tokens

finalize._compute_confidence:
  Prompt + schema:        ~1,000 tokens
  Output:                    ~50 tokens
  Subtotal:               ~1,050 tokens

TOTAL:                    ~8,900 tokens
Latency:                  ~2-5 seconds (3 serial LLM calls)
```

**After (conversational gate):**
```
conversational_gate:
  Prompt:                   ~120 tokens
  Output:                    ~20 tokens
  Subtotal:                 ~140 tokens

direct_response:
  System prompt:            ~150 tokens
  Conversation history:     ~200 tokens
  Output:                    ~50 tokens
  Subtotal:                 ~400 tokens

finalize (no confidence call):
  No LLM call:                0 tokens

TOTAL:                      ~540 tokens
Latency:                    ~0.5-1.0 seconds (2 LLM calls, both fast)
```

**Saving: ~8,360 tokens (~94%), ~1.5-4 seconds latency reduction.**

### Knowledge Query "What are Java rates in NL?" — Before vs After

**Before:**
```
agent_node:              ~6,250 tokens (unchanged)
verify_node:             ~1,600 tokens (unchanged)
finalize:                ~1,050 tokens (unchanged)
TOTAL:                   ~8,900 tokens
```

**After:**
```
conversational_gate:       ~140 tokens (NEW — overhead)
agent_node:              ~6,250 tokens (unchanged)
verify_node:             ~1,600 tokens (unchanged)
finalize:                ~1,050 tokens (unchanged)
TOTAL:                   ~9,040 tokens
```

**Overhead: ~140 tokens (~1.6%), ~200ms latency.**

### Net Impact (Typical Session)

Assuming a 10-message session with 2 greetings/pleasantries and 8 knowledge queries:

```
Before: (2 × 8,900) + (8 × 8,900) = 89,000 tokens
After:  (2 × 540)   + (8 × 9,040) = 73,400 tokens

Net saving: ~15,600 tokens per session (~17.5%)
```

If greeting ratio is higher (e.g., 4 greetings in 10 messages): **~28% saving.**
