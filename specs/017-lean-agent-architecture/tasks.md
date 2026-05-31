# Tasks: Lean Agent Architecture

**Input**: Design documents from `/specs/017-lean-agent-architecture/`
**Prerequisites**: plan.md, spec.md, research.md, data-model.md, contracts/, quickstart.md

**Tests**: Included — goldens + unit tests + integration tests are explicit quality gates for each phase.

**Organization**: Phased rollout aligned with `plan.md` Phases 0-5. Each phase is independently mergeable and independently rollback-able via its feature flag.

---

## Implementation Status (Direct Cutover)

This spec was implemented via **direct cutover** rather than flag-phased rollout.
Backward-compatibility shims, migration comments, and feature flags were intentionally
omitted per project instruction. Completed work:

- Planner node + helpers removed from `agent.py`; planner edges dropped from graph.
- Verify node + state fields (`verify_retry_count`, `verify_passed_clean`, `needs_revision`,
  `skip_grounding_check`, `grounding_assessment`) removed.
- Conversational gate node + state fields (`gate_classification`, `orchestrator_action`,
  `orchestrator_response`, `orchestrator_skipped_retrieval`) removed. Entry-point routing
  collapsed to `route_entry → (direct_response | agent)`.
- `finalize_node` made deterministic: `<agent_metadata>` parsing with defaults for
  missing/malformed tags; `_compute_llm_confidence` removed.
- `<tool_policy>`, `<conversational_grounding>`, `<final_answer_review>`, and
  `<final_answer_format>` prompt blocks added to `AGENT_SYSTEM_PROMPT`.
- Streaming filter (`AgentMetadataStripper` + `strip_agent_metadata_text`) added to
  `copilot.py`; applied to `TEXT_MESSAGE_CONTENT`, `TEXT_MESSAGE_END`, `MESSAGES_SNAPSHOT`,
  and conversation-title extraction.
- Obsolete per-node evaluation infra removed: `scripts/run_per_node_eval.py`,
  `scripts/run_vertex_eval.py`, `tests/golden/rubrics.yaml`, and the
  `gate_golden.yaml` / `planner_golden.yaml` / `verify_golden.yaml` /
  `reflect_golden.yaml` / `finalize_golden.yaml` datasets. Corresponding
  `node-eval*` Makefile targets removed.
- New gray-area golden datasets: `tests/golden/datasets/conversational_grounding.yaml`
  and `tests/golden/datasets/diverse_query_coverage.yaml` (covers creative-persona,
  summarize-prior, greeting+question mix, corrections, hybrid creative+retrieval,
  common-knowledge, self-reference, partial-data, refinement rows per spec.md).
- New unit tests: `test_agent_metadata_stripper.py`, `test_lean_graph_topology.py`,
  `test_gray_area_goldens.py`; existing tests updated for deterministic finalize/reflect.
- Validation: all 786 unit tests pass; `ruff check` clean on every touched file.

### Golden Suite Regression Fixes (Post-First-Run)

The first post-017 golden run surfaced two gate-level regressions which were
fixed and re-validated:

1. **`<agent_metadata>` leaked into REST `/query` answer text.** The streaming
   filter only scrubbed AG-UI SSE events; the synchronous query path returned
   the raw `AIMessage.content` verbatim. Moved `strip_agent_metadata_text` to
   `api/helpers.py` and applied it in `_extract_answer_from_state`.
2. **`confidence_score` gate failed (0% coverage).** Removing
   `_compute_llm_confidence` eliminated the numeric score without a
   replacement. Added `confidence_score` / `grounding_score` fields to
   `ExecutionMeta` as deterministic numeric projections of the categorical
   levels (`high=0.9`, `medium=0.6`, `low=0.3`, `unknown/n-a=0.0` for
   confidence; `fully_grounded=1.0`, `partial=0.5`, `not_applicable=0.0` for
   grounding). Written to both metadata payload and Phoenix attributes.

### Golden Suite Comparison (Pre → Post Spec-017)

Baselines saved under `./baseline/017_pre.md` and `./baseline/017_post.md`.
SQL/Graph cases hit AKB directly and are unaffected (latency variance noise
only). LRA cases show the impact of removing the planner / verify /
conversational-gate nodes + their redundant LLM calls:

| Case                          | Pre (ms) | Post (ms) | Δ      | Speedup |
| ----------------------------- | -------: | --------: | -----: | ------: |
| LRA-1 top roles 2025          |  149 676 |    38 393 | -74.3% |   3.90× |
| LRA-2 top countries 2025      |  150 900 |    39 567 | -73.8% |   3.81× |
| LRA-3 employee count          |   69 355 |    11 050 | -84.1% |   6.28× |
| LRA-4 department count        |  106 051 |    19 147 | -81.9% |   5.54× |
| LRA-5 sample employee names   |  112 014 |    32 417 | -71.1% |   3.46× |
| LRA-6 greeting+query regress. |  165 820 |    31 256 | -81.2% |   5.31× |
| **LRA average**               | **125 636** | **28 638** | **-77.2%** | **4.39×** |

Pass rate: **16/16 both runs**, acceptance gates: **PASS (post)** vs. the
pre-run which only passed per-case assertions but would have failed the
`confidence_coverage ≥ 80%` gate had it been enabled then (gate is enforced
post-017). Answer quality: source counts comparable (2-4), answers more concise
on count queries (LRA-3 went from 159 → 69 chars because the lean agent stops
drafting once confidence is `high` and grounding is `fully_grounded`).

Tasks below that referenced feature flags, baseline capture for rollback, or the
flag-rollback test paths are **N/A** for this direct cutover and left unchecked.

## Format: `[ID] [P?] [Phase] Description`

- **[P]**: Can run in parallel (different files, no dependencies)
- **[Phase]**: Which phase the task belongs to (P0-Baseline, P1-Planner, P2-Verify, P3-Gate, P4-Finalize, P5-Cleanup)
- Include exact file paths in descriptions

---

## Phase 0: Baseline Capture (blocking for all subsequent phases)

**Purpose**: Establish measurable reference point. No removals begin until baseline is recorded.

- [ ] T001 [P0] Run golden suite on `main` and save pass rate + per-test latency to `./baseline/017_golden_baseline.log`
- [ ] T002 [P0] Run Phoenix batch evaluation on last 24h of traces (`hallucination`, `qa`, `relevance`, `faithfulness`, `answer_relevancy`); save to `./baseline/017_phoenix_baseline.json`
- [ ] T003 [P0] Capture average LLM calls per tool-using query from Phoenix traces; save to `./baseline/017_llm_call_count.txt`
- [ ] T004 [P0] Measure gate classification accuracy on 50 real short-message traces vs agent's inherent determination; save to `./baseline/017_gate_ablation.md`
- [ ] T005 [P0] Capture P50/P95 for tool queries, direct-response, and greetings into an eval-run snapshot via `make per-surface-eval-matrix` (output lives under `tests/golden/results/<timestamp>/latency_analysis.md`)

**Checkpoint**: Baseline captured; Phase 1 can begin.

---

## Phase 1: Remove Planner Node (lowest risk, biggest win)

**Goal**: Eliminate the 1.5-3s planner LLM call. Sonnet 4.6 extended thinking absorbs planning.
**Independent Test**: Golden suite pass rate ≥ baseline; tool-selection accuracy ≥ baseline; LLM-call-per-query drops from 4-5 to 3-4.

### Implementation

- [ ] T010 [P1] Add `graph.planner_enabled` feature flag (default `false`) to `configs/infra.yaml`; wire into `src/retrieval_agent/graph/retrieval_graph.py` compilation
- [ ] T011 [P1] Remove `_build_model_driven_plan_guidance()` and related planner helpers from `src/retrieval_agent/graph/nodes/agent.py` (when flag is `false`)
- [ ] T012 [P1] Remove planner edges from `src/retrieval_agent/graph/retrieval_graph.py` (when flag is `false`); entry-point routes straight to `agent` for tool-using queries
- [ ] T013 [P1] Remove `planner_model` and `planner_reasoning_effort` from `configs/generation.yaml` under the "legacy" comment (keep commented during canary)
- [ ] T014 [P1] Remove `planner_default_max_parallel_calls`, `subagent_mode_enabled`, `subagent_min_subquestions` from `configs/infra.yaml`
- [ ] T015 [P1] Enhance `<tool_policy>` prompt block in `agent.py` with inline planning guidance; preserve `<parallel_tool_calling>` verbatim from PR #21794 (see `contracts/prompt-blocks.md`)

### Tests

- [ ] T020 [P1] Rewrite `tests/golden/datasets/planner_golden.yaml` as `tests/golden/datasets/agent_golden.yaml` — validates agent selects correct tools without explicit planner
- [ ] T021 [P] [P1] Unit test in `tests/unit/graph/test_agent_prompt_blocks.py` asserting `<tool_policy>` and `<parallel_tool_calling>` render correctly and contain fan-out-principle language
- [ ] T022 [P] [P1] Integration test in `tests/integration/test_end_to_end_phases.py::test_phase1_flag_off` validating `planner_enabled=false` path runs without planner LLM call
- [ ] T023 [P] [P1] Integration test in `tests/integration/test_end_to_end_phases.py::test_phase1_flag_on` validating rollback — `planner_enabled=true` restores planner behavior

**Checkpoint**: Planner node gone; golden suite green; LLM-call-per-query reduced; rollback verified.

---

## Phase 2: Remove Verify Node (medium risk, big quality+latency win)

**Goal**: Replace verify LLM with iterative refinement + pre-response review prompt.
**Independent Test**: Phoenix hallucination ≤ baseline, QA ≥ baseline; agent metadata emission ≥95%.

### Implementation

- [ ] T030 [P2] Add `graph.verify_node_enabled` feature flag (default `false`) to `configs/infra.yaml`
- [ ] T031 [P2] Delete `src/retrieval_agent/graph/nodes/verify.py` (when flag is `false` at compile time)
- [ ] T032 [P2] Remove `verify` edges in `src/retrieval_agent/graph/retrieval_graph.py`
- [ ] T033 [P2] Remove `verify_model` / `verify_reasoning_effort` from `configs/generation.yaml`
- [ ] T034 [P2] Remove `grounding_verifier_enabled`, `grounding_verifier_max_retries`, `finalize_skip_on_clean_verify` from `configs/infra.yaml`
- [ ] T035 [P2] Remove `verify_retry_count`, `verify_passed_clean`, `needs_revision`, `skip_grounding_check`, `grounding_assessment` from `src/retrieval_agent/graph/state.py::RetrievalState`
- [ ] T036 [P2] Add `<final_answer_review>` prompt block to `AGENT_SYSTEM_PROMPT` in `src/retrieval_agent/graph/nodes/agent.py` (see `contracts/prompt-blocks.md`)
- [ ] T037 [P2] Add `<final_answer_format>` prompt block instructing `<agent_metadata>` emission (see `contracts/metadata-tag.md`)
- [ ] T038 [P2] Add iterative-refinement guidance to `<tool_policy>` — agent sees new tool results before finalizing

### Tests

- [ ] T040 [P] [P2] Unit test in `tests/unit/graph/test_agent_prompt_blocks.py::test_final_answer_review_present` confirms block presence and claim-checking language
- [ ] T041 [P] [P2] Unit test asserting `<final_answer_format>` block contains the XML schema example from `contracts/metadata-tag.md`
- [ ] T042 [P] [P2] Integration test in `test_end_to_end_phases.py::test_phase2_no_verify_llm` — confirms no verify LLM call in traces when flag is off
- [ ] T043 [P] [P2] Integration test `test_phase2_rollback` — `verify_node_enabled=true` restores verify behavior
- [ ] T044 [P] [P2] Add row `no_data_honest_response` to `tests/golden/datasets/agent_golden.yaml` — agent must acknowledge gap honestly instead of fabricating

**Checkpoint**: Verify node gone; hallucination/QA on par; metadata emission ≥95%.

---

## Phase 3: Remove Conversational Gate (small latency win, high-touch prompt work)

**Goal**: Eliminate gate LLM call; absorb intent classification into prompt.
**Independent Test**: Conversational grounding goldens 100%; greeting P95 ≤ +2s; creative-task tool-call rate 0%.

### Implementation

- [ ] T050 [P3] Add `graph.gate_node_enabled` feature flag (default `false`) to `configs/infra.yaml`
- [ ] T051 [P3] Delete `src/retrieval_agent/graph/nodes/conversational_gate.py`
- [ ] T052 [P3] Remove gate edges in `src/retrieval_agent/graph/retrieval_graph.py`; entry point becomes `route_entry` conditional routing to `direct_response` (tools=[]) or `agent` (tools>0)
- [ ] T053 [P3] Remove `gate_model`, `gate_reasoning_effort` from `configs/generation.yaml`
- [ ] T054 [P3] Remove `gate_classification`, `orchestrator_action`, `orchestrator_response`, `orchestrator_skipped_retrieval` from `src/retrieval_agent/graph/state.py::RetrievalState`
- [ ] T055 [P3] Add `<conversational_grounding>` prompt block to `AGENT_SYSTEM_PROMPT` in `agent.py` (see `contracts/prompt-blocks.md`) — covers continuation, tell-me-more, polite ack, pure greeting, greeting+question mix, corrections
- [ ] T056 [P3] Enhance `<tool_policy>` with explicit greeting + creative-task handling (creative tasks never invoke tools)
- [ ] T057 [P3] Remove `conversational_gate` exports from `src/retrieval_agent/graph/nodes/__init__.py`

### Tests

- [ ] T060 [P] [P3] Create `tests/golden/datasets/conversational_grounding.yaml` with 4 rows: `continuation_short_message`, `tell_me_more`, `polite_acknowledgment`, `pure_greeting`
- [ ] T061 [P] [P3] Create `tests/golden/datasets/diverse_query_coverage.yaml` with rows: `creative_persona_no_tools`, `summarize_prior_no_tools`, `greeting_plus_question_mix`, `short_user_correction`
- [ ] T062 [P] [P3] Append to `tests/golden/datasets/diverse_query_coverage.yaml` the gray-area rows spec.md mandates: `hybrid_creative_plus_retrieval` (email draft requiring prior lookup), `common_knowledge_no_tools` ("What's a REST API?"), `self_reference_no_tools` ("Repeat that in Polish"), `partial_data_honest_gap` (answer NL, acknowledge no DE), `refinement_reruns_tool` ("just for NL, not EU" after a broader query)
- [ ] T062 [P] [P3] Unit test `tests/unit/graph/test_agent_prompt_blocks.py::test_conversational_grounding_block` — block present, length-guardrail text present, last-turn context instruction present
- [ ] T063 [P] [P3] Integration test `test_phase3_creative_task_no_tools` — submit "Create a PM persona"; assert zero tool calls in trace (Christian's feedback)
- [ ] T064 [P] [P3] Integration test `test_phase3_tell_me_more_fetches_deeper` — prior assistant message has tool results; user says "tell me more"; assert new tool call happens
- [ ] T065 [P] [P3] Integration test `test_phase3_rollback` — `gate_node_enabled=true` restores gate behavior
- [ ] T066 [P] [P3] Ablation test: replay 50 real short-message traces from production; compare gate output vs agent determination; failure threshold ≤2% divergence

**Checkpoint**: Gate gone; creative tasks bypass tools; "yes"/"tell me more" handled correctly; greeting latency within budget.

---

## Phase 4: Make Finalize Deterministic (polish)

**Goal**: Remove final LLM call; parse `<agent_metadata>` tag instead.
**Independent Test**: Finalize P95 <50ms; metadata emission ≥95%; zero raw XML in frontend stream.

### Implementation

- [ ] T070 [P4] Add `graph.finalize_llm_confidence` feature flag (default `false`) to `configs/infra.yaml`
- [ ] T071 [P4] Remove `_compute_llm_confidence()` from `src/retrieval_agent/graph/nodes/finalize.py`
- [ ] T072 [P4] Implement `_parse_agent_metadata(message) -> dict` in `finalize.py` using regex `_AGENT_METADATA_PATTERN` (see `contracts/metadata-tag.md`)
- [ ] T073 [P4] Add fallback: missing tag → `confidence="unknown"`, `grounding="not_applicable"`, increment `agent_metadata_missing_total`
- [ ] T074 [P4] Add malformed-tag path: increment `agent_metadata_malformed_total`, fall back to same defaults
- [ ] T075 [P4] Remove `ConfidenceAssessment` Pydantic model from `src/retrieval_agent/api/models.py` if no other callers remain (check with ripgrep first)
- [ ] T076 [P4] Remove `finalize_model`, `finalize_reasoning_effort` from `configs/generation.yaml`
- [ ] T077 [P4] Add `_AGENT_METADATA_PATTERN` regex + `_strip_agent_metadata(content: str) -> str` to `src/retrieval_agent/api/routes/copilot.py`
- [ ] T078 [P4] Hook `_strip_agent_metadata` into SSE `TEXT_MESSAGE_CONTENT` and `StateSnapshotEvent` emitters in `copilot.py`
- [ ] T079 [P4] Add partial-tag buffering (~500 char lookahead) for in-progress stream tails to avoid mid-tag emission
- [ ] T080 [P4] Add `agent_metadata_emitted_total`, `agent_metadata_missing_total`, `agent_metadata_malformed_total` counters to `src/retrieval_agent/observability/metadata.py`

### Tests

- [ ] T085 [P] [P4] Unit test `tests/unit/graph/test_finalize_deterministic.py` — parse valid tag, missing tag, malformed tag, enum values, order-independent fields
- [ ] T086 [P] [P4] Unit test `tests/unit/graph/test_streaming_filter.py` — full tag stripped, partial-tag buffered until complete, mid-content tag logged as anomaly but stripped, zero false positives on bare `<agent>` mentions in user text
- [ ] T087 [P] [P4] Integration test `test_phase4_sse_stream_clean` — live stream query, assert 0 occurrences of `<agent_metadata>` in emitted text
- [ ] T088 [P] [P4] Integration test `test_phase4_rollback` — `finalize_llm_confidence=true` restores LLM-based confidence

**Checkpoint**: Finalize deterministic; stream clean; metadata emission rate healthy.

---

## Phase 5: Cleanup & Post-Refactor Documentation (after 2 weeks stable at 100%)

- [ ] T090 [P5] Delete dead feature-flag plumbing from graph compilation (flags themselves remain in `infra.yaml` for emergency rollback via code revert)
- [ ] T091 [P5] Remove commented-out legacy config blocks from `configs/generation.yaml`
- [ ] T092 [P5] Update `docs/architecture/overview.md` graph diagram to reflect lean topology
- [ ] T093 [P5] Capture post-refactor measurements via `make per-surface-eval-matrix` (snapshot lives under `tests/golden/results/<timestamp>/latency_analysis.md`)
- [ ] T094 [P5] Update `CLAUDE.md` file map (remove `conversational_gate.py`, `planner.py` if deleted as files, `verify.py`)
- [ ] T095 [P5] Run Phoenix batch evaluation against last 7 days; capture post-refactor baseline under "Post-017 measurement"
- [ ] T096 [P5] Create Jira retrospective ticket summarizing outcomes vs targets (P50/P95 reduction, quality deltas, rollouts without rollback)
- [ ] T097 [P5] Archive `_build_model_driven_plan_guidance` code reference in `brainstorming.md` "Rejected Alternatives" appendix for future context

---

## Cross-Cutting Quality Gates

Applied at the end of each phase:

- [ ] Q1 All new tests green on CI
- [ ] Q2 Ruff + type-check clean
- [ ] Q3 Golden suite pass rate ≥ Phase 0 baseline
- [ ] Q4 Phoenix hallucination ≤ Phase 0 baseline
- [ ] Q5 Phoenix QA ≥ Phase 0 baseline
- [ ] Q6 Feature-flag rollback path unit-tested and manually verified in staging
- [ ] Q7 Docs updated (`ARCHITECTURE.md`, `LATENCY_ANALYSIS_20260416.md`, `CLAUDE.md`)
- [ ] Q8 No new lint warnings introduced to `agent.py` (prompt file is large; watch line-length)
- [ ] Q9 Observability counters added for new code paths (metadata emission/stripping)
- [ ] Q10 PR description links Jira ticket + references spec, plan, and this tasks file

---

## Dependencies

- Phase 0 must complete before Phase 1.
- Phase 1 can merge independently.
- Phase 2 can merge after Phase 1 is stable in staging (iterative-refinement prompt tweaks may overlap).
- Phase 3 can merge after Phase 2 (both touch `agent.py` prompt — sequencing avoids conflicts).
- Phase 4 can merge in parallel with Phase 3 (finalize + copilot are distinct files from `agent.py`).
- Phase 5 requires 2 weeks of stable 100% rollout across all four flags.
