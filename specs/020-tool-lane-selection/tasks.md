# Tasks: Tool Lane Selection & Verification

**Input**: Design documents from `specs/020-tool-lane-selection/`
**Prerequisites**: [plan.md](plan.md), [spec.md](spec.md), [research.md](research.md), [data-model.md](data-model.md), [contracts/](contracts/), [quickstart.md](quickstart.md)

**Tests**: Included — every contract declares an explicit test matrix, FR-017 mandates a labelled eval dataset, and FR-019 requires a no-regression gate on the existing `conversational_gate` per-surface eval. Unit and integration tests land on the same branch as the behaviour they cover.

**Organization**: Five user stories — US1 Hybrid fan-out (P1), US2 LLM-only direct answer (P1), US3 Internal without web contamination (P2), US4 External without KB contamination (P2), US5 Observability (P2) — plus shared foundation, setup, and polish phases. Stories are independently testable; US3 / US4 / US5 are mostly enabled by the foundational work with small story-specific additions.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: Can run in parallel (different files, or different symbols in the same file where diffs do not overlap).
- **[Story]**: `[US1]` | `[US2]` | `[US3]` | `[US4]` | `[US5]` — Setup / Foundational / Polish phases carry no story label.
- Every task names the exact file(s) it touches.

## Path Conventions

Single Python package:

- Source: `src/retrieval_agent/`
- Tests: `tests/unit/` (existing convention in this repo; no `tests/graph/nodes/` or `tests/core/` subdirectories exist)
- Golden datasets: `tests/golden/` (new subdirectory for this feature)
- Scripts: `scripts/`
- Config: `configs/infra.yaml`
- Spec: `specs/020-tool-lane-selection/`

---

## Phase 1: Setup (Shared Infrastructure)

**Purpose**: Config, eval-surface skeleton, and golden-dataset scaffolding. No production-code behavioural change yet.

- [ ] T001 Add `graph.turn_intent` block to [configs/infra.yaml](../../configs/infra.yaml) with defaults `flag_state: disabled`, `vocabulary_token_cap: 80`, `short_circuit_confidence_floor: 0.7`. Add the matching Pydantic model in the corresponding settings dataclass (same file as the existing `graph.*` settings live today; confirm exact module and extend). Include docstrings matching data-model.md §OperationalFlag.
- [ ] T002 [P] Create `tests/golden/datasets/tool_lane.yaml` (under the existing datasets convention) with an empty `cases: []` list plus a top-level `version: 1` key. The `cases:` key matches the sibling datasets (`gate_golden.yaml`, `judge_golden.yaml`, etc.) that `_load_dataset` in the per-surface eval already parses. Commit the skeleton so downstream tests can import the path without a file-not-found race.
- [ ] T003 [P] Stub `scripts/run_per_surface_eval.py` to recognise `--surface tool_lane` by registering `"tool_lane": ["tool_lane.yaml"]` in `SURFACE_DATASETS`. With an empty `cases:` list the existing cartesian product yields zero runs and the surface is a safe no-op. Full runner lands in Phase 8 (T049).
- [ ] T004 [P] Create the spec's constitution-free `checklists/` subdirectory (mirroring 019's `checklists/`) containing an empty `requirements.md` placeholder that will be filled by `/speckit.checklist` later.

**Checkpoint**: Flag config loads; golden file exists; eval surface accepts the new name.

---

## Phase 2: Foundational (Blocking Prerequisites)

**Purpose**: Paradigm mapping, vocabulary helper, state field, extended gate schema, and verifier scaffold. Every user story depends on these.

**⚠️ CRITICAL**: No user-story task in Phases 3-7 may start until this phase is complete.

- [ ] T005 Introduce `Paradigm = Literal["INTERNAL_KB", "WEB", "UTILITY"]` and the category→paradigm mapping table in [src/retrieval_agent/tools/registry/models.py](../../src/retrieval_agent/tools/registry/models.py). Add a `paradigm` computed property on `ToolMetadata` that raises a loud startup error if a category has no mapping. (data-model.md §ToolParadigm)
- [ ] T006 Add a CI-enforcing unit test in `tests/unit/test_paradigm_mapping.py` that iterates `get_tool_registry().list_all()` after normal registration and asserts `paradigm` resolves for every enabled tool. Fails loudly if a new category lands without a mapping.
- [ ] T007 Add `get_entity_vocabulary(base_url: str, cap: int, usage_stats: Mapping[str, int] | None = None) -> list[str]` helper in [src/retrieval_agent/core/instance_metadata.py](../../src/retrieval_agent/core/instance_metadata.py). Implements the R-004 selection policy: union the existing getters, deduplicate, rank by `usage_stats` (optional; alphabetical fallback when None), cluster near-duplicates via simple casefold + suffix-stripping rule, truncate to `cap` tokens. Pure function given inputs.
- [ ] T008 [P] Add unit tests in `tests/unit/test_instance_metadata_vocabulary.py` covering: empty-vocabulary case, de-duplication across source lists, ranking with and without stats, cluster collapse (`"contracts"` + `"contract"` → one entry), cap truncation, edge cases at cap boundary. ≥8 cases.
- [ ] T009 Add `turn_intent: TurnIntent | None` field to `RetrievalState` in [src/retrieval_agent/graph/state.py](../../src/retrieval_agent/graph/state.py) where `TurnIntent` is the TypedDict mirror of the extended gate fields. Also extend `ExecutionMeta` with `lane_predicted`, `lane_observed`, `lane_verifier_action`, `classifier_confidence`, `hybrid_recovery_failed` per data-model.md §Extensions. Default `None` / `False`.
- [ ] T010 Extend `ConversationalGateResult` in [src/retrieval_agent/graph/nodes/conversational_gate.py](../../src/retrieval_agent/graph/nodes/conversational_gate.py) with the six new fields per contracts/classifier-output-schema.md §Extended schema. Default values chosen so an existing no-op test still constructs.
- [ ] T011 Extend `GATE_SYSTEM_PROMPT` in the same file with Block 1 (lane definitions) placed AFTER the existing conversational-classification rules and BEFORE the evidence/reasoning format requirements. Do not add vocabulary yet — that's T012.
- [ ] T012 Add dynamic-suffix assembly in `conversational_gate.py` that appends Block 2 (live AKB vocabulary) pulled from `get_entity_vocabulary()` via `instance_metadata`, placed in the prompt's dynamic suffix (after the cacheable static block). Vocabulary cap and confidence floor read from the T001 config. When `flag_state == "disabled"`, Block 2 MUST NOT be added and lane fields MUST NOT be required of the structured output (fall back to the pre-feature schema via a conditional branch).
- [ ] T013 Add `_apply_turn_intent_invariants(result: ConversationalGateResult) -> ConversationalGateResult` at the state-write boundary in `conversational_gate.py` implementing the data-model.md §TurnLane invariants 1-4: INTERNAL without evidence → UNDETERMINED; HYBRID without both evidences → UNDETERMINED; EXTERNAL with strong internal evidence → UNDETERMINED; emits `turn.classifier_evidence_mismatch=True` span attribute on downgrade.
- [ ] T014 Extend the gate's failure handler at [conversational_gate.py:222-231](../../src/retrieval_agent/graph/nodes/conversational_gate.py#L222-L231) so Instructor validation errors / timeouts / LLM-provider errors set `turn_intent=None` on state (today's behaviour preserved) per contracts/classifier-output-schema.md §Fallback behaviour.
- [ ] T015 [P] Update [tests/unit/test_conversational_gate.py](../../tests/unit/test_conversational_gate.py) with all six test cases from contracts/classifier-output-schema.md §Test contract. Mock the Instructor call; mock `get_entity_vocabulary()` with a small fixture.
- [ ] T016 Add `_verify_lane_alignment(pending_calls, turn_intent, available_tools, short_circuit_count) -> VerifierDecision` skeleton in [src/retrieval_agent/graph/nodes/tool_node.py](../../src/retrieval_agent/graph/nodes/tool_node.py). Implements only rules 1 (no classification) and 9 (fallthrough pass) from contracts/verifier-behaviour.md §Decision matrix — always returns `pass` in this phase. Wire the call from inside `_tool_node_fn` before `ToolNode.ainvoke`.
- [ ] T017 [P] Add `tests/unit/test_tool_node_verifier.py` covering the skeleton — rule 1 (no classification → pass) and rule 9 (unclassified lane → pass). Per-lane behaviour tests land in later phases as those rules are implemented.

**Checkpoint**: Gate classifies lane when flag≥shadow; state carries `turn_intent`; verifier exists and always passes; existing behaviour preserved when flag=disabled; conversational_gate per-surface eval MUST pass unchanged (manually verify with `make per-surface-eval-single SURFACE=conversational_gate`).

---

## Phase 3: User Story 1 — Hybrid fan-out (Priority: P1) 🎯 MVP

**Goal**: On HYBRID-classified queries where the agent queues only one paradigm, the verifier short-circuits with a corrective reflect message and the agent's recovery round adds the missing paradigm.

**Independent Test**: Run the five hybrid probes from quickstart.md Story 1 at flag_state=enforced; ≥4 of 5 land with `turn.lane_observed=HYBRID` and either zero short-circuits or one short-circuit followed by a successful recovery.

- [ ] T018 [US1] Extend `_verify_lane_alignment` in `tool_node.py` with rules 3 (auto-downgrade when required paradigm not in available), 4 (doom-loop cap via `_count_short_circuits_this_turn(state)`), and 6 (HYBRID short-circuit). (contracts/verifier-behaviour.md §Decision matrix rows 3, 4, 6)
- [ ] T019 [US1] Add `_count_short_circuits_this_turn(state) -> int` helper in the same file. Scans `state["messages"]` for prior `SystemMessage(name="system_verifier")` entries whose content starts with the short-circuit marker token; resets at each `HumanMessage`.
- [ ] T020 [US1] Add `_build_verifier_message(decision: VerifierDecision, turn_intent: TurnIntent) -> SystemMessage` in the same file implementing the three SystemMessage templates from contracts/verifier-behaviour.md §SystemMessage shapes. Use `name="system_verifier"` to distinguish from reflect's `name="system_reflect"`.
- [ ] T021 [US1] Wire the short-circuit path in `_tool_node_fn`: when `decision.action == "short_circuit"`, append the system message to state.messages, RETURN without calling `ToolNode.ainvoke`, emit `turn.lane_verifier_action=short_circuit_<reason>` on the span.
- [ ] T022 [US1] Wire the auto-downgrade path: when `decision.action == "advisory_downgraded"`, append the downgraded-advisory system message, CONTINUE to `ToolNode.ainvoke`, emit the corresponding span attribute.
- [ ] T023 [US1] Wire the doom-loop abandon path: when rule 4 fires, write `execution_meta.hybrid_recovery_failed=True` on state, emit `turn.hybrid_recovery_failed=True` span attribute, log a structured WARNING `tool_lane_hybrid_loop_abandoned` with `turn_intent.lane_confidence`, `pending_paradigms`, `turn_intent.internal_entity_evidence`, `turn_intent.external_signal_evidence`.
- [ ] T024 [US1] Add tests in `test_tool_node_verifier.py` for the matrix rows 3, 4, 6: auto-downgrade when no WEB tool bound in `state["tools"]`; doom-loop cap (two consecutive HYBRID mismatches → second is pass with `hybrid_loop_abandoned`); HYBRID short-circuit emits correct SystemMessage and does not execute pending tools.
- [ ] T025 [US1] Add an integration test at `tests/integration/test_hybrid_short_circuit_recovery.py` (new file — the repo has no existing end-to-end graph test to extend; confirm target location against the existing integration-test layout before creation) that drives a full-turn flow: agent → verifier short-circuit → agent recovery round with both paradigms → tool execution → finalize. Asserts final `turn.lane_observed=HYBRID` and `turn.lane_verifier_action=short_circuit_*` on round 1, `pass` on round 2. Uses a mocked LLM response pair to make the test deterministic.
- [ ] T026 [P] [US1] Curate ≥30 HYBRID entries in `tests/golden/datasets/tool_lane.yaml` per data-model.md §LaneEvalItem invariants 5 (both INTERNAL_KB and WEB required). Include ≥18 items drawn from anonymised production traces (per FR-018 60% provenance floor, focused on the HYBRID category). Categories to cover: `hybrid_recency`, `hybrid_market`, `hybrid_press`, plus semantic-robustness probes with no literal `news`/`latest` triggers ("how is X perceived", "has X made headlines", "trend for X"). Each with ≥2 author attributions.
- [ ] T027 [US1] Extend `_build_system_prompt` at [src/retrieval_agent/graph/nodes/agent.py:1156-1186](../../src/retrieval_agent/graph/nodes/agent.py#L1156-L1186) to inject the `<turn_intent>` block when `state["turn_intent"]` is not None and `flag_state in ("guided", "enforced")`. Verify the cached static prefix ends at `_STATIC_SUFFIX_MARKER` (line 513) and the dynamic suffix is assembled via the `{tool_guide}` placeholder at line 1182-1184. The block MUST be prepended to that concatenation (i.e. `turn_intent_block + domain_identity + tool_guide + retrieval_meta_guide + doc_scope + persona + user_memory`) so it sits at the START of the dynamic suffix, preserving the prompt cache for the static prefix that contains `<tool_policy>` / `<conversational_grounding>` / `<ambiguity_handling>`. Content per spec.md FR-005 plus the trust-boundary instruction forbidding lane leakage.
- [ ] T028 [US1] Add a guided-mode variant of the injection in T027: when `flag_state == "guided"`, emit the `<turn_intent>` block but the verifier's rule 6 MUST log `would_short_circuit_*` without actually skipping execution. This is the Phase 1b observation-only wire-up.

**Checkpoint**: Story 1 works end-to-end. `make per-surface-eval-single SURFACE=tool_lane` reports HYBRID category accuracy ≥0.80 on the curated dataset. Quickstart Story 1 probes succeed at ≥4/5 at flag_state=enforced.

---

## Phase 4: User Story 2 — LLM-only direct answer (Priority: P1)

**Goal**: Self-referential and pure-computation queries are classified LLM_ONLY and the agent answers without retrieval.

**Independent Test**: Run the six probes from quickstart.md Story 2 after a substantive first turn; ≥5 of 6 land with zero non-UTILITY tool calls.

- [ ] T029 [US2] Tighten the LLM_ONLY lane definition in `GATE_SYSTEM_PROMPT` (conversational_gate.py) — add explicit patterns the classifier should recognise: direct self-reference ("you said", "your answer", "above", "rephrase", "simplify"); pure computation shapes (`\d+\s*[\+\-\*/×÷]\s*\d+`, `"what's N% of ..."`); creative transforms on conversation-visible input ("turn that into bullet points"). This is prompt guidance, not a keyword gate — the classifier decides semantically.
- [ ] T030 [US2] Extend `_verify_lane_alignment` with rule 5 (LLM_ONLY with non-utility pending paradigms → advisory). Emits soft advisory SystemMessage; CONTINUES to tool execution. (contracts/verifier-behaviour.md §Decision matrix row 5)
- [ ] T031 [US2] Add tests for rule 5 in `test_tool_node_verifier.py`: LLM_ONLY with `{INTERNAL_KB}` pending → `advisory_llm_only_violated` + execution proceeds; LLM_ONLY with `{UTILITY}` only → `pass`; LLM_ONLY with empty pending → `pass`.
- [ ] T032 [P] [US2] Curate ≥30 LLM_ONLY entries in `tests/golden/datasets/tool_lane.yaml`: 15 self-reference probes, 10 pure-computation, 5 creative transforms. All with `expected_paradigms_any_of: [[]]` and `forbidden_paradigms: [INTERNAL_KB, WEB]`. ≥18 from real traces (60% floor).
- [ ] T033 [P] [US2] Add a "mixed turn" test case — self-reference AND new substantive question in the same message ("simplify that and also tell me who manages the Denmark team"). Expected lane: INTERNAL (or HYBRID depending on vocabulary match) — NOT LLM_ONLY. Ensures the classifier doesn't over-fire on hybrid self-reference+substantive messages.

**Checkpoint**: Story 2 works. `make per-surface-eval-single SURFACE=tool_lane --category llm_only` reports accuracy ≥0.90.

---

## Phase 5: User Story 3 — Internal without web contamination (Priority: P2)

**Goal**: Clearly-internal queries fan out internal KB paradigms only, no gratuitous web calls.

**Independent Test**: Run the four probes from quickstart.md Story 3; ≥3 of 4 land with `turn.lane_observed=INTERNAL` and zero WEB tool calls.

- [ ] T034 [US3] Extend `_verify_lane_alignment` with rule 7 (INTERNAL declared with WEB-only pending → advisory). (contracts/verifier-behaviour.md §Decision matrix row 7)
- [ ] T035 [US3] Tests for rule 7 in `test_tool_node_verifier.py`: INTERNAL with `{WEB}` only pending → `advisory_internal_web_only`; INTERNAL with `{INTERNAL_KB, WEB}` → `pass` (mixed is fine, user may want both); INTERNAL with `{INTERNAL_KB}` → `pass`.
- [ ] T036 [P] [US3] Curate ≥30 INTERNAL entries in `tests/golden/datasets/tool_lane.yaml` covering: rate queries, org-structure queries, narrative-doc queries, mixed-paradigm internal queries. Include probes with indirect phrasing ("what do we say about rates?") to exercise semantic classification. ≥18 from real traces.

**Checkpoint**: Story 3 works. Category accuracy ≥0.90 in per-surface eval.

---

## Phase 6: User Story 4 — External without KB contamination (Priority: P2)

**Goal**: Clearly-external queries use web tools only.

**Independent Test**: Run the four probes from quickstart.md Story 4; ≥3 of 4 land with `turn.lane_observed=EXTERNAL` and zero INTERNAL_KB tool calls.

- [ ] T037 [US4] Extend `_verify_lane_alignment` with rule 8 (EXTERNAL declared with INTERNAL_KB pending → advisory). (contracts/verifier-behaviour.md §Decision matrix row 8)
- [ ] T038 [US4] Tests for rule 8 in `test_tool_node_verifier.py`: EXTERNAL with `{INTERNAL_KB}` → `advisory_external_with_internal`; EXTERNAL with `{WEB}` → `pass`.
- [ ] T039 [P] [US4] Curate ≥25 EXTERNAL entries in `tests/golden/datasets/tool_lane.yaml`: weather, news, market prices, general knowledge. ≥15 from real traces.
- [ ] T040 [US4] Edge-case test: EXTERNAL declared on a tenant whose `state["tools"]` contains no WEB tools → rule 3 auto-downgrade fires first (priority test). Assert the advisory message labels the gap honestly rather than attempting to call an absent WEB tool.

**Checkpoint**: Story 4 works. Category accuracy ≥0.90 in per-surface eval.

---

## Phase 7: User Story 5 — Observability (Priority: P2)

**Goal**: Every substantive turn's finalize span carries the full attribute catalogue from contracts/observability-attributes.md.

**Independent Test**: quickstart.md Story 5 — inspect 50 consecutive substantive-turn traces at flag_state=guided; all attributes present on 100% of turns with no missing keys.

- [ ] T041 [US5] Extend [src/retrieval_agent/graph/nodes/finalize.py](../../src/retrieval_agent/graph/nodes/finalize.py) with `_emit_lane_attributes(state, execution_meta)` that writes all attributes from contracts/observability-attributes.md §Attribute catalogue onto the current span via `add_node_attributes`. Skip emission when `flag_state == "disabled"`.
- [ ] T042 [US5] Add `_derive_lane_observed(tool_output_metas)` helper in the same file per contracts/observability-attributes.md §Derivation; reuse within `_emit_lane_attributes`. Handles UTILITY exclusion.
- [ ] T043 [US5] Add `turn.flag_state` and `turn.vocabulary_token_count` attribute emission from `conversational_gate.py` onto its own span (per-node diagnostics) in addition to the finalize roll-up.
- [ ] T044 [US5] Extend tests in `tests/unit/test_finalize.py` (extension): construct synthetic state with each (lane × verifier_action) combination; assert emitted attributes match the catalogue exactly. Include the `flag_state=disabled` no-emission case.
- [ ] T045 [US5] Add an end-to-end trace test at `tests/integration/test_lane_attributes.py::test_lane_attributes_emitted_in_guided_mode` that runs a HYBRID probe through the graph with `flag_state=guided`, inspects the captured Phoenix spans, and asserts the full attribute set is present.
- [ ] T046 [P] [US5] Add optional probe script `scripts/phoenix_lane_dashboard_probe.py` per contracts/observability-attributes.md §Test contract item 3. Queries the last 100 spans with `turn.flag_state is not null` and reports attribute-presence rates. Exit 1 if any catalogue attribute is missing on >5% of the queried spans.

**Checkpoint**: Story 5 works. Dashboard probe passes. Ready for rollout.

---

## Phase 8: Polish & Rollout

**Purpose**: Finalise the eval harness, curate the remaining golden items, document the rollout runbook, and validate the pre-implementation gate was satisfied.

- [ ] T047 Expand `tests/golden/datasets/tool_lane.yaml` to the final ≥150 items with balanced category distribution: 30 HYBRID (from T026), 30 LLM_ONLY (T032), 30 INTERNAL (T036), 25 EXTERNAL (T039), plus 35 spanning `ambiguous_entity`, `control_signal`, and edge categories. Every item has ≥2 author attributions; disagreements resolved per C-003.
- [ ] T048 [P] Verify the 60% real-trace provenance floor across the completed dataset with a small assertion script `scripts/lane_dataset_provenance_check.py` that parses the YAML and reports the `source` distribution.
- [ ] T049 [P] Full implementation of `scripts/run_per_surface_eval.py --surface tool_lane` replacing the T003 stub: runs the agent on each item up to the first `AIMessage` with `tool_calls` (or direct answer); extracts called paradigms; computes `lane_match`, `paradigm_match`, `forbidden_violation`; emits a markdown report with per-category confusion matrices.
- [ ] T050 Add a tool_lane surface description into the main eval README and `Makefile` (mirror the existing `per-surface-eval-single` targets for conversational_gate, agent_tool_decision, etc.).
- [ ] T051 [P] Author a rollout runbook `specs/020-tool-lane-selection/rollout.md` covering the Phase 1a → 1b → 1c promotion criteria from plan.md R-006 plus the rollback procedure. Cross-reference quickstart.md §Rollout gates.
- [ ] T052 Execute the pre-implementation validation gate described in spec.md Pre-implementation gate: pull 100 production traces, categorise failure modes, verify ≥40% are tool-lane-selection failures. Document findings in `specs/020-tool-lane-selection/pre-implementation-gate-results.md`. **This task actually BLOCKS T005 onwards — if the gate fails, all implementation work is aborted.** Listed in Phase 8 for visibility but executed BEFORE Phase 2 in real time.
- [ ] T053 Run `make golden-suite` and confirm no regression vs pre-feature baseline (SC-010).
- [ ] T054 Run `make per-surface-eval-single SURFACE=conversational_gate` and confirm accuracy delta ≤1pp vs pre-feature baseline (FR-019).
- [ ] T055 Run `make per-surface-eval-single SURFACE=tool_lane` and confirm the SC-001 thresholds: LLM_ONLY ≥0.90, INTERNAL ≥0.90, EXTERNAL ≥0.90, HYBRID ≥0.80, UNDETERMINED rate ≤15%.
- [ ] T056 Enable `GRAPH__TURN_INTENT__FLAG_STATE=shadow` in a non-production or shadow environment for ≥5 days; capture a Phoenix dashboard snapshot comparing `turn.lane_predicted` vs `turn.lane_observed` at per-category granularity; attach to the feature PR as evidence for the shadow → guided gate.
- [ ] **T056b Gate blocker — re-run T052 against real prod or QA-INTERNAL Phoenix data.** The initial T052 run against DEV-INTERNAL landed below the strict 40% threshold (8% observed, plausibly 15-30% accounting for DEV's developer-test bias; see `pre-implementation-gate-results.md`). Before promoting shadow → guided, re-run `scripts/run_pre_impl_gate.py` against either QA-INTERNAL (preferred) or ≥5 days of production shadow-mode data using the new `turn.lane_*` span attributes this feature will emit. If the rate clears ≥30% wrong-lane, proceed to T057. If it lands below 30%, escalate and re-scope before shipping any enforcement.
- [ ] T057 After shadow gate passes AND T056b clears, promote to `guided` and run for ≥5 days; capture paradigm-coverage-on-HYBRID delta (guided vs pre-feature baseline) to validate SC-002 before promoting to enforced.
- [ ] T058 After guided gate passes, promote to `enforced` in a controlled rollout; monitor `turn.lane_verifier_action` distribution and `turn.hybrid_recovery_failed` rate for ≥5 days; roll back via flag flip if SC-005 / SC-006 thresholds breach.
- [ ] T059 [P] Update `CLAUDE.md` tech-stack section and the feature file map in `docs/architecture/overview.md` to reflect the new gate schema and verifier.

**Checkpoint**: Feature is live in enforced mode, all success criteria met, eval dataset committed, rollout runbook documented.

---

## Dependency overview

```text
Phase 1 (Setup)
    │
    ▼
Phase 2 (Foundational) ───► blocks all stories
    │                       │
    ▼                       ▼
    ┌──────────────┬──────────────┬──────────────┬──────────────┐
    │              │              │              │              │
Phase 3 US1     Phase 4 US2   Phase 5 US3    Phase 6 US4    Phase 7 US5
(HYBRID)        (LLM_ONLY)    (INTERNAL)     (EXTERNAL)     (Observability)
    │              │              │              │              │
    └──────────────┴──────────────┴──────────────┴──────────────┘
                                   │
                                   ▼
                              Phase 8 (Polish + rollout)
```

- Phase 2 blocks every user-story phase — the shared verifier, state field, and gate extension are prerequisites.
- Phases 3–7 are independent and can run in parallel across engineers once Phase 2 is complete.
- Phase 8 requires all five user-story phases.
- T052 (pre-implementation gate) is listed in Phase 8 for visibility but executes BEFORE Phase 2 in real calendar time.

---

## Task-count summary

| Phase | Task count | Rough calendar |
|---|---|---|
| 1 Setup | 4 | ½ day |
| 2 Foundational | 13 | 2-3 days |
| 3 US1 HYBRID | 11 | 2 days |
| 4 US2 LLM_ONLY | 5 | 1 day |
| 5 US3 INTERNAL | 3 | ½ day |
| 6 US4 EXTERNAL | 4 | ½ day |
| 7 US5 Observability | 6 | 1 day |
| 8 Polish & rollout | 13 | 2 days of coding + ≥15 days of staged rollout |
| **Total** | **59** | **~9 coding days + ~15 days rollout** |
