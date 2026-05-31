# Implementation Plan: Multi-Hop Graph Query Robustness

**Branch**: `feat/019-graph-query-debug-and-limits` | **Date**: 2026-04-20 | **Spec**: [spec.md](spec.md)
**Input**: Feature specification from `specs/019-multihop-cypher-robustness/spec.md`

## Summary

The graph tool's schema-grounding validator (shipped in this same branch as commit `1f4dcd9`) works at single-hop granularity: it checks labels, relationship types, properties, and single `(a:A)-[:R]->(b:B)` direction/endpoint pairs. Spec 019 extends that groundwork in three coordinated directions:

1. **Multi-hop planner robustness** — teach the planner (system prompt + few-shot examples) that multi-hop questions map to multi-hop Cypher, encourage variable-length patterns, enforce an explicit hop cap, and surface truncation in the response envelope so downstream nodes know when to rephrase instead of trusting a short list. (Stories 1, plus FR-008, FR-009, FR-011.)
2. **Variable-length validator** — extend `_SchemaIndex` usage and the Cypher regex pack so variable-length relationship patterns (`[:REL*1..3]`, `[:REL*..5]`, `[:REL*]`), intermediate untyped wildcards, and optional patterns are parsed as first-class and validated correctly. (Story 2, FR-004, FR-005.)
3. **Chain-aware schema rendering** — enrich the planner's schema view with a derived set of connectable entity chains, so the LLM can quote back a valid path rather than guess. (Story 3, FR-006.)

Each story is independently testable on the existing offline prompt-eval harness and the existing `test_graph_search.py` suite. The implementation stays inside `src/retrieval_agent/tools/definitions/graph/graph_search.py` and its tests — no cross-service changes, no new libraries, no new config surface beyond one optional `RA_GRAPH_MAX_HOP_DEPTH` env override.

## Technical Context

**Language/Version**: Python 3.13+
**Primary Dependencies**: LangGraph 1.0+, LangChain Core, LiteLLM 1.83.8 (pinned), Pydantic v2, structlog. No new runtime deps.
**Storage**: N/A (graph queries go to AKB's `/api/v1/retrieval/graph-search`; no schema migrations; no checkpointer state shape changes)
**Testing**: pytest unit suite (extend `tests/unit/test_graph_search.py`), existing golden set, offline prompt-eval harness for SC-001/SC-002/SC-005, plus a new small corpus of ~30 valid and ~30 invalid multi-hop patterns for SC-003
**Target Platform**: Linux container (GKE), macOS (dev)
**Project Type**: Single Python package (LangGraph agent) with downstream consumers (`glass-box-be`, `glass-box-fe`, `retrieval-agent-ui`). This feature is strictly internal to the retrieval-agent package; no external API or SSE contract change.
**Performance Goals**: Median multi-hop latency reduction ≥ 20 % (SC-005), driven by fewer repair-loop iterations and fewer wasted tool calls. No regression on single-hop (SC-004).
**Constraints**: No AKB-side changes, no new infrastructure, no library bumps. Hop cap must be configurable via env without a code change (FR-008). All new behaviour must be covered by unit tests on the same branch that introduces it.
**Scale/Scope**: ~4 modified/added symbols in `graph_search.py` (regex pack extension, chain-index builder, hop-depth enforcement, schema rendering change); ~6 new test classes in `test_graph_search.py`; no new modules, no new config files, no env-variable explosion.

## Constitution Check

No project constitution has been ratified (`.specify/memory/constitution.md` is the unfilled template). Proceeding under the existing engineering conventions in `CLAUDE.md`, prior spec patterns (notably `014-graph-latency-quality-optimization` and `018-dev-triage-fixes`), and the workspace `pre-push-quality-gate` rule.

Implicit gates the design satisfies:

| Convention | Compliance |
|---|---|
| Vertical Slice Architecture | All changes stay inside the graph tool vertical (`tools/definitions/graph/graph_search.py` and its tests). No cross-slice import churn. |
| Schema-driven, not hardcoded | Chain enumeration, hop-depth rendering, and variable-length validation all derive from the live `graph_schema` dict. No hardcoded labels, properties, or relationship types. |
| No silent failures | Row truncation is surfaced in the response envelope (FR-009); hop-depth overruns are explicitly refused with a repair hint rather than truncated silently. |
| Observability-first | Every new structural decision (hop count, variable-length usage, declared chain, truncation) is added to the existing `graph_search_complete` / `cypher_generation` structured log events (FR-011). |
| No em dashes in committed text | Followed throughout this plan and its downstream artifacts. |
| Backwards-compatible defaults | Single-hop code paths unchanged; multi-hop guidance activates only when the planner opts into a multi-hop pattern. Feature is not gated by a flag because no existing contract changes. |

## Project Structure

### Documentation (this feature)

```text
specs/019-multihop-cypher-robustness/
├── plan.md                       # This file
├── spec.md                       # Feature specification (already authored)
├── research.md                   # Phase 0: decisions + alternatives (Phase 0 output)
├── data-model.md                 # Phase 1: entities (Chain, HopPattern, RenderedSchema), validation rules
├── quickstart.md                 # Phase 1: per-story validation runbook
├── contracts/
│   ├── variable-length-cypher-validation.md
│   ├── entity-chain-schema-rendering.md
│   └── hop-depth-and-truncation-envelope.md
├── checklists/
│   └── requirements.md           # (already authored by /speckit.specify)
└── tasks.md                      # Phase 2 output (NOT created by /speckit.plan)
```

### Source Code (repository root)

```text
src/retrieval_agent/tools/definitions/graph/
└── graph_search.py               # Extended: regex pack, _SchemaIndex, _build_schema_index,
                                  # _validate_cypher_against_schema, _build_schema_context,
                                  # _build_few_shot_examples, _PLANNER_BASE_RULES,
                                  # create_graph_search_tool response envelope.

tests/unit/
└── test_graph_search.py          # Extended: 3 new test classes covering variable-length
                                  # patterns, chain enumeration, hop-depth cap + truncation.
```

**Structure Decision**: No new modules. The existing `graph_search.py` already holds every extension point we need (`_SchemaIndex`, `_build_schema_index`, `_validate_cypher_against_schema`, `_build_schema_context`, `_build_few_shot_examples`, `_PLANNER_BASE_RULES`, and the tool response assembly). Keeping the work in one file makes the commit diff reviewable and avoids premature abstraction; if any piece grows past ~200 LOC it becomes a candidate for a sibling module in a follow-up refactor.

## Phase 0: Research Topics

Resolved research items are captured in `research.md`:

- **R1 — Variable-length relationship grammar in Neo4j**: which syntactic forms are in scope (`*`, `*n`, `*..n`, `*m..n`, `*m..`) and how each must be parsed by the validator; whether AKB's read-only gate already rejects anything we should skip.
- **R2 — Hop-depth enforcement mechanism**: whether to enforce the cap server-side (reject at validator before execution) or in-prompt (instruct the LLM never to exceed `N`). Decision: enforce in the validator as the source of truth; prompt only advises.
- **R3 — Chain enumeration strategy**: compute connectable chains up to depth `d` eagerly (once per agent turn) vs lazily (on demand per question). Decision: eager, because the schema is stable within a turn and the enumeration is bounded by `|labels| * |rel_endpoints|^d`.
- **R4 — Truncation signal**: where to surface "results truncated" — AKB response warnings, a new envelope field on the tool output, or inline in the retrieval documents. Decision: new dedicated field on the tool output envelope, with a mirror in the structured log so downstream nodes (judge, finalize) can key on it without parsing retrieved content.
- **R5 — Benchmark corpus sourcing**: where the ~30/30 valid/invalid multi-hop queries for SC-003 come from and how they stay in sync with schema drift. Decision: hand-curated seed set committed under `tests/unit/fixtures/multihop_cypher/`, with a tiny generator that reshapes them against the current schema index so drift fails loudly.

## Phase 1: Design & Contracts

**Data model** (`data-model.md`) captures:

- `HopPattern` — a single parsed segment of a Cypher traversal. Attributes: `rel_type`, `direction`, `min_hops`, `max_hops`, `is_variable_length`. Derived from `_REL_FULL_PATTERN_RE` plus the new variable-length extension.
- `Chain` — an ordered list of `HopPattern`s starting and ending at known labels, with a computed `total_min_hops` and `total_max_hops`. The set of *valid* chains is derived from `_SchemaIndex.rel_endpoints` by BFS up to `RA_GRAPH_MAX_HOP_DEPTH` (default 5).
- `RenderedSchema` — the existing flat schema text, now extended with a `## Connectable Chains` section listing up to `N` representative chains per length. Budget-aware: integrates with `_DEFAULT_SCHEMA_TEXT_BUDGET`, degrades by dropping longer chains first rather than mid-chain.
- `CypherExecutionEnvelope` — the tool's output dict (today has `rows`, `metadata`, `references_used`). Adds: `hop_count_max`, `used_variable_length`, `truncated`, `truncation_reason`. Backwards-compatible (all new fields have defaults).

**Contracts** (`contracts/*.md`) capture:

- `variable-length-cypher-validation.md` — the exact regex additions, the new `HopPattern` parse output, the invariants the validator guarantees (no false positive on any syntactically-valid variable-length query against a valid rel_type; precise violation message on any unknown rel_type inside a variable-length pattern), and the test matrix for FR-004 / FR-005 / SC-003.
- `entity-chain-schema-rendering.md` — the BFS-based chain enumeration algorithm, the output format embedded in the planner system prompt, the budget-aware degradation rule, and the invariant that chain enumeration never references a label or rel_type not already in the flat schema.
- `hop-depth-and-truncation-envelope.md` — the `RA_GRAPH_MAX_HOP_DEPTH` env contract (default 5, must be positive), the validator's rejection message when the cap is exceeded, the new envelope fields, and the structured-log fields that mirror them.

**Quickstart** (`quickstart.md`) provides a per-story validation runbook:

- Story 1: run the multi-hop corpus through the tool offline; verify first-attempt success rate and repair-loop rate against the baseline.
- Story 2: run the 30 valid + 30 invalid multi-hop Cypher snippets through `_validate_cypher_against_schema`; verify zero false positives and 100 % true positives.
- Story 3: assert the schema block fed to the planner contains the `Connectable Chains` section, and verify `CypherPlan.references_used` declares chains that map 1:1 to rendered chains.

**Agent context update**: run `.specify/scripts/bash/update-agent-context.sh cursor-agent` after Phase 1 closes to refresh `CLAUDE.md` with the new `RA_GRAPH_MAX_HOP_DEPTH` knob and the new envelope fields.

## Phase 2: Task Generation (NOT created by /speckit.plan)

Phase 2 (`tasks.md`) will follow the standard three-swim-lane structure:

- **Swim 1 — Validator extension**: regex pack additions, `HopPattern` model, variable-length parse tests (FR-004, FR-005, SC-003).
- **Swim 2 — Schema rendering**: chain BFS, schema context integration, budget-aware degradation, prompt wiring (FR-006).
- **Swim 3 — Hop cap + envelope**: `RA_GRAPH_MAX_HOP_DEPTH` env knob, validator gate, new envelope fields, structured log mirrors, single-hop regression guardrail (FR-008, FR-009, FR-010, FR-011, SC-004).

The three swims can proceed in parallel once Phase 1 contracts are frozen; the only inter-swim dependency is that Swim 2 needs the `HopPattern` model from Swim 1 before it can render variable-length chains in the schema block.

## Complexity Tracking

No constitution violations require justification. One non-obvious choice worth flagging:

| Decision | Why Needed | Simpler Alternative Rejected Because |
|---|---|---|
| Eager chain enumeration up to depth 5 | Chain-aware rendering (Story 3) needs a deterministic chain list at prompt-build time; doing it lazily would require the LLM to pre-commit to a length before we know what's connectable. | Lazy on-demand enumeration tested in a spike but required an extra LLM turn; net slower per multi-hop question and violated SC-005. |
