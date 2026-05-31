# Tasks: Multi-Hop Graph Query Robustness

**Input**: Design documents from `specs/019-multihop-cypher-robustness/`
**Prerequisites**: [plan.md](plan.md), [spec.md](spec.md), [research.md](research.md), [data-model.md](data-model.md), [contracts/](contracts/), [quickstart.md](quickstart.md)

**Tests**: Included — spec SC-003 requires a curated valid/invalid corpus, and every contract declares an explicit test matrix that must be exercised by unit tests on the same branch that introduces the behaviour.

**Organization**: Three user stories (US1 Multi-hop robustness — P1, US2 Validator support — P1, US3 Chain-aware schema rendering — P2) plus shared foundation tasks. Each story is independently testable; US3 is a quality booster for US1 and can ship before or after US1 once US2 is in.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: Can run in parallel (different files / different symbols in the same file where diffs do not overlap)
- **[Story]**: `[US1]` | `[US2]` | `[US3]` — Setup / Foundational / Polish phases carry no story label
- Every task names the exact file(s) it touches

## Path Conventions

Single Python package:

- Source: `src/retrieval_agent/tools/definitions/graph/graph_search.py`
- Tests: `tests/unit/test_graph_search.py`
- Fixtures: `tests/unit/fixtures/multihop_cypher/`
- Scripts: `scripts/run_graph_multihop_benchmark.py`, `scripts/compare_benchmark.py`
- Spec: `specs/019-multihop-cypher-robustness/`

---

## Phase 1: Setup (Shared Infrastructure)

**Purpose**: Create the benchmark corpus directory and the benchmark scripts referenced by `quickstart.md`. Does not touch production code.

- [ ] T001 Create fixtures directory `tests/unit/fixtures/multihop_cypher/` with empty `valid_patterns.json` and `invalid_patterns.json` skeletons (`[]`). Commit the placeholder so downstream tests can import the path without a "file not found" race.
- [ ] T002 [P] Add `scripts/run_graph_multihop_benchmark.py` that takes `--questions <path>` and `--out <path>`, streams questions through the live `retrieval_agent` graph, and writes per-question `{grounded_answer, hit_repair_loop, latency_ms, hop_count_max}` to JSON. Minimal wiring over the existing CLI entry; no production-code changes.
- [ ] T003 [P] Add `scripts/compare_benchmark.py` that loads baseline + after JSONs from T002 and asserts the SC-001 / SC-002 / SC-005 gates (≥30 pp grounded-answer, ≥50 % repair-loop reduction, ≥20 % p50 latency reduction). Exit code non-zero on any gate failure.

**Checkpoint**: Corpus skeleton and benchmark scripts exist; baseline can be captured.

---

## Phase 2: Foundational (Blocking Prerequisites)

**Purpose**: Shared types and env plumbing that every user story builds on.

**⚠️ CRITICAL**: No user story work can start until this phase is complete.

- [ ] T004 Introduce `HopPattern` frozen dataclass in `src/retrieval_agent/tools/definitions/graph/graph_search.py` with fields `rel_type: str`, `direction: Literal["forward","reverse","undirected"]`, `min_hops: int`, `max_hops: int`, `is_variable_length: bool`. Purely a type definition — no parsing yet. (data-model.md §HopPattern)
- [ ] T005 Introduce `Chain` frozen dataclass in the same file with fields `start_label`, `end_label`, `hops: tuple[HopPattern, ...]`, `total_min_hops`, `total_max_hops`. Computed fields derived in `__post_init__` or a classmethod `from_hops`. (data-model.md §Chain)
- [ ] T006 Promote `_SchemaIndex` from `NamedTuple` to a frozen `@dataclass` in the same file and add a `chains: tuple[Chain, ...]` field defaulted to `()`. Update the sole `_SchemaIndex(...)` call site in `_build_schema_index`. No chain enumeration yet — just the shape. (data-model.md §_SchemaIndex)
- [ ] T007 Add `_resolve_max_hop_depth() -> int` helper in the same file modelled on the existing `_resolve_schema_text_budget` — reads `RA_GRAPH_MAX_HOP_DEPTH`, validates `>= 1`, falls back to `5`, logs one WARNING per process on invalid values. Add `_DEFAULT_MAX_HOP_DEPTH = 5` module constant. (contracts/hop-depth-and-truncation-envelope.md §Configuration)
- [ ] T008 [P] Add `tests/unit/test_graph_search.py::TestResolveMaxHopDepth` covering default, valid override, zero, negative, non-integer, and idempotent warning-once semantics. 5 cases.

**Checkpoint**: Types and env plumbing landed; `_SchemaIndex.chains` is empty but every existing test still passes.

---

## Phase 3: User Story 2 — Validator accepts variable-length, rejects garbage (Priority: P1)

**Why US2 before US1**: US1 (multi-hop robustness) emits variable-length Cypher; without US2 every such query is a false positive in the validator and US1 can't be measured honestly.

**Goal**: `_validate_cypher_against_schema` accepts every syntactic variable-length form with a valid rel_type and produces precise violations on unknown rel_types, inverted bounds, missing rel_type, and hop-cap overrun.

**Independent Test**: `tests/unit/test_graph_search.py::TestVariableLengthValidation` and `::TestMultiHopCorpus` both pass; zero false positives on `valid_patterns.json`; 100 % true positives on `invalid_patterns.json`.

- [ ] T009 [US2] Extend `_REL_PATTERN_RE` in `src/retrieval_agent/tools/definitions/graph/graph_search.py` to capture optional trailing `*[bounds]` group. Existing callers continue to receive the rel_type unchanged; new captures are available to a bounds-parse helper. (contracts/variable-length-cypher-validation.md §Syntactic forms)
- [ ] T010 [US2] Extend `_REL_FULL_PATTERN_RE` in the same file to capture the same optional `*[bounds]` group after the rel_type so the full directional matcher can emit `HopPattern` instances end-to-end.
- [ ] T011 [US2] Add `_parse_hop_bounds(raw: str | None) -> tuple[int, int]` helper in the same file. Handles `None` → (1,1), `""` → (1, cap), `"n"` → (n,n), `"m..n"` → (m,n), `"..n"` → (1,n), `"m.."` → (m, cap). Returns `(min, max)` integers. Accepts `cap: int` parameter so the caller supplies the resolved `RA_GRAPH_MAX_HOP_DEPTH`.
- [ ] T012 [US2] Add `_iter_hop_patterns(cypher_no_strings: str, cap: int) -> Iterator[tuple[HopPattern, re.Match]]` in the same file. Walks `_REL_FULL_PATTERN_RE` matches, composes each into a `HopPattern` via `_parse_hop_bounds`, yields the pair. Central single-pass replacement for today's ad-hoc regex walks inside `_validate_cypher_against_schema`.
- [ ] T013 [US2] Refactor `_validate_cypher_against_schema` in the same file to consume `_iter_hop_patterns` for rel-type / direction / endpoint checks. No behaviour change for fixed-hop single-hop queries (verified by existing tests). (contracts/variable-length-cypher-validation.md §Invariants)
- [ ] T014 [US2] In `_validate_cypher_against_schema`, add the variable-length specific violations: `unknown_rel_type` (already exists — reuse but add `pattern_snippet` for variable-length), `inverted_bounds`, `missing_rel_type`, `hop_depth_exceeded`. Messages match the templates in contracts/variable-length-cypher-validation.md §Violations produced. Dedup per distinct offending pattern.
- [ ] T015 [US2] Thread `RA_GRAPH_MAX_HOP_DEPTH` through `_validate_cypher_against_schema`. Signature becomes `_validate_cypher_against_schema(cypher, index, *, max_hop_depth: int = _DEFAULT_MAX_HOP_DEPTH)`. All existing call sites pass the env-resolved cap.
- [ ] T016 [US2] Add `graph_search_hop_cap_exceeded` WARNING structured-log event (one-per-distinct-query) inside the validator when `hop_depth_exceeded` fires. Payload `cypher_snippet`, `requested_max_hops`, `cap`. (contracts/hop-depth-and-truncation-envelope.md §Structured log mirrors)
- [ ] T017 [P] [US2] Curate `tests/unit/fixtures/multihop_cypher/valid_patterns.json` — ≥30 entries covering all 10 rows of the variable-length-cypher-validation.md test matrix rows 1–6 plus extensions (mixed directions, self-joins, optional matches, multi-hop chains). Each entry `{"cypher": str, "notes": str}`.
- [ ] T018 [P] [US2] Curate `tests/unit/fixtures/multihop_cypher/invalid_patterns.json` — ≥30 entries covering rows 7–10 plus unknown labels, unknown properties, wrong direction, hop-cap overrun, chain-not-connectable. Each entry `{"cypher": str, "expected_violation_keyword": str}`.
- [ ] T019 [US2] Add `tests/unit/test_graph_search.py::TestVariableLengthValidation` covering the 10-row matrix from contracts/variable-length-cypher-validation.md. Synthetic `_SchemaIndex` fixture declares `Person`, `Company`, `REPORTS_TO`, `WORKS_AT`.
- [ ] T020 [US2] Add `tests/unit/test_graph_search.py::TestHopCapEnforcement` covering the 10-row matrix from contracts/hop-depth-and-truncation-envelope.md rows 1–3 and 7–10 (cap-specific rows). Uses `monkeypatch.setenv("RA_GRAPH_MAX_HOP_DEPTH", "3")` to exercise overrides.
- [ ] T021 [US2] Add `tests/unit/test_graph_search.py::TestMultiHopCorpus` — parameterises over `valid_patterns.json` and `invalid_patterns.json`. Asserts every valid row yields `[]` and every invalid row yields ≥1 violation whose message contains the `expected_violation_keyword`.

**Checkpoint**: Validator is variable-length-aware and hop-cap-aware with zero false positives on the corpus.

---

## Phase 4: User Story 3 — Chain-aware schema rendering (Priority: P2)

**Why US3 before US1**: US1 (multi-hop robustness) depends on the planner seeing connectable chains to emit multi-hop Cypher on first attempt. Without US3, US1 reverts to the current "guess then repair" loop.

**Goal**: The planner's rendered schema includes a deterministic `Connectable Chains` section derived from the live schema, budget-aware, and referenced by a new rule in `_PLANNER_BASE_RULES`. Planner-declared chains validate against this set.

**Independent Test**: `TestChainEnumeration` and extended `TestSchemaContextFormatting` pass; rendered schema string contains a `Connectable Chains (depth <= 5):` section for any schema with ≥1 `rel_endpoint`.

- [ ] T022 [US3] Implement `_enumerate_chains(index: _SchemaIndex, max_depth: int) -> tuple[Chain, ...]` in `src/retrieval_agent/tools/definitions/graph/graph_search.py`. BFS over `rel_endpoints`, cycle-prevention rule exactly as described in contracts/entity-chain-schema-rendering.md §Chain enumeration algorithm. Returns sorted tuple for determinism.
- [ ] T023 [US3] Wire `_enumerate_chains` into `_build_schema_index`. After building the existing frozen fields, compute `chains = _enumerate_chains(partial_index, _resolve_max_hop_depth())` and include on the returned `_SchemaIndex`. (data-model.md §_SchemaIndex new field)
- [ ] T024 [US3] Implement `_format_chain(chain: Chain) -> str` in the same file producing `"(Label1)-[:REL1]->(Label2)-[:REL2]->(Label3)"` with `<-` for reverse hops. Deterministic — unit-testable in isolation.
- [ ] T025 [US3] Extend `_build_schema_context` in the same file to append a `Connectable Chains (depth <= {cap}):` block when `index.chains` is non-empty. Obeys existing `_DEFAULT_SCHEMA_TEXT_BUDGET`; degrades by dropping longer chains first and appending `[truncated: N chains omitted]` marker; emits a one-per-turn WARNING `planner_chain_render_budget_hit=True` event. (contracts/entity-chain-schema-rendering.md §Rendered output format)
- [ ] T026 [US3] Append one rule line to `_PLANNER_BASE_RULES` exactly as in contracts/entity-chain-schema-rendering.md §Planner prompt wiring: "When a question spans multiple entities, pick a chain from the `Connectable Chains` block and express the traversal in a single Cypher query. Use variable-length syntax (`*1..N`) for repeated same-type hops. Never emit a chain that is not in that block."
- [ ] T027 [US3] Extend `_build_few_shot_examples` in the same file to emit one additional synthesised multi-hop example when `index.chains` is non-empty. Pick the shortest chain whose endpoints both have name-like properties; template follows contracts/entity-chain-schema-rendering.md §Planner prompt wiring §Few-shot.
- [ ] T028 [US3] Add a `chain_not_in_schema` violation path to `_validate_references_against_schema` for `SchemaReference` entries that describe a chain (structured as `"Label-[:REL]->Label"` or an equivalent tuple form, TBD in task T029). Violations produced exactly as in contracts/entity-chain-schema-rendering.md §Invariants row 5.
- [ ] T029 [US3] Extend `SchemaReference` in the same file with an optional `chain: tuple[tuple[str, str, str], ...] | None = None` field (sequence of `(from_label, rel_type, to_label)` triples) so the planner can self-declare whole chains, not just (label, property) pairs. Preserve backwards compatibility: existing (label, property) usage remains valid. (data-model.md reflects the additive field; planner prompt emits chains when used.)
- [ ] T030 [P] [US3] Add `tests/unit/test_graph_search.py::TestChainEnumeration` covering the 6-row matrix from contracts/entity-chain-schema-rendering.md: two-label, triangular, cyclic, oversized-budget, empty, invalid-reference.
- [ ] T031 [P] [US3] Extend `tests/unit/test_graph_search.py::TestSchemaContextFormatting` with two new cases: (a) `Connectable Chains` section present + correctly ordered for a 3-label fixture, (b) budget truncation marker appears for an 80×120 synthetic fixture.
- [ ] T032 [P] [US3] Add `tests/unit/test_graph_search.py::TestBuildFewShotExamplesMultiHop` — existing few-shot tests stay green; new test asserts a multi-hop template is present whenever `chains` is non-empty and absent when it is empty.

**Checkpoint**: Planner receives chains; validator rejects plans that reference non-existent chains.

---

## Phase 5: User Story 1 — Reliable multi-hop answers (Priority: P1) 🎯 MVP

**Goal**: End-to-end first-attempt multi-hop quality improves measurably against the baseline, with truncation surfaced honestly in the tool envelope.

**Independent Test**: Run `scripts/run_graph_multihop_benchmark.py` before and after; `scripts/compare_benchmark.py` passes SC-001 / SC-002 / SC-005 gates. `TestTruncationEnvelope` passes.

- [ ] T033 [US1] Extend `CypherExecutionEnvelope` assembly in `create_graph_search_tool` in `src/retrieval_agent/tools/definitions/graph/graph_search.py` to populate `hop_count_max`, `used_variable_length`, `truncated`, `truncation_reason`. Computation driven by `_iter_hop_patterns` output for the executed Cypher and the AKB response shape. (contracts/hop-depth-and-truncation-envelope.md §Envelope fields + §Truncation rule)
- [ ] T034 [US1] Add `_detect_truncation(response_payload: dict, executed_cypher: str, requested_limit: int) -> tuple[bool, str | None]` helper in the same file encoding the two-source rule from contracts/hop-depth-and-truncation-envelope.md §Truncation rule. AKB warnings take precedence when both fire.
- [ ] T035 [US1] Extend the `graph_search_complete` structured-log event to include the four envelope fields plus `declared_chains` and `planner_chain_render_budget_hit` as in contracts/hop-depth-and-truncation-envelope.md §Structured log mirrors. One additional kwarg per field on the existing `logger.info(...)` call site.
- [ ] T036 [US1] Wire `max_hop_depth` into the repair path (`_generate_cypher_query`) so the single-query repair validates against the same cap as the multi-candidate planner. Reuses the same `_validate_cypher_against_schema(..., max_hop_depth=...)` call.
- [ ] T037 [US1] Ensure the repair prompt explicitly mentions the `Connectable Chains` block (already in the system prompt via US3) and instructs the LLM to pick from it on retry. One-line prompt addition inside `_generate_cypher_query`'s user message template.
- [ ] T038 [US1] Build the multi-hop benchmark question set at `specs/019-multihop-cypher-robustness/benchmarks/multihop_questions.json` with at least 20 questions drawn from the class Marian and Mateusz flagged (Lars Bloch, account-to-projects traversals, manager chains, etc.). Each question carries a short `expected_chain` field in the notes for triage. (research.md §R5, quickstart.md §Story 1 baseline)
- [ ] T039 [US1] Add `tests/unit/test_graph_search.py::TestTruncationEnvelope` covering the 4 relevant rows from contracts/hop-depth-and-truncation-envelope.md §Test matrix (single-hop regression, AKB warning, row-limit signal, envelope default values).
- [ ] T040 [US1] Add `tests/unit/test_graph_search.py::TestRepairPathHopCap` asserting a repair pass (a) receives `max_hop_depth` and rejects an over-cap first draft and (b) the follow-up draft that respects the cap is accepted.
- [ ] T041 [US1] Add `tests/unit/test_graph_search.py::TestSingleHopRegression` — snapshot the full envelope shape produced by a known single-hop Cypher against the pre-feature snapshot (stored as an inline fixture). Fails if any pre-existing field drifts (FR-010).
- [ ] T042 [US1] Capture the baseline: run `scripts/run_graph_multihop_benchmark.py --out specs/019-multihop-cypher-robustness/benchmarks/baseline.json` against the *current* branch tip (US2 + US3 landed, US1 envelope changes not yet shipped). Commit the JSON.
- [ ] T043 [US1] Capture the after state: rerun the benchmark and write `specs/019-multihop-cypher-robustness/benchmarks/after.json`. Run `scripts/compare_benchmark.py baseline.json after.json`; gate must pass. Commit both JSONs for audit.

**Checkpoint**: SC-001, SC-002, SC-005 gates pass; truncation is visible in envelope + log; single-hop behaviour byte-identical.

---

## Phase 6: Polish & Cross-Cutting

**Purpose**: Documentation, regression guardrails, and environment knob exposure.

- [ ] T044 Run `ruff check src/retrieval_agent/tools/definitions/graph/graph_search.py tests/unit/test_graph_search.py` — must be clean.
- [ ] T045 Run `pyrefly check src/retrieval_agent/tools/definitions/graph/graph_search.py tests/unit/test_graph_search.py` — must be clean on touched files.
- [ ] T046 [P] Run the full unit suite `CHECKPOINTER__BACKEND=memory python -m pytest tests/unit -q`; all tests must pass (SC-004 no regression gate).
- [ ] T047 [P] Update `CLAUDE.md` with one sentence under "Environment knobs": `RA_GRAPH_MAX_HOP_DEPTH` (default 5, min 1) caps graph traversal depth and is enforced inside the graph-search Cypher validator.
- [ ] T048 [P] Update `specs/019-multihop-cypher-robustness/checklists/requirements.md` — flip the "Feature Readiness" items from `[x]` to `[x] (delivered)` and add a dated completion note at the bottom.
- [ ] T049 [P] Author a tight PR description at `specs/019-multihop-cypher-robustness/PR_DESCRIPTION.md` mirroring the style of `specs/018-dev-triage-fixes/PR_DESCRIPTION.md` — summary, SC-gate table, rollback plan, follow-ups.
- [ ] T050 Double-check commit messages follow the repo style (lowercase-scoped `feat(graph):` / `test(graph):` / `docs(spec):`; no em dashes; body wrapped at 72 cols).

---

## Dependencies

**Intra-phase**:

- T004 → T005 (Chain uses HopPattern)
- T005 → T006 (SchemaIndex stores Chain)
- T006 → T023 (chain wiring)
- T007 → T008, T015, T020 (cap resolver used by tests and validator)
- T009, T010 → T011 → T012 → T013 → T014 (validator refactor chain)
- T015 → T016 (log event fires inside updated validator)
- T017, T018 → T021 (corpus feeds parameterised test)
- T019, T020, T021 gated on T014
- T022 → T023 → T024 → T025 → T026 → T027 (chain rendering + prompt wiring)
- T028 needs T029 (SchemaReference shape must exist before validator can be extended)
- T033 → T034 (envelope uses detect-truncation helper)
- T036 needs T015 (repair path consumes same cap)
- T042 captures baseline AFTER US2 + US3 land and BEFORE US1 envelope changes ship; T043 runs after T033–T041.

**Inter-phase**:

- Phase 1 → Phase 2 → (Phase 3 ∥ Phase 4) → Phase 5 → Phase 6
- Phase 3 (US2) and Phase 4 (US3) are parallel-safe: they edit disjoint regions of `graph_search.py` (validator vs. schema rendering) and disjoint test classes. Merge conflicts limited to the `_SchemaIndex` imports (T006) which lands in Phase 2.

## Parallel execution examples

**During Phase 2 (Foundational)**:

- `T008` runs in parallel with `T004/T005/T006/T007` — it is a pure test addition against the new `_resolve_max_hop_depth` symbol.

**During Phase 3 (US2)**:

- `T017`, `T018` can run in parallel with each other and with `T009–T016` once the symbol signatures are final (i.e. after T015 is drafted). They are corpus JSON, no code dependency.
- `T019`, `T020`, `T021` are independent test classes — they can be authored in parallel on separate commits.

**During Phase 4 (US3)**:

- `T030`, `T031`, `T032` are independent test classes and run in parallel.
- `T022–T025` sequential (algorithm → index wire-in → formatter → context builder).
- `T026`, `T027` are the same file but different functions; can be done in one touch or two sequential commits.

**During Phase 5 (US1)**:

- `T039`, `T040`, `T041` are independent test classes — parallelizable once `T033–T035` ship.

**During Phase 6 (Polish)**:

- `T046`, `T047`, `T048`, `T049` are all parallelizable (different files or independent sections). `T044`, `T045` are sequential on the same files but both must pass before merge.

## Independent test criteria (per story)

- **US2** passes when `TestVariableLengthValidation`, `TestHopCapEnforcement`, `TestMultiHopCorpus`, `TestResolveMaxHopDepth` all green; zero false positives on the curated corpus.
- **US3** passes when `TestChainEnumeration`, extended `TestSchemaContextFormatting`, `TestBuildFewShotExamplesMultiHop` all green; rendered prompt visually contains a `Connectable Chains` block when the schema has relationships.
- **US1** passes when `TestTruncationEnvelope`, `TestRepairPathHopCap`, `TestSingleHopRegression` green AND the benchmark compare script exits 0 on the captured baseline vs after runs.

## Implementation strategy

- **MVP path**: Setup → Foundational → US2 → US3 → US1. US1 is the measurable user-facing goal and depends on US2 + US3.
- **Minimum shippable slice** if time is short: Setup + Foundational + US2 only. This alone removes the validator false-positive class (FR-004, FR-005, SC-003) and lets the current planner start emitting variable-length queries without being rejected. US3 and US1 can follow in a subsequent PR.
- **Incremental delivery**: each story phase is its own commit (or small stack of commits) on this branch. The branch's final commit adds `T042/T043` baseline/after JSON and the `PR_DESCRIPTION.md`; the PR can then be opened against `main`.

## Total task count

- Phase 1 Setup: 3
- Phase 2 Foundational: 5
- Phase 3 US2: 13
- Phase 4 US3: 11
- Phase 5 US1: 11
- Phase 6 Polish: 7

**Total: 50 tasks**. Parallelizable tasks flagged with `[P]`: 14 (~28 % of the plan).

## Suggested MVP scope

Setup + Foundational + US2 + US3 (30 tasks). Delivers the validator and schema-rendering changes that remove the biggest false-positive / guess-then-repair class of failures. Defer US1 (envelope + benchmark closure) to a follow-up PR if needed; the infra is still shippable because every change is backwards-compatible.
