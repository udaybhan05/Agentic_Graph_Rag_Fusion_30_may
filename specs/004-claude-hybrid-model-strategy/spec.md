# Claude Hybrid Model Strategy — LRA Implementation Spec

**Created:** 2026-04-09
**Status:** Ready for implementation
**Priority:** High (quality improvement)
**Estimated Effort:** 2-3 days (implementation + testing + prompt tuning)

---

## 1. Background

### 1.1 Problem Statement

The agent currently uses a **single LLM model** for all 11+ distinct LLM call sites — from complex multi-tool reasoning to trivial confidence scoring. The model is `vertex_ai/gemini-3-flash-preview` (overridden in `.env`), with the YAML default being `vertex_ai/gemini-3.1-flash-lite-preview`.

**Issues with current setup:**

1. **Gemini 3.1 Flash-Lite is in preview** — not production-stable, cannot be relied upon.
2. **Gemini 2.5 Flash underperforms** on the agent's core tasks: tool selection, multi-step reasoning, citation accuracy, and complex query decomposition.
3. **One-size-fits-all model** means every call pays the same cost/latency regardless of complexity.
4. **No per-call-site reasoning effort control** — `reasoning_effort: "medium"` applies globally.

### 1.2 Solution

Introduce a **hybrid model strategy**:

- **Claude Sonnet 4.6** via Vertex AI for the **critical reasoning path** (agent, planner, reflect, verify, Cypher).
- **Gemini 2.5 Flash** for **lightweight structured tasks** (confidence scoring, summarization, mermaid charts, health probes).
- **Per-call-site reasoning effort** so each LLM invocation uses the appropriate depth.

### 1.3 Design Priorities

| Priority | Weight | Implication |
|----------|--------|-------------|
| **Quality** | Highest | Claude Sonnet 4.6 for all reasoning-critical paths |
| **Latency** | Medium | Per-call-site `reasoning_effort` to avoid unnecessary deep thinking |
| **Cost** | Not a concern | Explicitly deprioritized by stakeholder |

### 1.4 Access Method

Claude Sonnet 4.6 will be accessed via **Vertex AI** (not direct Anthropic API). This means:
- **LiteLLM prefix:** `vertex_ai/claude-sonnet-4-6`
- **Authentication:** Existing GCP Application Default Credentials (same as Gemini)
- **Region:** `europe-west4` (confirmed available for Claude on Vertex AI)
- **No new API keys needed** — uses existing `GOOGLE_CLOUD_PROJECT` and ADC

---

## 2. Current Architecture (Verified)

### 2.1 LLM Call Site Inventory

Every LLM invocation in the production runtime, with exact file locations:

#### Category A: Agent Reasoning (Critical Path)

| # | Call site | File | Line | Client | Model source | Reasoning effort | What it does |
|---|-----------|------|------|--------|-------------|-----------------|--------------|
| 1 | `agent_node` | `graph/nodes/agent.py` | ~1379 | `ChatLiteLLM.ainvoke` | `configurable.model_override` or `generation.model` | `generation.reasoning_effort` | ReAct agent: tool calling, multi-step reasoning, streaming |
| 2 | `direct_response_node` | `graph/nodes/direct_response.py` | ~160 | `ChatLiteLLM.ainvoke` | `configurable.model_override` or `generation.model` | `generation.reasoning_effort` | Conversational replies when no tools enabled |
| 3 | `_build_model_driven_plan_guidance` | `graph/nodes/agent.py` | ~1397 | `LLMGenerator.generate_structured` | `effective_model` (same as agent) | None (defaults to `temperature=0.0`) | Query decomposition, tool fan-out planning |
| 4 | `reflect_node` | `graph/nodes/reflect.py` | ~161 | `LLMGenerator.generate_structured` | `generation.model` (via singleton) | None | Post-tool evidence sufficiency assessment |
| 5 | `verify_node` | `graph/nodes/verify.py` | ~116 | `LLMGenerator.generate_structured` | `generation.model` (via singleton) | None | Grounding verification of final answer |

#### Category B: Tool-Internal LLM Calls

| # | Call site | File | Client | Model source | What it does |
|---|-----------|------|--------|-------------|--------------|
| 6 | `_generate_cypher_query` | `tools/definitions/graph/graph_search.py:196` | `LLMGenerator.generate_structured` | `generation.model` (via singleton) | NL-to-Cypher query generation |
| 7 | `_generate_cypher_candidates` | `tools/definitions/graph/graph_search.py:234` | `LLMGenerator.generate_structured` | `generation.model` (via singleton) | Cypher candidate plan |

#### Category C: Lightweight Structured Tasks

| # | Call site | File | Client | Model source | What it does |
|---|-----------|------|--------|-------------|--------------|
| 8 | `_compute_llm_confidence` | `graph/nodes/finalize.py:104` | `LLMGenerator.generate_structured` | `generation.model` (via singleton) | Confidence scoring (observability) |
| 9 | `summarize_text_tool` | `tools/definitions/utility/summarize.py` | `get_tool_llm_config().instructor_client` | `generation.model` (via helper) | Text summarization |
| 10 | `_generate_mermaid` | `tools/definitions/utility/mermaid_chart.py` | `get_tool_llm_config().instructor_client` | `generation.model` (via helper) | Mermaid diagram generation |
| 11 | LLM health probe | `api/routes/health.py` | `litellm.acompletion` | `generation.model` | Connectivity ping |

### 2.2 Current Configuration

**`configs/generation.yaml` (lines 24-71):**
```yaml
generation:
  model: "vertex_ai/gemini-3.1-flash-lite-preview"  # YAML default
  temperature: 0.3
  max_tokens: 16384
  reasoning_effort: "medium"
  google:
    project: ""
    location: "global"
```

**`.env` override:** `GENERATION__MODEL=vertex_ai/gemini-3-flash-preview`

**`src/retrieval_agent/core/config.py` (lines 129-163) — Pydantic fallback:**
```python
class GenerationConfig(BaseModel):
    model: str = "vertex_ai/gemini-2.5-flash"
    temperature: float = 0.7
    max_tokens: int = 16384
    reasoning_effort: str = ""
    google: GoogleConfig = Field(default_factory=GoogleConfig)
```

### 2.3 Current Model Flow

```
All 11 call sites → generation.model → single LLM
                                         ↓
                              vertex_ai/gemini-3-flash-preview
```

### 2.4 Current Graph Topology

```
                    ┌──────────────┐
                    │    START     │
                    └──────┬───────┘
                           │ route_entry (tools empty?)
              ┌────────────┴────────────┐
              ▼                         ▼
     direct_response               agent ◄────────────────┐
              │                    │   ↑                   │
              │            ┌───────┘   │                   │
              │            ▼           │                   │
              │         tools          │                   │
              │            │           │                   │
              │            ▼           │                   │
              │         reflect ───────┘                   │
              │                                            │
              │     (when agent has no tool_calls          │
              │      or max iterations reached)            │
              │            │                               │
              │            ▼                               │
              │         verify ────────────────────────────┘
              │            │         (needs_revision? → agent, max 1 retry)
              │            ▼
              └──────► finalize
                           │
                           ▼
                          END
```

---

## 3. Design

### 3.1 Target Model Assignment

```
┌─────────────────────────────────────────────────────────────────────┐
│  Claude Sonnet 4.6  (vertex_ai/claude-sonnet-4-6)                   │
│  "Primary model" — generation.model                                 │
│                                                                     │
│  ● agent_node          — reasoning_effort: high                     │
│  ● direct_response     — reasoning_effort: medium                   │
│  ● planner             — reasoning_effort: high                     │
│  ● reflect             — reasoning_effort: medium                   │
│  ● verify              — reasoning_effort: high                     │
│  ● Cypher generation   — reasoning_effort: high                     │
└─────────────────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────────────────┐
│  Gemini 2.5 Flash  (vertex_ai/gemini-2.5-flash)                     │
│  "Structured model" — generation.structured_model                   │
│                                                                     │
│  ● confidence scoring  — reasoning_effort: medium                   │
│  ● summarize tool      — reasoning_effort: medium                   │
│  ● mermaid tool        — reasoning_effort: medium                   │
│  ● health probe        — reasoning_effort: (none)                   │
└─────────────────────────────────────────────────────────────────────┘
```

### 3.2 Reasoning Effort Mapping

Claude's `effort` parameter via LiteLLM:

| Level | Claude behavior | Use for |
|-------|----------------|---------|
| `low` | Minimal internal reasoning, fastest | Not used (quality is priority) |
| `medium` | Balanced thinking, good for bounded structured tasks | direct_response, reflect, confidence, summarize, mermaid |
| `high` | Deep reasoning, strongest tool selection and analysis | agent_node, planner, verify, Cypher |
| `max` | Unconstrained reasoning depth | Not used (latency concern) |

### 3.3 Configuration Design

**New `configs/generation.yaml`:**

```yaml
generation:
  # ─── Primary model (critical reasoning path) ───
  # Used by: agent_node, direct_response, planner, reflect, verify, Cypher
  model: "vertex_ai/claude-sonnet-4-6"
  temperature: 0.3
  max_tokens: 16384
  reasoning_effort: "high"

  # ─── Structured model (lightweight tasks) ───
  # Used by: confidence scoring, summarize, mermaid, health probe
  # Falls back to primary model if empty.
  structured_model: "vertex_ai/gemini-2.5-flash"
  structured_reasoning_effort: "medium"

  # Vertex AI settings (applies to all vertex_ai/* models)
  google:
    project: ""
    location: "europe-west4"

  # Context management (unchanged)
  max_tool_history_turns: 10
  max_tool_results_turns: 1
  orchestrator_max_turns: 10
  generate_max_turns: 5
  max_chars_per_result: 1000
  max_total_context: 15000
```

**New fields in `GenerationConfig` (Pydantic):**

```python
class GenerationConfig(BaseModel):
    model: str = "vertex_ai/claude-sonnet-4-6"
    temperature: float = 0.3
    max_tokens: int = 16384
    reasoning_effort: str = "high"

    # Lightweight structured tasks (confidence, summarize, mermaid, health)
    structured_model: str = "vertex_ai/gemini-2.5-flash"
    structured_reasoning_effort: str = "medium"

    google: GoogleConfig = Field(default_factory=GoogleConfig)
    # ... (rest unchanged)
```

**Environment variable overrides:**
```bash
GENERATION__MODEL=vertex_ai/claude-sonnet-4-6
GENERATION__STRUCTURED_MODEL=vertex_ai/gemini-2.5-flash
GENERATION__REASONING_EFFORT=high
GENERATION__STRUCTURED_REASONING_EFFORT=medium
```

---

## 4. Files to Modify

### 4.1 Configuration Layer

#### `configs/generation.yaml`

- Add `structured_model` field (default: `vertex_ai/gemini-2.5-flash`)
- Add `structured_reasoning_effort` field (default: `medium`)
- Change `model` default to `vertex_ai/claude-sonnet-4-6`
- Change `reasoning_effort` default to `high`
- Change `google.location` to `europe-west4` (Claude on Vertex AI needs explicit region, not `global`)
- Update header comments with Claude model strings and multimodal notes

#### `src/retrieval_agent/core/config.py` (lines 129-163)

- Add `structured_model: str` field to `GenerationConfig`
- Add `structured_reasoning_effort: str` field to `GenerationConfig`
- Update Pydantic defaults to match new YAML
- Update docstring with Claude model format

### 4.2 LLM Generator — Dual Model + Reasoning Effort

#### `src/retrieval_agent/generation/llm.py`

**`generate_structured()` (line 236)** — Add `reasoning_effort` parameter:

```python
async def generate_structured(
    self,
    response_model: type[T],
    prompt: str,
    system_prompt: str | None = None,
    max_tokens: int | None = None,
    temperature: float = 0.0,
    max_retries: int = 2,
    model: str | None = None,
    reasoning_effort: str | None = None,  # NEW
) -> T:
```

In the request kwargs construction (~line 286), if `reasoning_effort` is provided, pass it:

```python
if reasoning_effort:
    request_kwargs["reasoning_effort"] = reasoning_effort
```

**`_ensure_initialized()` (line 60)** — The Vertex AI config setup currently keys off `self._settings.model.startswith("vertex_ai/")`. This still works for Claude since the model string is `vertex_ai/claude-sonnet-4-6`. However, verify that `_vertex_kwargs` (project/location) are also correct for Claude — they should be, since Claude on Vertex AI uses the same project/location auth.

**Important:** The `instructor.Mode.JSON` used on line 85 should work with Claude via LiteLLM. However, if issues arise (see known LiteLLM issue #18625), switching to `instructor.Mode.TOOLS` may be needed as a fallback. Test this early.

### 4.3 Agent Node — Claude with High Reasoning

#### `src/retrieval_agent/graph/nodes/agent.py`

**`_get_model_kwargs()` (~line 1130)** — This function already reads `settings.reasoning_effort` and passes it to `ChatLiteLLM`. No change needed here — the config change handles it.

**`agent_node()` (~line 1377)** — The `effective_model` resolution already reads `generation.model`. No code change needed — the config change to `vertex_ai/claude-sonnet-4-6` handles it.

**`_build_model_driven_plan_guidance()` (~line 1397)** — Currently passes `model=effective_model` but no `reasoning_effort`. Add explicit `reasoning_effort="high"`:

```python
plan, guidance = await _build_model_driven_plan_guidance(
    ...
    model=effective_model,
    reasoning_effort="high",  # NEW: planner needs deep reasoning
)
```

This requires `_build_model_driven_plan_guidance` to accept and forward the parameter to `generate_structured`.

**Claude-specific consideration:** Claude's tool calling format is slightly different from Gemini's. LiteLLM's `ChatLiteLLM.bind_tools()` handles the translation, but verify that:
1. Parallel tool calls work (Claude supports them).
2. Tool call IDs are preserved correctly in the message loop.
3. The `tool_choice` parameter (if used) is compatible.

### 4.4 Direct Response — Claude with Medium Reasoning

#### `src/retrieval_agent/graph/nodes/direct_response.py`

**`_get_model_kwargs()` (~line 82)** — Same pattern as agent. Already reads `settings.reasoning_effort`. No change needed.

**Optional improvement:** Override `reasoning_effort` to `"medium"` explicitly for direct responses, regardless of the global config. This avoids wasting deep reasoning on simple conversational replies:

```python
# In direct_response's _get_model_kwargs():
kwargs["reasoning_effort"] = "medium"  # Direct responses don't need deep thinking
```

### 4.5 Reflect Node — Primary Model with Medium Reasoning

#### `src/retrieval_agent/graph/nodes/reflect.py`

**`_get_reflect_generator()` (~line 45)** — Uses a lazy `LLMGenerator()` singleton. This will automatically pick up the primary model (Claude) from config.

**The `generate_structured` call (~line 161)** — Add `reasoning_effort="medium"`:

```python
assessment = await _get_reflect_generator().generate_structured(
    response_model=ReflectionAssessment,
    prompt=prompt,
    system_prompt="...",
    temperature=0.0,
    reasoning_effort="medium",  # NEW
)
```

### 4.6 Verify Node — Primary Model with High Reasoning

#### `src/retrieval_agent/graph/nodes/verify.py`

**`_get_verify_generator()` (~line 39)** — Same singleton pattern, will use Claude.

**The `generate_structured` call (~line 116)** — Add `reasoning_effort="high"`:

```python
assessment = await asyncio.wait_for(
    _get_verify_generator().generate_structured(
        response_model=GroundingAssessment,
        prompt=prompt,
        system_prompt="...",
        temperature=0.0,
        max_retries=1,
        reasoning_effort="high",  # NEW
    ),
    timeout=VERIFY_LLM_TIMEOUT_SECONDS,
)
```

**Note:** The 20-second timeout (`VERIFY_LLM_TIMEOUT_SECONDS`) may need increasing for Claude with `high` reasoning effort, as Claude's thinking phase can take longer. Recommend increasing to 30 seconds and making it configurable.

### 4.7 Cypher Generation — Primary Model with High Reasoning

#### `src/retrieval_agent/tools/definitions/graph/graph_search.py`

**`_generate_cypher_query` (~line 196) and `_generate_cypher_candidates` (~line 234):**

Both use `generator.generate_structured()`. The generator is a `LLMGenerator` singleton that reads from `generation.model` — which will now be Claude. Add `reasoning_effort="high"`:

```python
draft = await generator.generate_structured(
    response_model=CypherDraft,
    prompt=prompt,
    system_prompt=system_prompt,
    temperature=0.0,
    max_tokens=None,
    max_retries=2,
    reasoning_effort="high",  # NEW
)
```

### 4.8 Lightweight Tasks — Structured Model (Gemini)

These call sites should use `generation.structured_model` instead of `generation.model`.

#### `src/retrieval_agent/graph/nodes/finalize.py`

**`_get_confidence_generator()` (~line 59)** — This creates a `LLMGenerator()` singleton. To use the structured model, either:

**(Option A — Recommended):** Pass `model=settings.structured_model` explicitly at the call site:

```python
result = await _get_confidence_generator().generate_structured(
    response_model=ConfidenceAssessment,
    prompt=prompt,
    system_prompt="...",
    temperature=0.0,
    max_retries=1,
    model=get_settings().generation.structured_model,  # NEW: use Gemini
    reasoning_effort=get_settings().generation.structured_reasoning_effort,  # NEW
)
```

**(Option B):** Create a separate `LLMGenerator` initialized with `structured_model`. This is cleaner but more work.

#### `src/retrieval_agent/tools/definitions/utility/_llm_helpers.py`

**`get_tool_llm_config()` (~line 30)** — Currently reads `settings.model`. Change to read `settings.structured_model`:

```python
def get_tool_llm_config() -> ToolLLMConfig:
    settings = get_settings().generation
    # Use the structured (lightweight) model for utility tools
    model = settings.structured_model or settings.model  # fallback to primary
    # ...
    return ToolLLMConfig(
        model=model,
        vertex_kwargs=vertex_kwargs,
        instructor_client=client,
    )
```

This automatically routes `summarize` and `mermaid` to Gemini.

#### `src/retrieval_agent/api/routes/health.py`

The LLM health probe should use `structured_model` since it's just a connectivity check. Find the `litellm.acompletion` call and change the model source:

```python
model = get_generation_config().structured_model or get_generation_config().model
```

---

## 5. What NOT to Change

| Item | Reason |
|------|--------|
| Graph topology | No new nodes/edges. The existing flow handles everything needed. |
| `model_override` mechanism | Must continue working for A/B testing. Override applies to primary model only. |
| Evaluation pipeline config | `evaluation.yaml` has its own `pipeline.model` — keep separate. |
| System prompt structure | Claude handles XML-tagged prompts well. Keep the existing `AGENT_SYSTEM_PROMPT`. |
| Tool binding (`bind_tools`) | `ChatLiteLLM.bind_tools()` works with Claude via LiteLLM transparently. |
| Streaming behavior | `ChatLiteLLM(streaming=True)` with `ainvoke` works for Claude — LangChain handles provider differences. |
| Conversation checkpointing | Model choice doesn't affect state serialization. |
| Observability/Phoenix | OTel instrumentation captures model name automatically from LiteLLM spans. |

---

## 6. Claude-Specific Considerations

### 6.1 Multimodal Support

Claude Sonnet 4.6 supports images and PDFs via base64 — same pattern as Gemini. The agent already sends documents as multimodal message content. **No changes needed** for document handling.

### 6.2 Tool Calling Format

LiteLLM translates between OpenAI-style tool definitions and Claude's native format. Key points:

- **Parallel tool calls:** Claude supports them natively. The agent's parallel tool calling pattern works.
- **Tool choice:** The agent uses default tool choice (auto). Claude supports `auto`, `any`, and `none`.
- **Tool call IDs:** Claude generates its own tool call IDs. LiteLLM handles the format translation.

### 6.3 Context Window

Claude Sonnet 4.6 has a **200K token** context window (vs Gemini's 1M). For the typical RAG workload (system prompt ~15K chars + conversation history + tool results), this is more than sufficient. However, very long conversations may need monitoring.

### 6.4 Max Tokens and Thinking Budget

**Critical:** When Claude uses extended thinking, thinking tokens and output tokens share the `max_tokens` budget. The current `max_tokens: 16384` should be sufficient, but if responses get truncated, increase to `32768`.

### 6.5 Instructor Mode

The current `instructor.Mode.JSON` (line 85 of `llm.py`) should work with Claude via LiteLLM. If validation issues arise, `instructor.Mode.TOOLS` is the recommended fallback for Claude, as it uses Claude's native tool calling for structured output.

### 6.6 Temperature

Claude's optimal temperature for tool calling is `0.0-0.3` (same range currently configured). No change needed.

---

## 7. Testing Strategy

### 7.1 Phase 1: Smoke Tests (30 min)

1. Change `generation.model` to `vertex_ai/claude-sonnet-4-6` in config
2. Start server locally
3. Send "hello" → verify direct_response works with Claude
4. Send a knowledge-base query → verify agent calls tools and responds
5. Check logs: confirm `model=vertex_ai/claude-sonnet-4-6` in log entries

### 7.2 Phase 2: Tool Calling Verification (1 hour)

1. **Parallel tool calls:** Send a query that triggers 2+ tools simultaneously
2. **Sequential tool calls:** Send a query requiring multi-round tool use (search → analyze → deeper search)
3. **Cypher generation:** Send a graph-specific query, verify Cypher quality
4. **Personal RAG:** Send a query with uploaded documents
5. **Mixed tools:** Send a query that uses vector search + web search + date_time

### 7.3 Phase 3: Structured Output Verification (30 min)

1. **Planner:** Verify `QueryExecutionPlan` Pydantic output is valid
2. **Reflect:** Verify `ReflectionAssessment` output after tool round
3. **Verify:** Verify `GroundingAssessment` catches ungrounded claims
4. **Confidence:** Verify `ConfidenceAssessment` with the structured model (Gemini)
5. **Summarize/Mermaid:** Verify utility tools work with Gemini

### 7.4 Phase 4: Reasoning Effort Comparison (1 hour)

For the **same query**, compare responses at different reasoning effort levels:
- `low` vs `medium` vs `high` for agent_node
- Check: tool selection quality, citation accuracy, response completeness
- Measure: latency per level

### 7.5 Phase 5: Model Override Fallback (15 min)

1. Send a request with `model_override=vertex_ai/gemini-2.5-flash` in configurable
2. Verify agent uses Gemini for that request
3. Verify subsequent requests return to Claude

### 7.6 Phase 6: Full E2E Conversation (30 min)

Multi-turn conversation with:
- Turn 1: Greeting (direct_response path)
- Turn 2: Knowledge base question (full agent path with tools)
- Turn 3: Follow-up question referencing turn 2 (context continuity)
- Turn 4: Complex multi-part question (planner + parallel tools)

Inspect Phoenix traces for each turn: model used, tool calls, latency, token counts.

---

## 8. Risks and Mitigations

| Risk | Likelihood | Impact | Mitigation |
|------|-----------|--------|------------|
| Claude on Vertex AI region unavailable for project | Low | High | Pre-verified: `europe-west4` is supported. Fallback: `us-east5` or `global` endpoint. |
| `ChatLiteLLM.bind_tools()` incompatible with Claude tool format | Low | High | LiteLLM has day-0 Claude 4.6 support. Test with simple tool call first. If fails, try `langchain-anthropic`'s `ChatAnthropic` as alternative. |
| `reasoning_effort` not forwarded to Claude via LiteLLM | Medium | Medium | LiteLLM maps `reasoning_effort` to Claude's `effort` parameter. Verify in integration test. If not mapped, pass via `model_kwargs` directly. |
| Instructor structured output fails with Claude on Vertex AI | Medium | Medium | Known LiteLLM issue #18625. Fallback: switch from `Mode.JSON` to `Mode.TOOLS`. |
| System prompt behavior differs (Claude vs Gemini) | High | Low | Claude excels at XML-structured prompts — may actually improve. Monitor first 50 queries, iterate if needed. |
| Higher latency on Claude vs Gemini Flash | Certain | Medium | Acceptable per requirements. `reasoning_effort: medium` for non-critical paths reduces overhead. |
| 200K context window hit on very long conversations | Low | Medium | Current `max_tool_history_turns: 10` and truncation limits prevent this. Add monitoring for token count warnings. |
| `max_tokens` too low with thinking enabled | Medium | Medium | Start with 16384, increase to 32768 if responses truncate. Monitor `finish_reason` in logs. |
| Cost increase (~6x on critical path) | Certain | Accepted | Explicitly deprioritized by stakeholder. |

---

## 9. Future Enhancements (Out of Scope)

These are documented for future planning but **not part of this implementation:**

### 9.1 Query Decomposition Sub-Agent

A dedicated Claude call **before** the planner that breaks complex multi-part questions into atomic sub-queries. Each sub-query would be routed independently through the tool pipeline. This would improve answer quality for questions like "Compare the billing terms in contract A vs contract B and summarize the differences."

### 9.2 Adaptive Model Selection

Use Haiku/Flash for simple queries (greetings, classifications) and Sonnet for complex ones. Requires a lightweight classifier as the first step — adds latency but reduces cost for simple queries.

### 9.3 Extended Thinking / Adaptive Thinking

Enable Claude's `thinking: {type: "adaptive"}` for the agent node, letting it self-regulate reasoning depth. Requires:
- LiteLLM support verification for `thinking` parameter
- Thinking block preservation in the tool-calling loop (Claude requires thinking blocks to be passed back)
- May conflict with streaming behavior

### 9.4 Multi-Agent Supervisor Pattern

A supervisor agent that spawns specialized sub-agents (research, analysis, synthesis). Significant architecture change — would require new nodes, state fields, and potentially a nested LangGraph subgraph.

### 9.5 Claude Prompt Caching

Anthropic offers up to 90% cost savings via prompt caching. The system prompt (~15K chars) is identical across requests — caching it would dramatically reduce input token costs. Requires LiteLLM support for `cache_control` markers.

---

## 10. Implementation Summary

### Files to Create/Modify

| File | Change |
|------|--------|
| `configs/generation.yaml` | Add `structured_model`, `structured_reasoning_effort`; update defaults |
| `src/retrieval_agent/core/config.py` | Add fields to `GenerationConfig` |
| `src/retrieval_agent/generation/llm.py` | Add `reasoning_effort` param to `generate_structured()` |
| `src/retrieval_agent/graph/nodes/agent.py` | Pass `reasoning_effort` to planner's `generate_structured` call |
| `src/retrieval_agent/graph/nodes/direct_response.py` | Override `reasoning_effort` to `"medium"` |
| `src/retrieval_agent/graph/nodes/reflect.py` | Pass `reasoning_effort="medium"` to `generate_structured` |
| `src/retrieval_agent/graph/nodes/verify.py` | Pass `reasoning_effort="high"` to `generate_structured`; consider increasing timeout |
| `src/retrieval_agent/tools/definitions/graph/graph_search.py` | Pass `reasoning_effort="high"` to Cypher `generate_structured` calls |
| `src/retrieval_agent/graph/nodes/finalize.py` | Use `structured_model` + `structured_reasoning_effort` for confidence |
| `src/retrieval_agent/tools/definitions/utility/_llm_helpers.py` | Read `structured_model` instead of `model` |
| `src/retrieval_agent/api/routes/health.py` | Use `structured_model` for health probe |

### Config Changes Summary

| Setting | Before | After |
|---------|--------|-------|
| `generation.model` | `vertex_ai/gemini-3.1-flash-lite-preview` | `vertex_ai/claude-sonnet-4-6` |
| `generation.reasoning_effort` | `medium` | `high` |
| `generation.structured_model` | (new) | `vertex_ai/gemini-2.5-flash` |
| `generation.structured_reasoning_effort` | (new) | `medium` |
| `generation.google.location` | `global` | `europe-west4` |

### Reasoning Effort Per Call Site

| Call site | Model | Effort | How set |
|-----------|-------|--------|---------|
| agent_node | Claude Sonnet 4.6 | `high` | From `generation.reasoning_effort` (config) |
| direct_response | Claude Sonnet 4.6 | `medium` | Hardcoded override in `direct_response.py` |
| planner | Claude Sonnet 4.6 | `high` | Explicit param in `_build_model_driven_plan_guidance` |
| reflect | Claude Sonnet 4.6 | `medium` | Explicit param in `reflect_node` |
| verify | Claude Sonnet 4.6 | `high` | Explicit param in `verify_node` |
| Cypher gen | Claude Sonnet 4.6 | `high` | Explicit param in `graph_search.py` |
| confidence | Gemini 2.5 Flash | `medium` | From `generation.structured_reasoning_effort` (config) |
| summarize | Gemini 2.5 Flash | `medium` | Via `_llm_helpers.py` |
| mermaid | Gemini 2.5 Flash | `medium` | Via `_llm_helpers.py` |
| health probe | Gemini 2.5 Flash | (none) | Simple ping, no reasoning needed |

### Estimated Lines Changed

| File | Lines |
|------|-------|
| `generation.yaml` | ~15 (config additions + comment updates) |
| `config.py` | ~8 (new fields + defaults) |
| `llm.py` | ~8 (new parameter + forwarding) |
| `agent.py` | ~3 (planner reasoning_effort) |
| `direct_response.py` | ~2 (reasoning_effort override) |
| `reflect.py` | ~2 (reasoning_effort param) |
| `verify.py` | ~3 (reasoning_effort + timeout) |
| `graph_search.py` | ~4 (reasoning_effort on 2 calls) |
| `finalize.py` | ~4 (model + reasoning_effort params) |
| `_llm_helpers.py` | ~3 (structured_model read) |
| `health.py` | ~2 (model source change) |
| **Total** | **~54 lines** |
