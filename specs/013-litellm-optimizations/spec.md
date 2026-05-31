# Spec 013: LiteLLM Optimizations — Effort Tuning & Prompt Caching

**Created:** 2026-04-16
**Status:** Draft
**Priority:** Medium (latency + cost reduction)

---

## 1. Problem Statement

All graph nodes currently run with `reasoning_effort: "medium"` regardless of task
complexity. Lightweight nodes (gate, finalize) pay the same token and latency cost
as heavyweight nodes (agent, planner, verify). Additionally, the large system prompt
(tool guides, instructions) is re-tokenized from scratch on every LLM call — Claude's
prompt caching could eliminate ~90% of that cost.

## 2. Goals

1. **Per-node effort tuning**: right-size `reasoning_effort` per node to reduce
   latency and token spend without degrading quality.
2. **Prompt caching for Claude on Vertex AI**: enable Anthropic's ephemeral prompt
   cache so repeated system prompts are served from cache.

---

## 3. Optimization A: Per-Node Reasoning Effort Tuning

### 3.1 Background

LiteLLM maps `reasoning_effort` to provider-specific mechanisms:
- **Gemini**: `thinkingConfig` levels (disable/low/medium/high)
- **Claude 4.6**: `output_config={"effort": ...}` (low/medium/high; Opus 4.6 also supports "max")

The effort parameter affects all tokens: text responses, tool calls, and extended
thinking. Lower effort = fewer tool calls, shorter explanations, faster responses.

### 3.2 Current State

All 7 nodes use `reasoning_effort: "medium"` (set in `configs/generation.yaml`).

### 3.3 Proposed Changes

| Node | Current | Proposed | Rationale |
|---|---|---|---|
| `agent` | medium | medium | Core reasoning + tool selection — needs balanced quality |
| `planner` | medium | medium | Query decomposition, entity resolution — keep balanced |
| `verify` | medium | high | Grounding assessment is quality-critical; worth extra tokens |
| `gate` | medium | low | Binary classification (greeting vs substantive) — trivial task |
| `direct_response` | medium | low | Simple conversational replies — no reasoning needed |
| `reflect` | medium | medium | Evidence evaluation between rounds — keep balanced |
| `finalize` | medium | low | Confidence scoring + intent classification — structured output |

**Expected impact**: Gate and finalize run on every request. Direct response runs on
~30% of requests (greetings, clarifications). Reducing these to `low` effort should
yield measurable latency and token savings.

### 3.4 Evaluation Plan

1. Run the golden query suite (`make golden-suite`) with current `medium` baseline.
   Record per-node latency p50/p95 and token counts.
2. Apply proposed effort levels.
3. Re-run golden suite. Compare:
   - Latency change per node
   - Token count change per node
   - Quality scores (must not regress: gate accuracy, confidence calibration)
4. If quality holds, ship. If gate or finalize degrade, revert to `medium`.

### 3.5 Implementation

Config-only change in `configs/generation.yaml` — no code changes needed:

```yaml
gate_reasoning_effort: "low"
direct_response_reasoning_effort: "low"
finalize_reasoning_effort: "low"
verify_reasoning_effort: "high"
```

### 3.6 Risks

- `low` effort on gate could misclassify edge cases (e.g., "hello, what billing
  plans do you have?" is substantive but starts with a greeting).
- `low` effort on finalize could produce less calibrated confidence scores.
- Mitigated by golden suite evaluation before/after.

---

## 4. Optimization B: Prompt Caching for Claude on Vertex AI

### 4.1 Background

Anthropic supports ephemeral prompt caching: mark the system prompt with
`cache_control: {"type": "ephemeral"}` and subsequent calls with the same prefix
get a ~90% discount on prompt tokens. The cache has a 5-minute TTL.

LiteLLM 1.83+ supports this on Vertex AI (with `scope` field stripping fix from
v1.81.14).

### 4.2 Current State

No prompt caching is used. The agent system prompt (tool guides, persona
instructions, conversation rules) can be 3,000-8,000 tokens and is identical across
requests within the same configuration.

### 4.3 Requirements

- Minimum cached prefix: ~2,048 tokens (model-dependent; our system prompt exceeds this).
- `cache_control` must be placed inside message content blocks, not at the message level.
- Vertex AI does NOT support the `scope` field — LiteLLM strips it automatically.
- `ChatLiteLLM` (used in agent node) constructs messages internally via LangChain;
  injecting `cache_control` requires either:
  - (a) Patching message construction in `ChatLiteLLM`, or
  - (b) Using a LiteLLM `input_callback` to inject `cache_control` before dispatch, or
  - (c) Switching agent node to use `litellm.acompletion()` directly instead of
    `ChatLiteLLM` (bigger refactor).

### 4.4 Investigation Tasks

1. **Feasibility spike**: Test `cache_control` injection via `input_callback` on a
   standalone script calling `vertex_ai/claude-sonnet-4-6` with a large system prompt.
   Verify `cache_read_input_tokens > 0` in the usage response.
2. **Integration path**: Determine whether `ChatLiteLLM` passes `cache_control`
   through to LiteLLM or strips it. If stripped, evaluate option (b) or (c).
3. **Cost measurement**: Run 10 sequential queries with the same system prompt.
   Compare `cache_creation_input_tokens` (first call) vs `cache_read_input_tokens`
   (subsequent calls). Calculate cost savings.
4. **Structured output compatibility**: Verify prompt caching works with Instructor
   structured output (used by gate, reflect, finalize, verify, planner).

### 4.5 Implementation Sketch

**Option A — LiteLLM callback (least invasive)**:
```python
def inject_cache_control(kwargs, completion_type, model):
    """LiteLLM input callback to add cache_control to system messages."""
    messages = kwargs.get("messages", [])
    for msg in messages:
        if msg.get("role") == "system":
            content = msg.get("content", "")
            if isinstance(content, str) and len(content) > 500:
                msg["content"] = [
                    {"type": "text", "text": content,
                     "cache_control": {"type": "ephemeral"}}
                ]
    return kwargs

litellm.input_callback = [inject_cache_control]
```

**Option B — Direct in agent node**: Modify `_build_system_message()` to return
a message with `cache_control` when the model is Claude.

### 4.6 Risks

- Silent failures: if cached prefix is below minimum tokens, caching is silently
  skipped (no error, no savings).
- Cache TTL (5 min) means cold-start queries won't benefit. High-traffic
  deployments benefit most.
- Vertex AI-specific quirks may surface. LiteLLM has had bugs with `cache_control`
  placement (issue #20418, fixed in recent versions).

### 4.7 Success Criteria

- `cache_read_input_tokens > 0` on 80%+ of queries in a 5-minute window.
- Measurable cost reduction on prompt token billing (target: 50%+ reduction on
  system prompt tokens for sustained traffic).

---

## 5. Dependencies

- LiteLLM >= 1.83.0 (already applied)
- `litellm.modify_params = True` (already applied)
- `litellm.drop_params = True` (already applied)

## 6. Out of Scope

- Model switching (changing which model runs on which node) — that's Spec 004.
- Online evaluation changes — that's Spec 008.
- Tool registry changes — handled in Spec 012.
