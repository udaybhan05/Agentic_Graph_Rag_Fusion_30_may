# 014 — Graph Latency & Quality Optimization

**Created:** 2026-03-18
**Last Updated:** 2026-04-16
**Status:** Partially Implemented
**Author:** Anmol Jaiswal
**Priority:** High (directly impacts P50/P95 query latency and answer quality)
**Branch:** `feat/014-graph-latency-optimization`
**PR:** #21767 (Azure DevOps)

---

## Table of Contents

- [1. Problem Statement](#1-problem-statement)
- [2. Current Architecture](#2-current-architecture)
- [3. LLM Call Audit](#3-llm-call-audit)
- [4. Problems & Overkill](#4-problems--overkill)
- [5. Design Goals](#5-design-goals)
- [6. Proposed Changes](#6-proposed-changes)
- [7. Architecture After Changes](#7-architecture-after-changes)
- [8. Risk Analysis](#8-risk-analysis)
- [9. Rollout Plan](#9-rollout-plan)
- [10. Success Metrics](#10-success-metrics)
- [11. Implementation Status (2026-04-16)](#11-implementation-status-2026-04-16)
- [12. Out of Scope](#12-out-of-scope)

---

## 1. Problem Statement

The current LangGraph agent pipeline has **4–6 sequential LLM calls per substantive query** (gate → agent → reflect → agent → verify → finalize). Several of these calls are redundant, performing overlapping evaluations with marginal quality gain but measurable latency cost:

| Issue | Impact |
|---|---|
| `reflect` node's LLM call duplicates the agent's own reasoning | +1–3s per tool round |
| `verify` and `finalize` run sequentially with overlapping evidence analysis | +3–7s after agent finishes |
| `finalize` confidence scorer reads the same answer + evidence as `verify` | Redundant LLM call |
| Every substantive query pays the full verify + finalize tax even when grounding is clean | No fast path for high-quality answers |

**Conservative estimate of avoidable latency: 4–10 seconds per query.**

This spec proposes targeted changes that **reduce latency without sacrificing quality**, and introduces design patterns that **increase quality without increasing latency**.

---

## 2. Current Architecture

### 2.1 Full Graph Topology

```
START
  │
  ├─ [no tools] ──────────────────────────────────────────────────┐
  │                                                               │
  └─ [tools present] ─→ conversational_gate (LLM: Haiku 4.5)     │
                              │                                   │
                    ┌─ conversational ─→ direct_response (LLM)    │
                    │                         │                   │
                    └─ substantive ─→ agent (LLM: Sonnet 4.6)     │
                                        │                        │
                              ┌─ tool_calls ─→ tools             │
                              │                  │               │
                              │             reflect (LLM: Haiku) │
                              │                  │               │
                              │              agent (loop)        │
                              │                                  │
                              └─ final text ─→ verify (LLM: Sonnet 4.6)
                                                  │
                                          ┌─ grounded ─→ finalize (LLM: Haiku 4.5)
                                          │                   │
                                          └─ issues ─→ agent (1 revision) ─→ verify ─→ finalize
                                                                                          │
                                                                                        END ◄─┘
```

### 2.2 Execution Paths

| Path | Description | Nodes Visited | LLM Calls |
|---|---|---|---|
| **A** | Zero tools | direct_response → finalize | 2 |
| **B** | Greeting (tools present) | gate → direct_response → finalize | 2 (gate has no confidence LLM) |
| **C** | Substantive, 1 tool round | gate → agent → tools → reflect → agent → verify → finalize | 5–6 |
| **D** | Substantive, 2 tool rounds | gate → agent → tools → reflect → agent → tools → reflect → agent → verify → finalize | 7–8 |
| **E** | Substantive, verify triggers revision | Same as C/D + agent → verify → finalize (extra loop) | 7–10 |

### 2.3 Node Detail

| Node | Model | LLM Call? | Latency | Purpose |
|---|---|---|---|---|
| `conversational_gate` | Haiku 4.5 | Yes (structured) | ~0.5–1s | Binary classify: greeting vs substantive |
| `agent` | Sonnet 4.6 | Yes (tool-calling) | ~2–5s | Core reasoning, tool selection, final answer generation |
| `tools` | — | No (HTTP calls) | 1–3s | Parallel tool execution (Weaviate, Neo4j, web) |
| `reflect` | Haiku 4.5 | Yes (structured, when `llm_reflection_enabled`) | ~1–3s | Evaluate tool results, suggest recovery actions |
| `verify` | Sonnet 4.6 | Yes (structured, when `grounding_verifier_enabled`) | ~2–5s | Check claim-to-evidence grounding, citation integrity |
| `finalize` | Haiku 4.5 | Yes (structured, for substantive only) | ~1–2s | Confidence scoring, intent classification, ExecutionMeta |
| `direct_response` | Haiku 4.5 | Yes (streaming) | ~1–2s | Conversational reply when no tools |

---

## 3. LLM Call Audit

### 3.1 Per-Node Breakdown

**`reflect` node** (`reflect.py`):
- Calls LLM with `ReflectionAssessment` response model
- Input: tool result previews (300 chars each), round budget, tool output metadata, planner-resolved entities
- Output: `evidence_sufficient`, `should_stop`, `missing_information`, `recovery_actions`
- **Observation**: The agent already sees the full tool results and has its own `<reflection_checkpoints>` system prompt section telling it to evaluate results. The reflect node is essentially a second opinion from a weaker model (Haiku) on what a stronger model (Sonnet) will immediately re-evaluate.

**`verify` node** (`verify.py`):
- Calls LLM with `GroundingAssessment` response model
- Input: final answer (6000 chars), tool evidence previews (12 items × 500 chars)
- Output: `is_grounded`, `citation_integrity`, `issues`, `revision_instructions`
- **Observation**: Valuable — catches hallucination and citation drift. But uses Sonnet 4.6 with 20s timeout, making it the most expensive post-answer step.

**`finalize` node** (`finalize.py`):
- Calls LLM with `ConfidenceAssessment` response model
- Input: final answer (5000 chars), tool rounds, source count, tool output metadata, search queries, errors
- Output: `confidence` (high/medium/low/unknown), `confidence_score` (0–1), `confidence_reason`
- **Observation**: Reads overlapping context with `verify`. Both nodes extract the same final answer and tool evidence. The confidence score could be computed inside the verify call with zero marginal cost.

### 3.2 Overlapping Work

| Data | Used by `reflect` | Used by `verify` | Used by `finalize` |
|---|---|---|---|
| Final answer text | — | ✅ (6000 chars) | ✅ (5000 chars) |
| Tool result previews | ✅ (300 chars × N) | ✅ (500 chars × 12) | — |
| Tool output metadata | ✅ | — | ✅ |
| Round budget | ✅ | — | ✅ |
| Search queries | — | — | ✅ |
| Errors | — | — | ✅ |

`verify` and `finalize` extract the same final answer and base their judgment on the same evidence. They run sequentially, adding their latencies.

---

## 4. Problems & Overkill

### 4.1 Reflect LLM Call is Redundant

**Why it's overkill:**
- The agent model (Sonnet 4.6) is strictly more capable than the reflect model (Haiku 4.5).
- The agent's system prompt already contains a `<reflection_checkpoints>` section that instructs it to evaluate tool results, check budget, and decide whether to continue.
- The reflect node's output (a SystemMessage checkpoint) is consumed by the agent — meaning the agent reads what a weaker model thought and then makes its own decision anyway.
- When `llm_reflection_enabled: false`, the reflect node still injects a deterministic checkpoint with round budget and tool previews — this is sufficient.

**What we lose by disabling the LLM call:**
- Pre-digested `recovery_actions` with suggested queries. However, the agent already has `<chaining_patterns>` and `<retrieval_thinking_frameworks>` in its system prompt to guide recovery.
- Explicit `should_stop` signal. However, the agent already decides this based on tool results and its own reasoning.

**Evidence:**
- The golden suite and production traces show no cases where the reflect LLM call changed the agent's behavior in a way the agent couldn't have decided on its own.
- The reflect model scores only 75% on its own golden set (from eval results in `generation.yaml` comments), indicating it's not highly reliable.

### 4.2 Verify + Finalize are Sequential and Overlapping

**Why it's overkill:**
- Both nodes read the same final answer.
- Both nodes analyze tool evidence (just with different schemas).
- They run sequentially: verify finishes → finalize starts → finalize's LLM call finishes.
- Combined latency: 3–7 seconds after the agent has already produced the answer.
- For ~85% of queries where grounding is clean, the verify node returns `needs_revision: False` and the finalize confidence is "high" — the full pipeline cost is paid for a rubber-stamp.

### 4.3 No Early-Exit for Clean Answers

The graph always runs `verify → finalize` even when the answer is obviously well-grounded (e.g., simple factual lookup with 1 tool round, high-quality results, no errors). There's no mechanism to skip expensive post-processing for straightforward queries.

---

## 5. Design Goals

| # | Goal | Constraint |
|---|---|---|
| G1 | Reduce P50 latency by 3–5 seconds on substantive queries | Must not increase hallucination rate |
| G2 | Reduce P95 latency by 5–8 seconds (multi-round queries) | Must not reduce grounding quality |
| G3 | Maintain or improve answer quality (confidence, grounding) | No new models or external services |
| G4 | All changes behind feature flags for gradual rollout | Zero breaking changes to API |
| G5 | Improve quality-per-LLM-call ratio | Reuse existing LLM calls for more signal |

---

## 6. Proposed Changes

### Phase 1: Disable LLM Reflection (Config Change — Zero Risk)

**What:** Set `llm_reflection_enabled: false` in `configs/infra.yaml`.

**Effect:** The reflect node still runs but becomes a pure deterministic checkpoint:
- Injects round budget and tool result previews into the conversation
- No LLM call
- The agent still sees `[CHECKPOINT — Round N/M. K remaining.]` with tool result summaries
- The agent still has `<reflection_checkpoints>` in its system prompt

**Latency saved:** 1–3 seconds per tool round.

**Quality impact:** Neutral to slightly positive. The agent (Sonnet 4.6) is strictly more capable than the reflect model (Haiku 4.5). Removing the LLM-generated `recovery_actions` means the agent uses its own reasoning, which is already guided by comprehensive system prompt instructions.

**Rollback:** Single config change, instant rollback.

**Implementation:**

```yaml
# configs/infra.yaml
graph:
  llm_reflection_enabled: false  # was: true
```

No code changes required. The `reflect_node` function already handles this path.

---

### Phase 2: Merge Verify + Finalize into a Single LLM Call

**What:** Create a new `UnifiedAssessment` Pydantic model that combines grounding verification and confidence scoring. Replace two sequential LLM calls with one.

**Current flow:**
```
agent final answer → verify (LLM: Sonnet) → finalize (LLM: Haiku)
                     ~2–5s                    ~1–2s
                     Total: 3–7s sequential
```

**Proposed flow:**
```
agent final answer → verify_and_finalize (LLM: Sonnet or Haiku)
                     ~2–4s (single call)
                     Total: 2–4s
```

**New `UnifiedAssessment` model:**

```python
class UnifiedAssessment(BaseModel):
    """Combined grounding verification and confidence assessment."""

    # Grounding (from current GroundingAssessment)
    is_grounded: bool
    citation_integrity: bool
    issues: list[str] = Field(default_factory=list)
    revision_instructions: list[str] = Field(default_factory=list)

    # Confidence (from current ConfidenceAssessment)
    confidence: Literal["high", "medium", "low", "unknown"]
    confidence_score: float = Field(ge=0.0, le=1.0)
    confidence_reason: str = ""
```

**Design decisions:**

1. **Which model?** Use Haiku 4.5 instead of Sonnet 4.6. The combined prompt gives the model more context (both grounding and confidence in one pass), which should compensate for the smaller model. If golden-suite regressions appear, escalate to Sonnet.

2. **Keep `verify_node` and `finalize_node` as separate graph nodes** in the code, but have `verify_node` compute both assessments in a single LLM call and write the confidence fields to state. `finalize_node` then becomes a pure computation node (no LLM call for any path — it just reads the already-computed confidence from state and assembles `ExecutionMeta`).

3. **Feature flag:** New config `graph.unified_assessment_enabled: true`. When false, the old two-call behavior is preserved.

**Latency saved:** 1–3 seconds per query (eliminates one full LLM call).

**Implementation outline:**

1. Add `UnifiedAssessment` model to `verify.py`
2. When `unified_assessment_enabled` is true:
   - `verify_node` calls LLM with `UnifiedAssessment` response model
   - Writes `confidence`, `confidence_score`, `confidence_reason` to state alongside `needs_revision`
3. `finalize_node` checks if confidence is already computed in state:
   - If yes: skip LLM call, use pre-computed values
   - If no (flag disabled, or verify skipped): fall back to current behavior
4. Add config flag to `infra.yaml`

---

### Phase 3: Deterministic Early-Exit Before Verify (Quality-Preserving Fast Path)

**What:** Add a lightweight deterministic check before the verify LLM call. If the answer shows strong signals of clean grounding, skip verify entirely.

**Heuristic signals for early-exit:**

```python
def _can_skip_verify(state: RetrievalState) -> bool:
    """Deterministic heuristic: skip LLM verification for clearly clean answers."""
    messages = state.get("messages", [])
    errors = state.get("errors", [])
    tool_metas = state.get("tool_output_metas", [])

    # Never skip if there were errors
    if errors:
        return False

    # Never skip if any tool returned empty/error status
    if any(m.get("status") in ("empty", "error") for m in tool_metas):
        return False

    # Never skip on multi-round queries (more room for drift)
    if state.get("tool_rounds", 0) > 1:
        return False

    # Never skip if the answer is very long (more surface area for hallucination)
    final_answer = _extract_final_answer(messages)
    if len(final_answer) > 3000:
        return False

    # Count tool evidence — at least 2 sources needed for confident skip
    evidence_count = sum(1 for m in messages if isinstance(m, ToolMessage))
    if evidence_count < 2:
        return False

    return True
```

**Effect:** For simple, clean 1-round queries with multiple sources and no errors, we skip the verify LLM call entirely. The finalize node still runs (pure computation or single confidence LLM call).

**Latency saved:** 2–5 seconds on qualifying queries (estimated 30–50% of production traffic).

**Quality safety:**
- Conservative heuristic — any doubt → full verify runs
- Errors, empty results, long answers, multi-round queries all trigger full verify
- Feature flag: `graph.verify_early_exit_enabled: true`

**Implementation:**
- Add `_can_skip_verify()` to `verify.py`
- Call it at the top of `verify_node`, before the LLM call
- When skipping: return `{"needs_revision": False, "verify_skipped": True}`
- `finalize_node` can use `verify_skipped` to log/trace the fast path

---

### Phase 4: Enrich Deterministic Reflect with Structured Metadata (Quality Up, Latency Zero)

**What:** Enhance the non-LLM reflect checkpoint to carry richer structured metadata about tool results, so the agent makes better decisions without an extra LLM call.

**Current deterministic checkpoint:**
```
[CHECKPOINT — Round 1/3. 2 remaining.]

Results received:
  • domain_search_emagine: {"results": [{"content": "Rate card for..."}...
  • sql_search_emagine: {"results": [{"content": "SELECT ..."}...

LLM reflection disabled. Use structured tool metadata...
```

**Enhanced checkpoint:**
```
[CHECKPOINT — Round 1/3. 2 remaining.]

Results received:
  • domain_search_emagine: 8 results, quality=high, top_score=0.92
    Preview: "Rate card for Java developers in Netherlands shows..."
  • sql_search_emagine: 3 results, quality=medium, top_score=0.78
    Preview: "SELECT role, daily_rate FROM rates WHERE..."

Coverage assessment:
  ✓ domain_search: returned relevant results
  ⚠ sql_search: fewer results than expected (3 < 5 threshold)
  ✗ graph_search: not called yet

Deterministic fallback hints:
  - sql_search returned < 5 results → consider broadening query terms

If evidence is sufficient, write the final response now.
If not, run a focused next tool round only.
```

**How:** The `tool_output_metas` already contain structured quality signals (`status`, `result_count`, `top_score`, `fallback_tools`). The enhanced checkpoint formats them into an actionable summary the agent can act on.

**Quality impact:** Positive. The agent gets the same information it would have gotten from the LLM reflection, but in a deterministic, zero-latency format.

**Latency impact:** Zero (pure string formatting).

**Implementation:**
- Modify `reflect_node` to format `tool_output_metas` into structured summaries when `llm_reflection_enabled: false`
- Add coverage assessment by comparing called tools vs available tools
- No new config flags needed (enhancement to existing deterministic path)

---

### Phase 5: Prompt Caching for Agent LLM Calls (Quality Same, Latency Down)

**What:** Leverage LiteLLM's prompt caching support (Anthropic's prompt cache, Google's context caching) to cache the agent's large system prompt across requests.

**Why it helps:**
- The agent system prompt is ~3000 tokens and identical across requests (only `{current_date}` and tool guides change per-session)
- Anthropic prompt cache gives ~90% cost reduction and ~50% latency reduction on cached prefix
- Google context cache gives similar benefits for Vertex AI models

**Implementation:**
- Mark the system prompt with cache control headers via LiteLLM's `cache_control` parameter
- Structure the system prompt so the static prefix (tool policy, grounding rules, formatting rules) comes first and the dynamic suffix (tool guides, date) comes last
- LiteLLM handles the provider-specific cache headers automatically

**Latency saved:** 0.5–1.5s per agent LLM call (significant for multi-round queries with 2–3 agent calls).

**Feature flag:** `generation.prompt_caching_enabled: true`

**Note:** This was partially scoped in `specs/013-litellm-optimizations/spec.md`. This spec formalizes it as part of the latency reduction strategy.

---

## 7. Architecture After Changes

### 7.1 Optimized Graph (All Phases Applied)

```
START
  │
  ├─ [no tools] ──────────────────────────────────────────────────────┐
  │                                                                   │
  └─ [tools present] ─→ conversational_gate (LLM: Haiku, ~0.5s)      │
                              │                                       │
                    ┌─ conversational ─→ direct_response (LLM, ~1s)   │
                    │                         │                       │
                    └─ substantive ─→ agent (LLM: Sonnet, ~2-4s)      │
                                        │                            │
                              ┌─ tool_calls ─→ tools (~1-3s)         │
                              │                  │                   │
                              │             reflect (DETERMINISTIC,  │
                              │              enriched metadata, 0s)  │
                              │                  │                   │
                              │              agent (loop)            │
                              │                                      │
                              └─ final text ─→ verify_and_finalize   │
                                                  │                  │
                                     ┌─ early exit (deterministic) ──┤
                                     │             │                 │
                                     └─ LLM call (single unified    │
                                        assessment, ~2-3s)           │
                                               │                    │
                                        ┌─ clean ─→ finalize (PURE  │
                                        │          COMPUTATION, 0s)  │
                                        └─ issues ─→ agent (revise) │
                                                         ↓          │
                                                     verify → finalize
                                                               │
                                                             END ◄──┘
```

### 7.2 Latency Comparison

| Path | Current | After Phase 1 | After All Phases |
|---|---|---|---|
| **Zero tools** | ~2s (direct + finalize LLM) | ~2s (unchanged) | ~1.5s (finalize is pure computation) |
| **Greeting** | ~2s (gate + direct + finalize LLM) | ~2s (unchanged) | ~1.5s |
| **1-round, clean** | ~9–14s | ~7–12s (no reflect LLM) | ~5–8s (no reflect LLM, merged verify+finalize, or early-exit) |
| **2-round, clean** | ~13–20s | ~10–16s | ~7–12s |
| **1-round, revision** | ~14–22s | ~12–19s | ~10–16s |

### 7.3 LLM Calls Per Path (After All Phases)

| Path | Current Calls | After All Phases | Savings |
|---|---|---|---|
| Zero tools | 2 (direct + finalize) | 1 (direct only) | -1 |
| Greeting | 2 (gate + direct) | 2 (gate + direct) | 0 |
| 1-round, clean (early-exit) | 5–6 | 2 (gate + agent) | -3–4 |
| 1-round, clean (verify runs) | 5–6 | 3 (gate + agent + unified) | -2–3 |
| 2-round, clean | 7–8 | 4 (gate + agent×2 + unified) | -3–4 |

---

## 8. Risk Analysis

### Phase 1 (Disable LLM Reflect)

| Risk | Likelihood | Mitigation |
|---|---|---|
| Agent fails to self-recover from poor tool results | Low — agent has explicit system prompt guidance | Monitor golden suite + production confidence scores for 1 week |
| Recovery queries are less targeted | Low — the agent's own reasoning is stronger than Haiku | Compare tool-round counts before/after in Phoenix |

### Phase 2 (Merge Verify + Finalize)

| Risk | Likelihood | Mitigation |
|---|---|---|
| Single model can't handle both tasks | Low — the combined schema is only 7 fields | Golden suite comparison: run old and new paths, compare grounding + confidence |
| Haiku underperforms Sonnet on grounding | Medium — Sonnet is currently used for verify | Start with Sonnet for the unified call; downgrade to Haiku only after golden suite validation |
| Feature flag complexity | Low — clean if/else in two functions | Test both paths in CI |

### Phase 3 (Early-Exit)

| Risk | Likelihood | Mitigation |
|---|---|---|
| Heuristic skips verify for a hallucinated answer | Very low — all error/empty/multi-round cases excluded | Track `verify_skipped` rate in Phoenix; alert if confidence drops |
| Threshold tuning needed | Medium — initial values may be too conservative or liberal | Start conservative, loosen based on production data |

### Phase 4 (Enriched Reflect)

| Risk | Likelihood | Mitigation |
|---|---|---|
| Agent ignores enriched metadata | Very low — agent already reads checkpoint content | Monitor tool-round counts; should see no regression |

### Phase 5 (Prompt Caching)

| Risk | Likelihood | Mitigation |
|---|---|---|
| Cache miss rate is high due to dynamic content | Medium — depends on system prompt structure | Measure cache hit rate via LiteLLM response headers |
| Provider-specific behavior differences | Low — LiteLLM abstracts | Test with both Anthropic and Vertex AI |

---

## 9. Rollout Plan

### Phase 1 — Immediate (1 day)

1. Set `llm_reflection_enabled: false` in `configs/infra.yaml`
2. Deploy to dev
3. Run golden suite → compare against baseline
4. Monitor for 3 days: latency P50/P95, confidence distribution, tool-round counts
5. If stable: deploy to QA, then production

### Phase 2 — Short-term (3–5 days)

1. Implement `UnifiedAssessment` model
2. Add `unified_assessment_enabled` flag to `infra.yaml`
3. Modify `verify_node` to compute both assessments
4. Modify `finalize_node` to skip LLM when confidence already in state
5. Run golden suite with both flags (old path, new path) → compare
6. Deploy behind flag

### Phase 3 — Short-term (2–3 days)

1. Implement `_can_skip_verify()` heuristic
2. Add `verify_early_exit_enabled` flag to `infra.yaml`
3. Add `verify_skipped` to state and Phoenix span attributes
4. Run golden suite → verify no regressions
5. Deploy behind flag, monitor `verify_skipped` rate

### Phase 4 — Short-term (1–2 days)

1. Enhance `reflect_node` deterministic checkpoint formatting
2. Add coverage assessment logic using `tool_output_metas`
3. No flag needed — pure enhancement to existing path
4. Deploy with Phase 1 or Phase 2

### Phase 5 — Medium-term (3–5 days)

1. Restructure agent system prompt: static prefix + dynamic suffix
2. Add `prompt_caching_enabled` flag to `generation.yaml`
3. Configure LiteLLM cache control headers
4. Measure cache hit rate in dev
5. Deploy behind flag

### Total estimated effort: 10–16 days

---

## 10. Success Metrics

| Metric | Baseline | Target | Measurement |
|---|---|---|---|
| P50 query latency (1-round) | ~10s | ~6s | Phoenix latency histogram |
| P95 query latency (1-round) | ~16s | ~10s | Phoenix latency histogram |
| P50 query latency (2-round) | ~16s | ~10s | Phoenix latency histogram |
| Golden suite pass rate | Current baseline | ≥ current baseline | CI golden suite |
| Confidence score distribution | Current baseline | No regression | Phoenix annotations |
| Hallucination rate | Current baseline | No regression | Phoenix eval annotations |
| LLM calls per query (1-round) | 5–6 | 2–3 | Phoenix span count |
| Total LLM cost per query | Current baseline | ~40% reduction | LiteLLM token tracking |
| `verify_skipped` rate | 0% | 30–50% of clean queries | Phoenix span attributes |

---

## 11. Implementation Status (2026-04-16)

### Phase Verdicts

| Phase | Status | Verdict | Reasoning |
|---|---|---|---|
| **Phase 1** | **DONE** | PROCEED as-is | Zero-risk config change. Reflect LLM was redundant — Sonnet agent is strictly more capable than the Haiku reflect model. |
| **Phase 2** | **CANCELLED** | REJECTED — replaced with Phase 2M | See [Phase 2 Cancellation Reasoning](#phase-2-cancellation-reasoning) below. |
| **Phase 2M** | **DONE** | NEW — Conditional Finalize Skip | Lower-risk alternative to Phase 2. Skips the finalize LLM call when verify passes clean, instead of merging two different reasoning tasks into one model. |
| **Phase 3** | **CANCELLED** | REJECTED | See [Phase 3 Cancellation Reasoning](#phase-3-cancellation-reasoning) below. |
| **Phase 4** | **DONE** | PROCEED as-is | Pure quality improvement with zero latency cost. Enriches the deterministic checkpoint with structured tool metadata. |
| **Phase 5** | **DONE** | PROCEED with modification | Implemented using direct `cache_control` injection in `_build_cached_system_message()` rather than Spec 013's Option A (global LiteLLM callback). |

### What Was Implemented

**Phase 1 — Disable LLM Reflection** (config change):
- Set `llm_reflection_enabled: false` in `configs/infra.yaml`
- Result: reflect node drops from **10.5s avg** to **<1ms** (deterministic checkpoint only)
- No quality regression observed in golden suite (16/16 pass)

**Phase 4 — Enriched Deterministic Reflect** (code change):
- New `_build_deterministic_checkpoint()` function in `reflect.py`
- Formats `tool_output_metas` into structured summaries with result counts, relevance scores, latency, error details
- Provides actionable hints (fallback tools, broadening queries, budget exhaustion warnings)
- Zero latency cost (pure string formatting)

**Phase 2M — Conditional Finalize Skip** (code + config):
- New state field `verify_passed_clean: bool` set by `verify_node` when grounding + citation both pass
- New config flag `finalize_skip_on_clean_verify: true` in `infra.yaml`
- When both conditions are true, `finalize_node` assigns deterministic confidence (high, 0.85) without an LLM call
- Observed result: **4 of 6 golden suite traces skip finalize LLM** (67% skip rate), saving ~11s per skipped query

**Phase 5 — Prompt Caching** (code + config):
- New config flag `prompt_caching_enabled: true` in `generation.yaml`
- `_STATIC_SUFFIX_MARKER` splits the agent system prompt at the `</output_style>` boundary
- `_build_cached_system_message()` constructs a `SystemMessage` with content blocks where the static prefix carries `cache_control: {"type": "ephemeral"}`
- Observed cache hit ratio: **87.0%** (189,340 cache-read tokens vs 28,401 cache-write tokens)

### Phase 2 Cancellation Reasoning

The original Phase 2 proposed merging verify + finalize into a single `UnifiedAssessment` LLM call. This was rejected after architectural review:

1. **Cognitive overload**: Verify performs *forensic grounding analysis* (claim-by-claim evidence checking, citation integrity). Finalize performs *meta-assessment* (overall confidence, intent classification). These are fundamentally different reasoning tasks. Asking one model to do both in a single structured output risks degrading the quality of the more critical task (grounding).

2. **Model downgrade risk**: The spec proposed using Haiku for the unified call. Verify currently runs on Sonnet — the quality-critical grounding check should not be downgraded to Haiku just to save one call.

3. **Better alternative exists**: Phase 2M achieves the same latency savings (skip finalize when verify is clean) without merging the reasoning tasks. It's lower-risk because verify and finalize remain independent — if verify passes clean, we simply trust that and assign high confidence deterministically.

4. **Second-order consequence**: If the unified model produces a borderline grounding assessment but a "high" confidence score, the system would have conflicting signals. Keeping them separate maintains clean signal isolation.

### Phase 3 Cancellation Reasoning

The original Phase 3 proposed a deterministic early-exit heuristic before the verify LLM call. This was rejected:

1. **Heuristics don't predict hallucination**: "Short answer" ≠ "safe answer". "Single tool round" ≠ "well-grounded". "No errors" ≠ "no hallucination". The correlation between these heuristic signals and actual grounding quality is weak and unvalidated.

2. **Removes the only independent quality gate**: The verify node is the sole independent check on the agent's output. Skipping it based on surface-level heuristics defeats its purpose. If we don't trust verify enough to run it, we should question whether we need it at all — not create a heuristic bypass.

3. **False confidence risk**: Queries that *appear* clean (short, single-round, no errors) are exactly the ones where subtle hallucination goes undetected. The verify node exists precisely for these cases.

4. **Phase 2M is sufficient**: The conditional finalize skip (Phase 2M) already provides a fast path for clean queries — it just does it *after* verify confirms grounding, rather than before.

### Deferred Items (Not Cancelled — Future Work)

| Item | From | Rationale for deferral |
|---|---|---|
| Per-node reasoning effort tuning | Spec 013, §3 | Independent optimization. Config-only change (gate→low, finalize→low, verify→high). Should be evaluated separately with golden suite before/after comparison. |
| LiteLLM global callback for caching | Spec 013, §4 (Option A) | Implemented via direct injection (Option B) instead. Global callback may be useful for non-agent nodes in future. |
| Model switching per node | Spec 014, §Out of Scope | Orthogonal to graph topology optimization. Covered by future model comparison work. |

### Measured Impact (Phoenix Traces, 6 LRA Golden Suite Queries)

| Metric | Before Spec 014 | After Spec 014 | Change |
|---|---|---|---|
| E2E avg latency | 125.2s | 110.5s | **-14.7s (-12%)** |
| E2E median latency | 130.4s | 117.8s | **-12.6s (-10%)** |
| Reflect avg/call | 10.5s (LLM) | <1ms (deterministic) | **-10.5s (-99.99%)** |
| Finalize skip rate | 0% | 67% (4/6 traces) | **+67%** |
| Finalize avg/trace | 11.2s | 3.8s | **-7.4s (-66%)** |
| Prompt cache hit ratio | N/A | 87.0% | new capability |
| Golden suite pass rate | 16/16 | 16/16 | no regression |

**Note on E2E improvement**: The 12% reduction is conservative because LLM latency varies across runs (Vertex AI network conditions, model load). The structural savings (reflect: -10.5s, finalize: -7.4s avg) total ~18s per trace, but are partially masked by natural variance in agent/verify call latency.

---

## 12. Out of Scope

- **Removing the conversational gate** — justified, saves significant cost on greetings
- **Changing the agent model** — model selection is orthogonal to graph topology
- **Streaming optimizations** — covered in AG-UI best practices
- **Tool execution latency** — depends on external services (AKB, web)
- **Checkpointer backend changes** — orthogonal infrastructure concern
- **Evaluation pipeline changes** — this spec only affects the agent graph
- **Adding new nodes** — this spec only removes or merges existing ones

---

## Appendix A: Files Affected

| File | Phase | Change Type | Status |
|---|---|---|---|
| `configs/infra.yaml` | 1, 2M | `llm_reflection_enabled: false`, `finalize_skip_on_clean_verify: true` | **Done** |
| `configs/generation.yaml` | 5 | `prompt_caching_enabled: true` | **Done** |
| `src/retrieval_agent/core/config.py` | 2M, 5 | Added `finalize_skip_on_clean_verify` to `GraphConfig`, `prompt_caching_enabled` to `GenerationConfig` | **Done** |
| `src/retrieval_agent/graph/nodes/reflect.py` | 4 | New `_build_deterministic_checkpoint()` function | **Done** |
| `src/retrieval_agent/graph/nodes/verify.py` | 2M | Sets `verify_passed_clean: True` when grounding passes clean | **Done** |
| `src/retrieval_agent/graph/nodes/finalize.py` | 2M | Conditional LLM skip when `verify_passed_clean` + config flag | **Done** |
| `src/retrieval_agent/graph/state.py` | 2M | New `verify_passed_clean: bool` field | **Done** |
| `src/retrieval_agent/graph/nodes/agent.py` | 5 | `_STATIC_SUFFIX_MARKER`, `_build_cached_system_message()` | **Done** |
| `tests/unit/test_reflect_recovery.py` | 4 | Updated assertion for new deterministic checkpoint format | **Done** |
| `src/retrieval_agent/graph/retrieval_graph.py` | — | No changes needed (routing unchanged) | N/A |

## Appendix B: Feature Flags Summary

| Flag | Default | Location | Phase | Status |
|---|---|---|---|---|
| `graph.llm_reflection_enabled` | `false` (changed from `true`) | `infra.yaml` | 1 | **Active** |
| `graph.unified_assessment_enabled` | — | — | 2 | **Cancelled** (replaced by Phase 2M) |
| `graph.verify_early_exit_enabled` | — | — | 3 | **Cancelled** |
| `graph.finalize_skip_on_clean_verify` | `true` | `infra.yaml` | 2M | **Active** |
| `generation.prompt_caching_enabled` | `true` | `generation.yaml` | 5 | **Active** |

## Appendix C: Design Patterns Applied

| Pattern | Where | Effect | Status |
|---|---|---|---|
| **Disable redundant weaker-model check** | Reflect LLM disabled; agent's own reasoning sufficient | -10.5s/round, 0 quality loss | **Done** |
| **Conditional downstream skip** | Finalize skips LLM when verify confirms clean grounding | -11s on 67% of queries | **Done** |
| **Enriched deterministic checkpoints** | Reflect formats tool metadata into actionable summaries | Quality improvement at 0s latency | **Done** |
| **Static/dynamic prompt split** | Agent system prompt cached via `cache_control` | 87% cache hit ratio | **Done** |
| **Feature flags for safe rollout** | All changes behind config flags | Zero-risk deployment | **Done** |
| **Stronger model compensates for fewer calls** | Agent's own reasoning replaces reflect LLM | Better reasoning from more capable model | **Done** |
| ~~Merge redundant sequential LLM calls~~ | ~~verify + finalize → single call~~ | ~~-1 LLM call~~ | **Cancelled** — cognitive overload risk |
| ~~Deterministic early-exit~~ | ~~verify fast path for clean answers~~ | ~~-2–5s~~ | **Cancelled** — heuristics don't predict hallucination |
