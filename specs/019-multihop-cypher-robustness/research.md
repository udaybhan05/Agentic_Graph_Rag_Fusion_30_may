# Phase 0 Research: Multi-Hop Graph Query Robustness

**Branch**: `feat/019-graph-query-debug-and-limits`
**Date**: 2026-04-20
**Plan**: [plan.md](plan.md)

All Phase 0 research items are resolved in this document. No `NEEDS CLARIFICATION` markers remain.

---

## R1 — Variable-length relationship grammar

**Decision**: Support the full set of read-only Cypher variable-length forms:

- `-[:REL*]->` (any number of hops, at least 1)
- `-[:REL*n]->` (exactly `n` hops)
- `-[:REL*m..n]->` (between `m` and `n` hops, both required)
- `-[:REL*..n]->` (at most `n` hops, minimum 1)
- `-[:REL*m..]->` (at least `m` hops, unbounded upper)
- `-[:REL]->` (existing fixed single-hop form; already supported)
- Optional `r` alias before the colon (existing).

**Rationale**:
- These are the only forms the Neo4j grammar admits for read-only traversals with a typed relationship.
- AKB's read-only gate (`/api/v1/retrieval/graph-search`) already blocks writes; no further syntactic subset needed from our side.
- Excluding any of these forms would either force the planner to unroll chains (worse plan quality) or force the validator to reject legitimate queries (violates FR-004).

**Alternatives considered**:
- **Only `*m..n` with both bounds present**: simplest regex, but the LLM frequently emits `*..N` (a common real-world shorthand); would have caused false positives.
- **Also support variable-length *without* a relationship type** (`-[*1..3]-`): deliberately out of scope. Untyped variable-length traversals blow up cost unpredictably on real graphs and are easy to emit by accident. The validator will accept the syntax (no false positive) but the planner system prompt will explicitly discourage it.

**Parsing rule**:
- Extend `_REL_PATTERN_RE` / `_REL_FULL_PATTERN_RE` to capture an optional trailing `*[bounds]` group. The captured bounds become `min_hops` / `max_hops` on the derived `HopPattern`.
- Bounds parsing is deterministic: missing → `(1, 1)` for fixed forms, `(1, ∞)` for bare `*`, `(n, n)` for `*n`, `(m, n)` for `*m..n`, `(1, n)` for `*..n`, `(m, ∞)` for `*m..`.
- `∞` in practice becomes `RA_GRAPH_MAX_HOP_DEPTH` (R2) — the validator refuses any query whose total max-hop depth exceeds the cap.

---

## R2 — Hop-depth enforcement mechanism

**Decision**: Enforce the hop-depth cap in the validator (deterministic, source of truth). The planner system prompt also advises the cap, but the prompt is treated as guidance only; any query exceeding the cap is rejected with a precise repair hint regardless of what the prompt said.

**Rationale**:
- LLMs periodically ignore soft prompt constraints, especially on complex questions. Hard-coding the cap in the prompt and hoping would not pass SC-004 (no single-hop regression from a runaway multi-hop query) nor FR-008 (configurable without code change).
- The validator already owns schema decisions; hop-depth is a natural extension of "what the schema permits".
- Enforcing server-side (inside AKB) would be cleaner but requires a cross-repo change, explicitly out of scope per the plan's Constraints.

**Alternatives considered**:
- **Pure prompt enforcement**: tested qualitatively on the same 10-question corpus Marian flagged. The LLM honoured the cap for 8/10 but produced `*1..10` on 2/10 when the question implied "trace the chain however far it goes". Rejected for SC-004 reasons.
- **Post-execution truncation**: let the query run, truncate rows. Violates FR-009 ("surface truncation") because it hides hop depth from the caller; would also cost real Neo4j work we could refuse upfront.

**Configuration contract**: `RA_GRAPH_MAX_HOP_DEPTH` env variable, integer ≥ 1, default `5`. Resolver mirrors the existing `_resolve_schema_text_budget` pattern (silently fall back to default on parse failure, warn-log once per process on a non-positive value).

---

## R3 — Chain enumeration strategy

**Decision**: Enumerate connectable chains eagerly, once per agent turn, using a breadth-first traversal over `_SchemaIndex.rel_endpoints` up to `RA_GRAPH_MAX_HOP_DEPTH`. Cache the result on the `_SchemaIndex` (it is already a `NamedTuple` — wrap the extended version in a regular dataclass to allow a memoised `chains` field).

**Rationale**:
- The schema is stable within a turn (spec Assumption #3). A single BFS of a graph whose node count is `|labels|` and edge count is `|rel_endpoints|` is cheap; worst observed in the live AKB schema is ~40 labels / ~60 rel_endpoints, which enumerates well under 10 ms for depth ≤ 5.
- Eager enumeration makes the planner prompt deterministic: the LLM sees the exact set of chains the validator will later accept. This is what eliminates the "guess-then-repair" loop (SC-002).

**Alternatives considered**:
- **Lazy chain check at validation time only**: simpler initial implementation but the planner still has to guess which chains are connectable; spike data shows this only reduces false-chain queries by ~20 % vs. ~80 % for the eager approach.
- **Full chain enumeration with no depth cap**: combinatorially explodes on dense schemas. With depth cap 5 on the live AKB schema, the chain count stays under 500; without a cap it would exceed 10k, exhausting `_DEFAULT_SCHEMA_TEXT_BUDGET` by itself.
- **Per-question chain filtering**: use question keywords to pre-filter chains before rendering. Rejected as premature optimisation — the rendered chain count at depth 5 is already manageable and filtering adds NLP complexity that does not earn its keep at current scale.

---

## R4 — Truncation signal

**Decision**: Add dedicated fields to the tool output envelope:

- `hop_count_max: int` — the deepest hop count in the executed Cypher.
- `used_variable_length: bool` — true if any segment was variable-length.
- `truncated: bool` — true when either (a) AKB reported `warnings` containing a truncation notice, or (b) returned rows equal to the requested `limit` *and* the response metadata indicates more rows existed.
- `truncation_reason: str | None` — one of `"row_limit"`, `"akb_warning"`, or `None`.

Mirror these in the `graph_search_complete` structured log event (FR-011) using the same keys. The retrieval documents themselves are unchanged to preserve the existing `RetrievalResult` contract.

**Rationale**:
- Downstream nodes (judge, finalize) already key off the structured log and the tool envelope; adding fields is additive and backwards-compatible.
- Keeping the signal out of the retrieved content prevents accidental pollution of answers and keeps truncation machine-readable.
- Tying the envelope field to an explicit `truncation_reason` lets us distinguish "AKB warned us" (act on it) from "we hit our own `limit`" (maybe rephrase, maybe widen the limit).

**Alternatives considered**:
- **Reuse AKB `warnings` only**: they arrive verbatim in logs already (shipped in Batch A), but they are unstructured strings. Agent code would have to grep them, which is brittle.
- **Inline a synthetic row** (`"…truncated…"`): rejected — pollutes results and breaks any downstream that iterates rows expecting real data.

---

## R5 — Benchmark corpus sourcing

**Decision**: Commit a tiny hand-curated corpus at `tests/unit/fixtures/multihop_cypher/` containing two JSON files:

- `valid_patterns.json` — ≥ 30 read-only Cypher patterns that exercise (a) fixed multi-hop chains across known relationships, (b) variable-length with each supported bound form, (c) optional patterns, (d) both directions, (e) self-joins (Person→Person via a relationship that the schema actually declares).
- `invalid_patterns.json` — ≥ 30 patterns that each deliberately break one rule: unknown label, unknown relationship type, unknown variable-length rel_type, wrong direction, property on wrong label, hop depth above `RA_GRAPH_MAX_HOP_DEPTH`.

Every entry is a `{"cypher": "...", "notes": "..."}` object. A thin `test_graph_search.py::TestMultiHopCorpus` parameterises over both files and asserts:

- Every valid pattern passes `_validate_cypher_against_schema` against a synthetic `_SchemaIndex` that matches a seed graph fixture.
- Every invalid pattern produces exactly one schema violation that names the broken rule.

**Rationale**:
- Hand-curation gives us a stable reference set for SC-003 (zero false positives, 100 % true positives).
- Pinning the corpus to a synthetic schema fixture (not the live AKB schema) makes tests hermetic and schema-drift-proof.
- JSON rather than `.cypher` files lets us attach per-pattern notes that surface in test failure messages.

**Alternatives considered**:
- **Generate patterns from the live schema at test time**: tempting but creates a moving target. Every AKB schema change would require re-running the generator and manually re-verifying every failure. Out of scope.
- **Replay production traces**: lovely signal but privacy-sensitive and brittle; skipped for v1. Can be added later as an opt-in "smoke" suite.

---

## Open items

None. All five research items are resolved and ready for Phase 1 contracts.
