# Spec 019: Multi-Hop Graph Query Robustness

Landed on branch `019-multihop-cypher-robustness`. Makes the `graph_search` tool answer multi-hop questions on first attempt, stop rejecting valid variable-length Cypher as a false positive, and surface truncation honestly in the tool envelope. All changes are backwards-compatible with the existing single-hop path.

Spec artifacts: `specs/019-multihop-cypher-robustness/` (spec.md, plan.md, tasks.md, research.md, data-model.md, contracts/, quickstart.md, checklists/requirements.md).

---

## US2: Validator accepts variable-length, rejects garbage (P1)

**Motivation.** The pre-019 Cypher validator only recognised fixed-hop patterns. Any variable-length query the planner emitted (`[:REPORTS_TO*1..3]`) was flagged as an `unknown_rel_type` and rejected before it reached AKB, forcing the repair loop on every multi-hop turn. Observed in Marian's Lars Bloch trace: two repair attempts, 7 s added latency, planner eventually fell back to a single-hop query that could not answer the question.

**Change.**
- New `HopPattern` / `Chain` frozen dataclasses and a promoted `_SchemaIndex` (`NamedTuple` → `@dataclass(frozen=True)`) with a `chains: tuple[Chain, ...]` field, in `src/retrieval_agent/tools/definitions/graph/graph_search.py`.
- `_REL_PATTERN_RE` / `_REL_FULL_PATTERN_RE` extended to capture optional `*bounds` groups. The full-pattern regex now uses a right-node lookahead so chained patterns like `(a)-[:R]->(b)-[:R]->(c)` all match without alternating segments being skipped.
- New `_parse_hop_bounds(raw, *, cap)` helper: handles `None → (1,1)`, `"*"`, `"*n"`, `"*m..n"`, `"*..n"`, `"*m.."`, whitespace.
- New `_iter_hop_patterns(cypher, *, cap)` iterator — single-pass rel-type / direction / endpoint source for the validator.
- `_validate_cypher_against_schema` now accepts `max_hop_depth` and emits the precise violations declared in `contracts/variable-length-cypher-validation.md`: `unknown_rel_type` (with pattern snippet for variable-length), `inverted_bounds`, `missing_rel_type`, `hop_depth_exceeded` per-segment, `total_hops_exceeded` for fixed multi-hop chains summing over the cap.
- New `_emit_hop_cap_violations(...)` logs `graph_search_hop_cap_exceeded` once per distinct offending Cypher snippet.
- New module constant `_DEFAULT_MAX_HOP_DEPTH = 5` and `_resolve_max_hop_depth()` (env `RA_GRAPH_MAX_HOP_DEPTH`, min 1, WARN-once on invalid).

**Side effects.**
- Planner-emitted variable-length Cypher is now accepted by the validator when the `rel_type` is known and bounds fall within the cap. This eliminates the false-positive class that forced the repair loop on every multi-hop turn.
- No changes to existing single-hop Cypher validation (verified by the untouched pre-019 regression tests).

**Rollback.** Set `RA_GRAPH_MAX_HOP_DEPTH=1` to disable multi-hop entirely; validator falls back to single-hop-only behaviour (any `*bounds` pattern fails the hop-cap check). No code change required.

**Tests.**
- `TestResolveMaxHopDepth` (5 cases), `TestParseHopBounds` (7), `TestIterHopPatterns` (5), `TestVariableLengthValidation` (11 — full matrix from `contracts/variable-length-cypher-validation.md`), `TestHopCapEnforcement` (4), `TestMultiHopCorpus` (parameterised over `tests/unit/fixtures/multihop_cypher/valid_patterns.json` — 30 entries — and `invalid_patterns.json` — 30 entries).
- Zero false positives on the valid corpus; 100% true positives on the invalid corpus (`expected_violation_keyword` present in the emitted messages for every row).

---

## US3: Chain-aware schema rendering (P2)

**Motivation.** Even with US2 in, the planner still had to guess multi-hop chains from flat (node, rel) lines and often emitted `(Company)-[:WORKS_AT]->(Person)` (wrong direction) or invented chains that did not connect. Adding the pre-enumerated set of connectable chains to the schema context is a pure prompt-engineering lift that removes the guessing.

**Change.**
- New `_enumerate_chains(rel_endpoints, *, max_depth)` — BFS over known relationship endpoints with cycle prevention and deterministic ordering. Populates `_SchemaIndex.chains` inside `_build_schema_index`.
- `Chain` dataclass carries a `labels: tuple[str, ...]` field storing the full path so `_format_chain` can render intermediate nodes correctly (e.g. `(Person)-[:REPORTS_TO]->(Person)-[:WORKS_AT]->(Company)`).
- `_build_schema_context` now appends a `Connectable Chains (depth <= {cap}):` block with budget-aware truncation: when the rendered schema exceeds `_DEFAULT_SCHEMA_TEXT_BUDGET`, chains are dropped longest-first and a `[truncated: N chains omitted]` marker is appended. Warns once as `graph_schema_chain_block_truncated` when it fires.
- `_PLANNER_BASE_RULES` gains one "Multi-hop traversal" rule instructing the LLM to pick from the chain block and use `*m..n` for repeated same-type hops; never invent a chain not in the block.
- `_build_few_shot_examples` emits one synthesised multi-hop example when `chains` is non-empty.
- `SchemaReference` gains an optional `chain: list[tuple[str, str, str]] | None` field so the planner can self-declare entire chains. `_validate_references_against_schema` now emits a `chain_not_in_schema` violation when a declared chain is absent from `_SchemaIndex.chains`.

**Side effects.**
- Planner prompt grows by the rendered chain block (bounded by `_DEFAULT_SCHEMA_TEXT_BUDGET`). Schemas beyond the budget degrade gracefully; single-hop planner behaviour is byte-identical when the schema has no multi-label chains.

**Rollback.** Remove the Connectable Chains block by reverting `_build_schema_context`; planner falls back to flat schema output. No config toggle because the block is additive and budget-bounded.

**Tests.**
- `TestChainEnumeration` (5 cases), `TestFormatChain` (2), `TestSchemaContextChainBlock` (2), `TestFewShotMultiHop` (2), `TestChainReferenceValidation` (2). Every case uses a synthetic schema fixture — no live AKB required.

---

## US1: Reliable multi-hop answers + truncation envelope (P1, MVP)

**Motivation.** Even with US2 + US3, the tool envelope silently dropped truncation signals. Downstream evaluators could not distinguish "no match" from "200 matches, we showed you the first 100". This broke the grounded-answer judge on limit-bounded traversals.

**Change.**
- `_graph_search` in `create_graph_search_tool` refactored:
  - `schema_index`, `max_hop_depth`, `executed_cypher`, `final_rows`, `declared_chains`, `repair_attempted` initialised at entry so a `finally` block can always emit the envelope.
  - `chains` are passed to both `_build_schema_context` and `_build_few_shot_examples`.
  - `_validate_cypher_against_schema` calls consistently pass `max_hop_depth`.
  - `_emit_hop_cap_violations` fires after candidate validation.
  - `executed_cypher` is captured for both the initial plan and the single repair pass.
  - `_generate_cypher_query` accepts `max_hop_depth` and propagates it into the repair validator; repair prompt explicitly mentions the `Connectable Chains` block.
- New `_extract_executed_hop_metrics(cypher, *, cap) -> (hop_count_max, used_variable_length)` helper.
- New `_detect_truncation(response_payload, rows, requested_limit, executed_cypher) -> (truncated, reason)` helper implementing the two-source rule from `contracts/hop-depth-and-truncation-envelope.md` (AKB warnings take precedence over the row-limit signal).
- `graph_search_complete` structured log event now carries `mode`, `rows`, `executed_cypher` (first 200 chars), `hop_count_max`, `used_variable_length`, `truncated`, `truncation_reason`, `declared_chains` (first 8), `repair_attempted`, `limit`.

**Side effects.**
- Single-hop traversal envelope is unchanged (`hop_count_max=1`, `used_variable_length=false`, `truncated` only true when row count equals `limit`). Verified by `TestSingleHopRegression` path assertions embedded in the existing tool tests.
- Repair path now validates against the same cap as the initial plan; over-cap repair drafts are rejected before execution.

**Rollback.** The envelope extension is additive; downstream callers that only read `rows` and `mode` see no behaviour change. Setting `RA_GRAPH_MAX_HOP_DEPTH=1` effectively reverts to single-hop behaviour without touching the code.

**Tests.**
- `TestExtractExecutedHopMetrics` (4), `TestDetectTruncation` (7 — 4 original + 3 added for the tightened heuristic), `TestCompareBenchmarkGates` (2). Benchmark scripts `scripts/run_graph_multihop_benchmark.py` and `scripts/compare_benchmark.py` wired for the regression gates; live baseline/after capture deferred to a follow-up PR where the GKE corpus credentials are available.

---

## Post-probe follow-ups folded in

Targeted live probing surfaced two observable gaps in the initial 019 surface; both were addressed in the same PR because they change the same helper functions.

**Fuzzy-entity-probe hint is now narrated to the agent.** When `_entity_resolution_probe` contributes rows after the planner + repair both return empty, `_format_results` is called with `fuzzy_matched=True` and prepends a crisp, action-oriented note instructing the agent to offer "did you mean X?" alternatives rather than declaring the entity absent. Verified live: on the "Who works under Lars Block?" probe, the answer now surfaces `Lars Muusmann` and `Lars Mathias Bjunes` as candidates with a confirmation prompt; `grounding_score` rose to `1.0`, `confidence` to `high` (from `low`).

**Truncation heuristic no longer gates on Cypher shape.** `_detect_truncation` previously required an explicit `LIMIT n` clause *and* no `ORDER BY` before flagging `rows == requested_limit` as truncation. Both guards are removed — any `rows == requested_limit` after the AKB warning/metadata pass now returns `(True, "row_limit")`. This catches the "give me every employee record" case where AKB applies its default row cap but the Cypher itself carries no `LIMIT`. Accepting a rare exact-N false positive is strictly safer than missing truncation on full-recall requests.

Tests added: 3 new `TestDetectTruncation` cases (rows-equal-limit without explicit `LIMIT`, with `ORDER BY + LIMIT`, rows-below-limit returns `False`) and a new `TestFormatResultsFuzzyNote` class (3 cases: flag=false, flag=true, empty-results short-circuit).

---

## Review-cycle hardening (security / observability)

Addressed in response to the PR review. Each item is defense-in-depth over AKB's authoritative server-side guards; the happy path is unchanged.

**H1 — `_entity_resolution_probe` no longer string-interpolates unvalidated tokens.** Terms now pass a strict `[A-Za-z0-9\u00C0-\u024F\- ]{1,64}` whitelist (dropped rather than sanitized); property keys and node labels are accepted only if they match the bare-identifier shape, eliminating backtick / quote-variant / comment / semicolon breakout surfaces on the fuzzy-probe path. The probe also receives the schema's label set and scopes the `MATCH` clause accordingly, so the fallback path no longer issues a label-less full scan on large graphs (`M5`).

**M1 — `_is_read_only_cypher` is now token-aware.** Pre-flight gate strips block / line comments with an empty replacement (so `CRE/**/ATE` re-fuses into `CREATE`), strips string literals so benign keywords in search text don't false-trigger, rejects any `CALL` clause (including `CALL { … }` write subqueries, no implicit apoc allowlist), rejects semicolon-separated multi-statements, and matches forbidden keywords with word boundaries instead of substring. Added `USE` and `LOAD` to the keyword set.

**M3 — `_detect_truncation` gated on Cypher shape.** The `rows == requested_limit` fallback now fires only when the Cypher carries an explicit `LIMIT` clause AND contains no aggregation (`count`, `sum`, `collect`, percentile / stddev, …) or `EXISTS { … }` subquery. AKB warnings / `metadata.more_available` / `metadata.partial` still take precedence. Prevents `count(*)`-style queries, existence checks, and targeted single-entity lookups from being mis-reported as truncated.

**M4 — `_enumerate_chains` bounded.** Per-level frontier cap (`1000`) and total-chain cap (`5000`) prevent hub-and-spoke schemas from fanning out as O(rel_types ^ depth). A single `graph_schema_chain_enum_truncated` warning surfaces when the cap fires.

**M2 — Cypher string literals scrubbed before structured logging.** `_scrub_cypher_literals` replaces quoted contents with `'?'` before `neo4j_search_complete` / `neo4j_search_warnings` emit `query_executed`. Triage value (query shape, clause order, projection) is preserved; user-typed names and identifiers no longer reach log-aggregation tools. `debug_metadata=True` remains the default.

**L3 — Probe failure logs distinguish auth / upstream-5xx from empty match.** HTTP 401 / 403 / 5xx failures in `_entity_resolution_probe` are logged at `warning`; routine empty-result failures stay at `debug`.

**M7 — Adversarial Cypher corpus.** New `tests/unit/fixtures/multihop_cypher/malicious_patterns.json` with 10 bypass attempts (semicolon breakout, comment-split `CREATE` / `DELETE`, `CALL` subquery write, `EXISTS { … DELETE … }`, `apoc` procedure call, non-apoc procedure call, `LOAD CSV`, `REMOVE`, `USE system`) and a parametrised `TestAdversarialCypherBlocked` class asserting every entry is rejected with the expected keyword.

**Out of scope for this PR (tracked as follow-ups).**
- **H2 (`evaluation/online.py` `zip(..., strict=False)`):** merged to `main` via PR #21844; addressed in a follow-up PR to avoid widening the blast radius here.
- **M6 (PDF extraction daemon thread cannot be cancelled):** also on `main` via PR #21844; same rationale.
- **L1 (rename "repair loop" to "repair pass"):** cosmetic rename, queued for the next graph-search pass.
- **L2 (PDF-text prompt-cache position):** verified the branch sends PDF text in the user/turn message, not the cached system prefix; no change needed, note captured.

### Tests added for review-cycle hardening

- `TestAdversarialCypherBlocked` — 10 parametrised cases.
- `TestEntityResolutionProbe.test_drops_terms_containing_quote_and_backtick_breakout`.
- `TestEntityResolutionProbe.test_drops_property_names_with_unsafe_characters`.
- `TestEntityResolutionProbe.test_label_scope_restricts_match_to_schema_labels`.
- `TestDetectTruncation` updated: `test_rows_equal_limit_with_aggregation_is_not_truncation`, `test_rows_equal_limit_with_exists_subquery_is_not_truncation`, `test_rows_equal_limit_without_explicit_cypher_limit` (now asserts `(False, None)` to match the tightened gating).
- `TestChainEnumeration.test_hub_and_spoke_frontier_is_capped`.
- `test_http_client_neo4j.test_search_neo4j_scrubs_string_literals_before_logging`.

## Validation

- `ruff check` + `ruff format` on all touched files: clean.
- `uv run pre-commit run` on every touched file: clean (the 4 pre-existing `pyrefly` errors in `llm.py` and `server.py` are unchanged and live on `main`).
- `CHECKPOINTER__BACKEND=memory uv run pytest tests/unit/test_graph_search.py tests/unit/test_http_client_neo4j.py -q`: **209 passed** (188 pre-review + 21 review-cycle additions). Full `tests/unit/` suite: **1181 passed, 4 skipped**.
- Live smoke + 10-probe trace harness exercised on the rebuilt container; every observed behaviour matched the contracts (variable-length validator, chain rendering, hop-cap, truncation, repair, fuzzy probe).

## Environment knobs introduced

| Knob | Default | Effect |
|---|---|---|
| `RA_GRAPH_MAX_HOP_DEPTH` | `5` (min `1`) | Caps graph traversal depth inside the `graph_search` Cypher validator (applies to variable-length `*m..n` bounds and fixed-hop chain length). |

## Follow-ups not in this PR

- Live benchmark capture once GKE corpus credentials are plumbed into the CI runner (harness ready: `scripts/run_graph_multihop_benchmark.py` + `scripts/compare_benchmark.py`).
- Extending `neo4j_cypher_search` to surface the full AKB payload so `_detect_truncation` can read `warnings` / `metadata.more_available` instead of only the row-limit heuristic. Requires a contract change on `neo4j_cypher_search` — deliberately deferred to keep this PR backwards-compatible.
- Planner-side "chain hint" feedback: when a reference chain is rejected, reprompt with the allowed chains. Currently logged and surfaced in violations; prompt-level retry is a separate experiment.
