# Implementation Plan: Lean Agent Architecture

**Branch**: `017-lean-agent-architecture` | **Date**: 2026-03-18 | **Spec**: [spec.md](spec.md)
**Input**: Feature specification from `/specs/017-lean-agent-architecture/spec.md`

## Summary

Collapse the five-node agent graph (`conversational_gate → agent → planner → verify → finalize`) into a two-path topology where tool-using queries run a single pure ReAct loop (`agent ⇄ tools/reflect`) and tools-disabled queries run a fast direct-response path. Quality is preserved by (a) iterative refinement inside the ReAct loop, (b) explicit pre-response review in the consolidated system prompt, and (c) agent-self-declared confidence/grounding via an `<agent_metadata>` XML tag parsed deterministically by `finalize`. Each phase has an independent feature flag for instant rollback.

## Technical Context

**Language/Version**: Python 3.13+
**Primary Dependencies**: LangGraph 1.0+, LangChain Core (BaseTool, add_messages), LiteLLM, Instructor (structured output no longer used by finalize/gate), Anthropic Claude Sonnet 4.6, Haiku 4.5, Pydantic v2, structlog
**Storage**: N/A (stateless graph; conversation state in existing checkpointer + cross-session store from Spec 016)
**Testing**: pytest (unit + integration), LangGraph golden suite, Phoenix batch evaluation
**Target Platform**: Linux container (GKE), macOS (dev)
**Project Type**: Single Python package (LangGraph agent) + downstream consumers (glass-box-be, glass-box-fe, retrieval-agent-ui)
**Performance Goals**: P50 −50%, P95 −40% on tool-using queries; hallucination/qa equal or better
**Constraints**: No downstream breaking changes; SSE contract preserved; all recent fixes (PRs #21794, #21800) preserved; each phase independently rollback-able via feature flag
**Scale/Scope**: 3 node files deleted, 4 node files modified, 1 streaming filter added, 1 config section added, ~5 new golden tests, downstream repos untouched

## Constitution Check

No project constitution has been ratified. Proceeding under the existing engineering conventions documented in `CLAUDE.md`, `docs/LANGGRAPH_BEST_PRACTICES.md`, and prior spec patterns.

## Project Structure

### Documentation (this feature)

```text
specs/017-lean-agent-architecture/
├── plan.md                      # This file
├── spec.md                      # Feature specification
├── research.md                  # R1-R8 decisions with rationale
├── brainstorming.md             # v1→v4 evolution, first-principles, inversion, rejected alternatives
├── data-model.md                # Graph entities, state deltas, prompt block schemas, metadata tag
├── quickstart.md                # Feature-flag workflow, per-phase validation, rollback
├── tasks.md                     # Phased task breakdown
├── contracts/
│   ├── prompt-blocks.md         # Exact text of new prompt blocks
│   ├── metadata-tag.md          # Agent metadata XML schema + parsing contract
│   └── graph-topology.md        # Node registration + edge contract
└── checklists/
    └── requirements.md          # Spec quality checklist
```

### Source Code (repository root — this repo)

```text
src/retrieval_agent/
├── graph/
│   ├── retrieval_graph.py                      # MODIFIED: remove gate/planner/verify edges; keep direct_response
│   ├── state.py                                # MODIFIED: remove gate_classification, verify_retry_count, verify_passed_clean, needs_revision, skip_grounding_check
│   └── nodes/
│       ├── __init__.py                         # MODIFIED: remove exports for deleted nodes
│       ├── conversational_gate.py              # DELETE
│       ├── planner.py                          # DELETE (logic absorbed into agent)
│       ├── verify.py                           # DELETE
│       ├── agent.py                            # MODIFIED: consolidated prompt, <conversational_grounding>, <final_answer_review>, <final_answer_format>; drop _build_model_driven_plan_guidance
│       ├── direct_response.py                  # UNCHANGED (used only for tools=[] path)
│       ├── tools.py                            # UNCHANGED
│       ├── reflect.py                          # UNCHANGED
│       └── finalize.py                         # MODIFIED: remove _compute_llm_confidence; add _parse_agent_metadata
├── api/routes/
│   └── copilot.py                              # MODIFIED: add _AGENT_METADATA_PATTERN + stream filter
└── observability/
    └── metadata.py                             # MODIFIED: add agent-metadata-emission counter

configs/
├── generation.yaml                             # MODIFIED: remove planner/verify/gate/finalize LLM config blocks
└── infra.yaml                                  # MODIFIED: add feature flags (planner_enabled, verify_node_enabled, gate_node_enabled, finalize_llm_confidence)

tests/
├── unit/graph/
│   ├── test_agent_prompt_blocks.py             # NEW: <conversational_grounding>, <final_answer_review>, <final_answer_format> rendering
│   ├── test_finalize_deterministic.py          # NEW: metadata parsing, fallback on missing tag
│   └── test_streaming_filter.py                # NEW: <agent_metadata> stripping, partial-tag buffering
├── golden/datasets/
│   ├── agent_golden.yaml                       # NEW: agent-level goldens absorbing planner cases
│   ├── conversational_grounding.yaml           # NEW: 4 rows (continuation, tell-me-more, polite ack, pure greeting)
│   └── diverse_query_coverage.yaml             # NEW: creative, no-data, summarize-prior goldens
└── integration/
    └── test_end_to_end_phases.py               # NEW: feature-flag matrix — each phase on/off

docs/
├── ARCHITECTURE.md                             # MODIFIED: update graph diagram + node list
└── LATENCY_ANALYSIS_20260416.md                # MODIFIED: add post-refactor measurements section
```

### Downstream Repos (zero code changes required)

```text
glass-box-be/                                   # UNCHANGED — no hardcoded node names
glass-box-fe/                                   # UNCHANGED — event contract unchanged
retrieval-agent-ui/                             # UNCHANGED — SSE events unchanged
thinky-proxy/                                   # UNCHANGED — header pass-through unaffected
```

**Structure Decision**: Refactor is confined to `src/retrieval_agent/graph/` + prompt text + streaming filter + config. Downstream repos require zero code changes because the SSE event contract and AG-UI protocol are preserved. Downstream client regeneration is optional, not mandatory.

## Implementation Phases

### Phase 0: Baseline Capture (Required Before Any Removal)

**Purpose**: Establish measurable baseline so regressions can be detected.

- Run golden suite on current `main`, capture pass rate + latency percentiles.
- Run Phoenix batch evaluation on last 24h of traces, capture `hallucination`, `qa`, `relevance`, `faithfulness`.
- Capture average LLM call count per query (expected: 4-5 for tool queries).
- Measure average `conversational_gate` classification accuracy vs the agent's own determination (bound the risk of removing it).

### Phase 1: Remove Planner Node (lowest risk, biggest win)

**Goal**: Eliminate the 1.5-3s planner LLM call per tool query. Sonnet 4.6's native extended thinking absorbs the planning step.

**Changes**:

1. Add feature flag `graph.planner_enabled` (default `false`; `true` preserves old behavior).
2. Delete `_build_model_driven_plan_guidance()` and related planner helpers in `agent.py`.
3. Remove `planner` edges in `retrieval_graph.py`.
4. Remove `planner_model` / `planner_reasoning_effort` from `configs/generation.yaml`.
5. Remove `planner_default_max_parallel_calls` / `subagent_mode_enabled` / `subagent_min_subquestions` from `configs/infra.yaml`.
6. Enhance `<tool_policy>` prompt block with inline planning guidance (parallel-fanout principles preserved verbatim from PR #21794).
7. Rewrite `tests/golden/datasets/planner_golden.yaml` as `agent_golden.yaml` — validates agent selects correct tools.

**Validation**:

- Golden suite pass rate ≥ baseline.
- Tool selection accuracy ≥ baseline.
- LLM-call-per-query drops from 4-5 to 3-4.
- Rollback test: flip flag to `true` — old behavior returns.

**Rollback**: Flip `graph.planner_enabled=true`; planner node and edges re-activate.

### Phase 2: Remove Verify Node (medium risk, big quality/latency win)

**Goal**: Replace the 1-2s verify LLM call with in-loop iterative refinement and pre-response review prompt guidance. This is a quality-neutral change backed by research on iterative refinement vs single-shot self-critique.

**Changes**:

1. Add feature flag `graph.verify_node_enabled` (default `false`).
2. Delete `src/retrieval_agent/graph/nodes/verify.py`.
3. Remove `verify` edges in `retrieval_graph.py`.
4. Remove `verify_model` / `verify_reasoning_effort` from `configs/generation.yaml`.
5. Remove `grounding_verifier_enabled` / `grounding_verifier_max_retries` / `finalize_skip_on_clean_verify` from `configs/infra.yaml`.
6. Remove `verify_retry_count`, `verify_passed_clean`, `needs_revision`, `skip_grounding_check` from `RetrievalState`.
7. Add `<final_answer_review>` prompt block to `AGENT_SYSTEM_PROMPT` (see `contracts/prompt-blocks.md`).
8. Add `<final_answer_format>` prompt block instructing the agent to append `<agent_metadata>` tag.
9. Add iterative-refinement guidance inside `<tool_policy>` — agent sees new tool results before revising its plan.

**Validation**:

- Phoenix `hallucination` rate ≤ baseline.
- Phoenix `qa` score ≥ baseline.
- Agent-metadata emission rate ≥ 95% on smoke tests.
- Hand-review of 20 golden traces confirms agent self-reviews claims before final answer.

**Rollback**: Flip `graph.verify_node_enabled=true`; verify node and edges re-activate.

### Phase 3: Remove Conversational Gate (small latency win, high-touch prompt work)

**Goal**: Eliminate the 0.5-1s gate LLM call. Absorb intent classification into `<tool_policy>` and `<conversational_grounding>` prompt blocks.

**Changes**:

1. Add feature flag `graph.gate_node_enabled` (default `false`).
2. Delete `src/retrieval_agent/graph/nodes/conversational_gate.py`.
3. Remove `conversational_gate` edges in `retrieval_graph.py`; entry point becomes `route_entry` conditional.
4. Remove `gate_model` / `gate_reasoning_effort` from `configs/generation.yaml`.
5. Remove `gate_classification`, `orchestrator_action`, `orchestrator_response`, `orchestrator_skipped_retrieval` from `RetrievalState`.
6. Add `<conversational_grounding>` prompt block to `AGENT_SYSTEM_PROMPT` (see `contracts/prompt-blocks.md`).
7. Enhance `<tool_policy>` with explicit greeting + creative-task handling.
8. Keep `direct_response` node but route to it ONLY when `tools == []` (user-driven tools-disabled mode).
9. Add golden tests: `conversational_grounding.yaml` (continuation, tell-me-more, polite ack, pure greeting).

**Validation**:

- Greeting-path latency: P95 ≤ +2s regression (accepted per SC-005).
- Creative-task path: no unnecessary tool calls (addresses Christian's original feedback).
- Context-dependent short-message goldens: 100% pass.
- Rollback test: flip flag to `true` — gate returns, behavior matches baseline.

**Rollback**: Flip `graph.gate_node_enabled=true`; gate node and edges re-activate.

### Phase 4: Make Finalize Deterministic (polish)

**Goal**: Remove the final LLM call in `finalize`. Parse agent self-declared metadata tag instead.

**Changes**:

1. Add feature flag `graph.finalize_llm_confidence` (default `false`).
2. Delete `_compute_llm_confidence()` and related code in `finalize.py`.
3. Add `_parse_agent_metadata()` using `_AGENT_METADATA_PATTERN` regex.
4. Add fallback: if tag missing, set `confidence="unknown"` and `grounding="not_applicable"`; increment observability counter `agent_metadata_missing_total`.
5. Remove `ConfidenceAssessment` Pydantic model (if no other callers remain).
6. Remove `finalize_model` / `finalize_reasoning_effort` from `configs/generation.yaml`.
7. Add `_AGENT_METADATA_PATTERN` regex to `src/retrieval_agent/api/routes/copilot.py` with `_strip_agent_metadata()` function.
8. Hook `_strip_agent_metadata()` into SSE `TEXT_MESSAGE_CONTENT` and `StateSnapshotEvent` emission.
9. Add partial-tag buffering (~500 char lookahead) for in-progress stream tails.

**Validation**:

- Finalize latency: P95 drops from ~0.8s to <50ms.
- Agent-metadata emission rate ≥ 95% on production smoke.
- No raw `<agent_metadata>` visible in frontend traces.
- Fallback path logs tagged `confidence=unknown` with monitoring counter.

**Rollback**: Flip `graph.finalize_llm_confidence=true`; LLM call returns.

### Phase 5: Cleanup & Observability

**Purpose**: Remove dead code once all four flags have been stable in production for 2 weeks.

**Changes**:

1. Delete feature flag plumbing (the flags themselves can remain in config for emergency rollback).
2. Delete `direct_response.py` hand-off code related to gate path (direct_response stays for tools=[] only).
3. Update `docs/architecture/overview.md` graph diagram.
4. Run `make per-surface-eval-matrix` to capture post-refactor latency under `tests/golden/results/<timestamp>/latency_analysis.md`.
5. Update `CLAUDE.md` file map (remove deleted node references).
6. Run full Phoenix batch evaluation against last 7 days; capture post-refactor baseline.
7. Create Jira ticket for Phase 5 retrospective.

## Files Changed Summary

### Deleted (3 files)

| File | Reason |
|------|--------|
| `src/retrieval_agent/graph/nodes/conversational_gate.py` | Absorbed into `<conversational_grounding>` and `<tool_policy>` |
| `src/retrieval_agent/graph/nodes/planner.py` (if exists as separate file; or just the planner code inside agent.py) | Absorbed into Sonnet 4.6 extended thinking + `<tool_policy>` |
| `src/retrieval_agent/graph/nodes/verify.py` | Absorbed into `<final_answer_review>` + iterative refinement |

### Modified (~10 files)

| File | Change | ~Lines |
|------|--------|--------|
| `src/retrieval_agent/graph/retrieval_graph.py` | Remove node registrations + edges | ~40 |
| `src/retrieval_agent/graph/state.py` | Remove 5 state fields | ~15 |
| `src/retrieval_agent/graph/nodes/__init__.py` | Remove 3 exports | ~5 |
| `src/retrieval_agent/graph/nodes/agent.py` | Add 3 prompt blocks; drop planner helpers | ~200 |
| `src/retrieval_agent/graph/nodes/finalize.py` | Deterministic parse; add fallback | ~60 |
| `src/retrieval_agent/api/routes/copilot.py` | Add metadata stripper; buffer partial tags | ~80 |
| `src/retrieval_agent/observability/metadata.py` | Add emission counter | ~15 |
| `configs/generation.yaml` | Remove 4 LLM config blocks | ~40 |
| `configs/infra.yaml` | Add feature flags; remove dead flags | ~30 |
| `docs/architecture/overview.md` | Update graph diagram | ~50 |

### New (test files and contracts)

| File | Purpose | ~Lines |
|------|---------|--------|
| `tests/unit/graph/test_agent_prompt_blocks.py` | Prompt-block rendering | ~80 |
| `tests/unit/graph/test_finalize_deterministic.py` | Metadata parse + fallback | ~100 |
| `tests/unit/graph/test_streaming_filter.py` | Tag stripping, buffering | ~120 |
| `tests/golden/datasets/agent_golden.yaml` | Agent-level goldens (replaces planner_golden.yaml) | ~100 |
| `tests/golden/datasets/conversational_grounding.yaml` | 4 continuation-handling goldens | ~60 |
| `tests/golden/datasets/diverse_query_coverage.yaml` | Creative, no-data, summarize-prior | ~80 |
| `tests/integration/test_end_to_end_phases.py` | Feature-flag matrix | ~200 |

## Cross-Repo Impact

| Repo | Impact | Action Required |
|------|--------|-----------------|
| `glass-box-be` | None | None — SSE event contract unchanged; no hardcoded node names |
| `glass-box-fe` | None | None — AG-UI event types preserved |
| `retrieval-agent-ui` | None | None — SSE contract preserved |
| `thinky-proxy` | None | None — proxy is header pass-through, unaffected by node changes |
| `personal-mini-rag` | None | None — separate system, not an LRA consumer |
| `agentic-knowledge-base` | None | None — LRA is its consumer, not the other way around |
| `document-extractor` | None | None — orthogonal service |
| `inference-service` | None | None — orthogonal service |

## Risks and Mitigations

| Risk | Impact | Likelihood | Mitigation |
|------|--------|------------|------------|
| Agent fails to emit `<agent_metadata>` tag consistently | Finalize loses confidence/grounding | Medium | Observability counter `agent_metadata_missing_total`; fallback to `confidence="unknown"`; prompt-level assertion in `<final_answer_format>`; golden test covers missing tag |
| Removing gate regresses "yes" / "tell me more" disambiguation | User-visible conversation breakage | Medium | `<conversational_grounding>` prompt block with explicit rules; 4 dedicated golden tests; ablation test against gate baseline on 50 real short-message traces |
| Sonnet extended thinking is less deterministic than explicit planner | Tool-selection variance | Low-Medium | Keep planner feature flag for first month; compare golden suite tool-selection accuracy; tune `<tool_policy>` wording based on observed failures |
| Iterative refinement in ReAct loop doesn't catch hallucinations verify used to catch | Quality regression | Low | Phoenix `hallucination` evaluator gates rollout; `<final_answer_review>` block explicitly instructs claim-by-claim check; rollback flag |
| `<agent_metadata>` tag leaks to frontend mid-stream | Raw XML visible to users | Low | Partial-tag buffering in SSE filter; unit test for mid-stream tag arrival; fail-open policy (emit literal content, log metric) |
| Greeting-path latency regression exceeds +2s budget | User-visible slow greetings | Low | Measured during Phase 3 rollout; if exceeded, re-enable gate flag |
| Consolidated system prompt exceeds context window | Agent calls fail | Very Low | Prompt caching (Spec 013) keeps cost low; total prompt size measured in Phase 3 validation; state distillation (Spec 015) active |
| Phase rollout reveals regression not caught by golden suite | Production quality regression | Medium | Progressive rollout (5% → 25% → 50% → 100%); auto-rollback via flag on `hallucination` or latency alert |

## Migration Strategy

### Sequence

1. **Phase 0** (Day 1): Baseline capture. No code changes.
2. **Phase 1** (Days 2-3): Planner removal. Ship behind flag; canary 5% for 24h; ramp if green.
3. **Phase 2** (Days 4-6): Verify removal. Ship behind flag; canary 5% → 25% over 48h; ramp if `hallucination` and `qa` are green.
4. **Phase 3** (Days 7-9): Gate removal. Ship behind flag; canary 5% for 24h focused on short-message traffic; ramp.
5. **Phase 4** (Days 10-11): Deterministic finalize. Ship behind flag; validate emission rate for 24h; ramp.
6. **Phase 5** (Days 12-21): Monitor. No changes. Capture post-refactor baseline.
7. **Phase 5 cleanup** (Day 22+): Remove feature flag branches once production has been stable for 2 weeks.

### Progressive Rollout

Each phase:
- Day 0: Merge to main behind flag (flag OFF).
- Day 0 afternoon: Enable flag in dev environment.
- Day 1 morning: Enable flag for 5% of traffic in production.
- Day 1 evening: If Phoenix metrics + user feedback green, ramp to 25%.
- Day 2: Ramp to 100% if all signals green.
- Day 2-7: Monitor; rollback by flipping flag if any regression.

### Rollback Plan

- Each phase has an independent config flag; flipping restores prior behavior without redeployment.
- Emergency rollback procedure documented in `quickstart.md`.
- No data migrations involved — rollback is purely behavioral.

## Complexity Tracking

No constitution violations. All changes remove complexity (3 nodes deleted, 4 LLM calls eliminated, 1 SSE filter added). Net delta: significantly simpler graph, significantly more detailed prompt.

## Observability & Metrics

New metrics added in Phase 4:

| Metric | Type | Alert Threshold |
|--------|------|-----------------|
| `agent_metadata_emitted_total` | Counter | — |
| `agent_metadata_missing_total` | Counter | >5% of final turns over 1h |
| `agent_metadata_partial_stream_buffered_total` | Counter | — |
| `finalize_llm_confidence_fallback_total` (Phase 2-4 transition) | Counter | — |

Existing Phoenix metrics gated on each phase:

- `hallucination` rate on evaluation suite — must be ≤ baseline per phase.
- `qa` score on evaluation suite — must be ≥ baseline per phase.
- `e2e_latency_ms` p50/p95 on production — must move per SC-001/SC-002.

## Testing Strategy

### Unit

- `test_agent_prompt_blocks.py` — verify `<conversational_grounding>`, `<final_answer_review>`, `<final_answer_format>` appear in rendered prompt in correct order.
- `test_finalize_deterministic.py` — metadata parsing (happy path, malformed tag, missing tag); fallback behavior; `ExecutionMeta` field population.
- `test_streaming_filter.py` — full tag present; tag split across chunks; tag missing; tag appears early in stream; tag at very end; buffering limits honored.

### Integration

- `test_end_to_end_phases.py` — feature-flag matrix. Each of the 16 combinations (4 flags × on/off) either matches baseline (all OFF) or produces the target leaner path. Assert latency, call count, and metadata presence.

### Golden

- Rewrite `planner_golden.yaml` → `agent_golden.yaml` (agent-level tool selection).
- Add `conversational_grounding.yaml` with 4 rows: continuation-after-question, tell-me-more, polite-ack, pure-greeting.
- Add `diverse_query_coverage.yaml`: creative (persona draft), no-data (honest unknown), summarize-prior (no-retrieval).

### Acceptance

- Phoenix batch evaluation on 24h traces after each phase — compare against Phase 0 baseline.
- Hand-review of 20 random production traces after Phase 2 and Phase 3 — verify agent self-reviews before final answer; verify no "yes to what?" failures.

## Open Questions

None — all clarifications resolved in Session 2026-03-18 (see `spec.md`).
