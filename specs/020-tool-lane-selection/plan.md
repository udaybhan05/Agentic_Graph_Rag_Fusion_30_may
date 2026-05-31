# Implementation Plan: Tool Lane Selection & Verification

**Branch**: `020-tool-lane-selection` | **Date**: 2026-04-20 | **Spec**: [spec.md](spec.md)
**Input**: Feature specification from `specs/020-tool-lane-selection/spec.md`

## Summary

The agent's system prompt already describes four lanes for tool selection (LLM-only, internal-only, hybrid, external-only) in `<conversational_grounding>` / `<parallel_tool_calling>` / `<ambiguity_handling>`. The failure mode is that intent classification is fused with tool selection in one LLM generation step, so on ambiguous queries the agent commits arbitrarily and every guardrail today is advisory and post-hoc. Spec 020 separates those two decisions with two coordinated changes:

1. **Extend the existing `conversational_gate` LLM call** (not add a node) to emit a structured lane classification alongside its existing `conversational | substantive` output. The gate receives live AKB vocabulary from `instance_metadata` as context — not as a keyword match list — so classification stays semantic and resilient to phrasing variations like "how is X perceived" or "market performance" (Stories 1-4, FR-001 / FR-002 / FR-004).
2. **Add a deterministic verifier at `tool_node`** that maps pending tool-call paradigms (INTERNAL_KB / WEB / UTILITY) and compares them to the declared lane. HYBRID mismatches short-circuit once with a correction checkpoint; all other lane mismatches emit advisory messages that the agent can override. The verifier auto-downgrades to advisory when the required paradigm is not in the turn's bound tool set (Story 1, FR-008 to FR-013).

Observability (FR-015) and the evaluation harness (FR-017, FR-018) shape the rollout — nothing enters enforced mode without shadow data proving paradigm-coverage lift and no regression on the existing conversational-gate surface. The feature is gated by a four-state operational flag (`disabled / shadow / guided / enforced`) per the existing config convention. Per-tenant scoping is not part of this codebase (clarification C-001) and is not introduced.

## Technical Context

**Language/Version**: Python 3.13+
**Primary Dependencies**: LangGraph 1.0+, LangChain Core, Instructor, LiteLLM 1.83+, Pydantic v2, structlog. No new runtime dependencies.
**Storage**: N/A (no schema migrations; classifier output is transient state on `RetrievalState`; observability attributes flow into the existing OpenInference / Phoenix span pipeline).
**Testing**: pytest unit suite under `tests/unit/` (extend `test_conversational_gate.py`, add `test_tool_node_verifier.py`, `test_instance_metadata_vocabulary.py`, `test_paradigm_mapping.py`; extend `test_finalize.py`); integration test under `tests/integration/`; extend `scripts/run_per_surface_eval.py` with a new `tool_lane` surface; new `tests/golden/datasets/tool_lane.yaml` (≥150 items, ≥60% real-trace provenance per FR-018; `cases:` top-level key to match existing per-surface dataset convention).
**Target Platform**: Linux container (GKE), macOS (dev).
**Project Type**: Single Python package (LangGraph agent) with downstream consumers (`glass-box-be`, `glass-box-fe`, `retrieval-agent-ui`). This feature is strictly internal to the retrieval-agent package; no external API, SSE contract, or AG-UI contract change.
**Performance Goals**: No added latency on substantive turns (same number of LLM calls — the gate's existing Haiku call carries the new lane output). p95 latency on LLM_ONLY turns drops ≥20% post-feature (fewer wasted tool rounds, per SC-009). Classification accuracy ≥0.9 on clean three lanes, ≥0.8 on HYBRID (SC-001).
**Constraints**: Zero new nodes in the LangGraph topology. Zero new runtime dependencies. Vocabulary cap fixed at 80 tokens (C-002, configurable via `GRAPH__TURN_INTENT__VOCABULARY_TOKEN_CAP`). HYBRID short-circuit capped at 1 per turn to prevent doom loops (FR-010). Verifier deterministic — no second LLM call.
**Scale/Scope**: Extensions to 7 existing files plus 5 new files (4 tests + 1 golden dataset); ~600 LOC net including tests. No new modules.

## Constitution Check

No project constitution has been ratified (`.specify/memory/constitution.md` is the unfilled template). Proceeding under the existing engineering conventions in `CLAUDE.md`, prior spec patterns (notably `017-lean-agent-architecture` and `019-multihop-cypher-robustness`), and the `.claude/rules/*.md` rule set.

Implicit gates the design satisfies:

| Convention | Compliance |
|---|---|
| Vertical Slice Architecture | All changes stay inside the graph + tool-registry vertical. No cross-slice churn into `api/routes/`, `evaluation/`, or `generation/` beyond adding a prompt block. |
| Schema-driven, not hardcoded | Lane classification uses live `instance_metadata` vocabulary as LLM context. No hardcoded keyword lists for entities, recency markers, or self-reference triggers. Vocabulary selection is deterministic (dedupe → rank → cluster → truncate). |
| Industry alignment | Single-loop agent preserved (docs/takeaways §9 takeaway #1). No new classifier node; the existing gate is extended. Verification is execution-based (paradigm check), not LLM-judge (takeaway #6). |
| No silent failures | Classifier timeout / malformed output falls through to existing prose (FR-007). Verifier auto-downgrades when required paradigm is not bound (FR-011). HYBRID short-circuit is bounded at 1 per turn (FR-010). |
| Observability-first | Every decision surfaces on the existing trace span with no new debug flag: predicted lane, observed paradigms, verifier action, confidence, evidence lists, recovery failure (FR-015, Story 5). |
| No em dashes in committed text | Followed throughout this plan and its downstream artifacts. |
| Backwards-compatible defaults | Default flag state is `disabled`; today's behaviour preserved. Rollout is explicit (Phase 1a shadow → 1b guided → 1c enforced). No external contract change. |
| Config convention | Flag in `configs/infra.yaml` with env-var override via `__` delimiter per `.claude/rules/config.md`. |

## Project Structure

### Documentation (this feature)

```text
specs/020-tool-lane-selection/
├── plan.md                       # This file
├── spec.md                       # Feature specification (authored)
├── research.md                   # Phase 0: decisions + alternatives
├── data-model.md                 # Phase 1: entities (TurnLane, ToolParadigm, VerifierDecision, LaneEvalItem, OperationalFlag)
├── quickstart.md                 # Phase 1: per-story validation runbook
├── contracts/
│   ├── classifier-output-schema.md
│   ├── verifier-behaviour.md
│   └── observability-attributes.md
└── tasks.md                      # Phase 2 output (NOT created by /speckit.plan)
```

### Source Code (repository root)

```text
src/retrieval_agent/
├── core/
│   └── instance_metadata.py              # + get_entity_vocabulary() helper, ≤cap selection policy
├── graph/
│   ├── state.py                          # + turn_intent: TurnIntent field on RetrievalState
│   └── nodes/
│       ├── conversational_gate.py        # Extended: ConversationalGateResult with lane fields,
│       │                                 #   prompt block with lane definitions + vocabulary context,
│       │                                 #   _build_turn_intent_hint(result) helper
│       ├── agent.py                      # + <turn_intent> block injected at the START of the dynamic suffix
│       │                                 #   (prepended to the {tool_guide} placeholder concatenation
│       │                                 #   at _build_system_prompt line 1182-1184, NOT above
│       │                                 #   <tool_policy> which is inside the cached static prefix)
│       ├── tool_node.py                  # + _verify_lane_alignment(pending_calls, state) helper
│       │                                 #   + short-circuit on HYBRID mismatch + advisory emit
│       └── finalize.py                   # + span attributes: turn.lane_predicted/_observed/_verifier_action/
│                                         #   _classifier_confidence/_internal_entity_evidence/_external_signal_evidence/
│                                         #   _hybrid_recovery_failed
└── tools/registry/
    └── models.py                         # + paradigm property on ToolMetadata (derived from category)

configs/
└── infra.yaml                            # + graph.turn_intent.{enabled,flag_state,vocabulary_token_cap,
                                          #   short_circuit_confidence_floor}

tests/
├── graph/nodes/
│   ├── test_conversational_gate.py       # Extended: lane-extraction cases, timeout/malformed-output paths
│   └── test_tool_node_verifier.py        # New: paradigm-to-lane matrix, auto-downgrade, doom-loop cap
├── core/
│   └── test_instance_metadata_vocabulary.py  # New: selection-policy unit tests (dedupe/rank/cluster/truncate)
└── golden/
    └── tool_lane.yaml                    # New: ≥150 labelled queries, ≥60% real-trace provenance

scripts/
└── run_per_surface_eval.py               # Extended: --surface tool_lane implementation
```

**Structure Decision**: No new modules. Every extension point already exists — `conversational_gate.py` owns the gate LLM call, `tool_node.py` owns tool-call execution (natural home for the verifier), `finalize.py` owns span attribute emission, `instance_metadata.py` owns AKB metadata. The classifier node extension is a three-field schema change plus a one-block prompt extension; the verifier is a deterministic function added next to `tool_node.ainvoke`. Keeping all of this inside the existing files makes the diff reviewable and preserves the single-loop graph topology that the industry takeaways (§9) and spec 017 converged on.

## Phase 0: Research Topics

See [research.md](research.md). Key decisions to surface explicitly:

- **Gate extension vs. new node vs. inline declare_intent tool** — chosen: gate extension. Alternatives rejected with reasons.
- **Haiku vs. Sonnet for the classifier** — chosen: stay with the existing `gate_model` (Haiku 4.5).
- **Short-circuit vs. hard-block vs. LLM recovery** — chosen: deterministic short-circuit with one recovery round.
- **Vocabulary selection policy** — chosen: dedupe → rank by Phoenix usage frequency → cluster near-duplicates → truncate to cap.
- **Plan-B activation trigger** — chosen: HYBRID category accuracy ≤0.80 for two consecutive weeks after prompt tuning (C-007).
- **Per-tenant scoping** — rejected: not part of the codebase (C-001).

## Phase 1: Design Artifacts

- [data-model.md](data-model.md) — entity definitions, state-field shape, validation rules.
- [quickstart.md](quickstart.md) — how to validate each user story end-to-end in the three rollout phases.
- [contracts/classifier-output-schema.md](contracts/classifier-output-schema.md) — the extended `ConversationalGateResult` schema and invariants.
- [contracts/verifier-behaviour.md](contracts/verifier-behaviour.md) — the complete lane × paradigm decision matrix and the reflective-message shape emitted on short-circuit.
- [contracts/observability-attributes.md](contracts/observability-attributes.md) — Phoenix span attribute definitions for Story 5.

## Phase 2: Tasks

See [tasks.md](tasks.md) — authored separately per Spec Kit workflow, not generated by `/speckit.plan`.

## Complexity Tracking

No constitution violations to justify. The plan deliberately avoids complexity the previous drafts considered and rejected:

| Rejected alternative | Why needed in theory | Why simpler approach suffices |
|---|---|---|
| New `turn_intent` classifier node | Cleaner SOC; easier to audit in isolation | Industry trend (docs/takeaways §9) is single-loop; adding a node costs 1-3s latency per substantive turn for a gain the gate extension already captures at same-call cost. |
| Inline `declare_intent` zero-cost tool (Plan-B) | Purest inline reflection; uses Sonnet reasoning | Relies on prompt discipline the agent may not honour; the `think.py` tool docstring at [src/retrieval_agent/tools/definitions/utility/think.py:16](../../src/retrieval_agent/tools/definitions/utility/think.py#L16) explicitly warns against per-round ritual calls for exactly this reason. Reserved for C-007 activation if gate extension plateaus. |
| Hard-block tool calls that violate the lane | Stronger enforcement | Traps the agent on classifier errors; breaks LLM_ONLY on correct over-rides. Short-circuit with reflect correction is bounded and reversible. |
| Per-tenant flag surface | Safer rollout on multi-customer deployments | Codebase is single-process-per-deployment (C-001). A global flag with per-AKB-instance vocabulary keying is sufficient. |
| Keyword lists for recency / self-reference / entity signals | Deterministic, no classifier drift | Keyword lists only cover what the author imagined; everything else is a silent miss. Semantic classification with live vocabulary is robust for free (rejected explicitly by directive). |
