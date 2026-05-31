# Phase 0 Research: Tool Lane Selection & Verification

**Spec**: [spec.md](spec.md) | **Plan**: [plan.md](plan.md) | **Date**: 2026-04-20

This document records the decisions that shape the implementation, the alternatives considered, and why each was accepted or rejected. Every decision references the acceptance evidence in this repository (file paths, prior specs) or in `docs/takeaways/AI agent architecture patterns.md` (cited as `takeaways §N`).

---

## R-001 — Intent classification placement

**Decision**: Extend the existing `conversational_gate` LLM call with a lane field in its structured output. Do not add a new node, do not force the agent to emit lane inline.

**Alternatives considered**:

1. **New `turn_intent` classifier node** between the gate and the agent. Pros: clean separation of concerns; easy to audit; could use a different model. Cons: adds a serial LLM call of ~400ms per substantive turn (takeaways §6 cites 1–3s per extra agent call); changes graph topology; duplicates the gate's history/vocabulary inputs.
2. **Inline `declare_intent` zero-cost tool.** Agent emits `declare_intent(lane, rationale)` in parallel with its first real tool batch. Pros: uses full Sonnet reasoning; no extra call. Cons: depends on prompt discipline the agent may break; conflicts with the existing `<output_discipline>` block at [agent.py:101-110](../../../src/retrieval_agent/graph/nodes/agent.py#L101-L110); the existing `think` tool's docstring at [src/retrieval_agent/tools/definitions/utility/think.py:16](../../../src/retrieval_agent/tools/definitions/utility/think.py#L16) explicitly warns against per-round ritual zero-cost tool calls for this reason.
3. **Gate extension** (chosen). Pros: zero added LLM calls; single source of truth for turn-entry classification; reuses the history and vocabulary the gate already has in context; failure path already implemented (exception handler at [conversational_gate.py:222-231](../../../src/retrieval_agent/graph/nodes/conversational_gate.py#L222-L231) routes to agent with `lane=None`). Cons: couples two classification concerns in one call; slight prompt-length increase.

**Why chosen**: Option 3 is the only alternative that adds zero latency and zero nodes while being robust on failure. It preserves the industry-dominant single-loop agent pattern documented in takeaways §9. Option 2 remains available as Plan-B (see R-007).

---

## R-002 — Classifier model

**Decision**: Use the existing `gate_model` (currently `vertex_ai/claude-haiku-4-5` per [configs/generation.yaml:64](../../../configs/generation.yaml#L64)).

**Alternatives considered**:

1. Dedicated `turn_intent_model` slot in `configs/generation.yaml`. Would allow the classifier to use a different model from the gate.
2. Upgrade the gate to Sonnet for both tasks. Stronger reasoning; significantly higher latency and cost per turn.
3. Stay on Haiku (chosen).

**Why chosen**: The existing gate's accuracy on the conversational / substantive split is acceptable; there's no evidence Haiku cannot handle a structured lane classification over a small labelled taxonomy with live vocabulary as context. Upgrading preemptively is premature optimisation. Adding a separate model slot creates a maintenance surface without proven need. If shadow-mode data shows Haiku plateaus on HYBRID, C-007 triggers Plan-B, not a model upgrade.

---

## R-003 — Enforcement mechanism

**Decision**: Deterministic verifier in `tool_node` that compares pending-call paradigms to the declared lane; short-circuit only on HYBRID mismatch with a reflect checkpoint; advisory on all other mismatches; auto-downgrade to advisory when the required paradigm is not bound.

**Alternatives considered**:

1. **No enforcement** — hint only, rely on the agent. Cons: this is today's behaviour, which is the baseline we are trying to move off.
2. **Hard block** — refuse to execute non-compliant tool calls. Cons: traps the agent on classifier errors (e.g. classifier says EXTERNAL but agent correctly recognised KB has the answer); breaks LLM_ONLY on legitimate over-rides.
3. **Force `tool_choice="required"`** on the model binding. Cons: breaks the LLM_ONLY and control-signal paths (greetings, follow-ups); takeaways §9 warns against this pattern.
4. **LLM-judge recovery loop.** Cons: adds a second LLM call per mismatch; takeaways §6 cites verification-through-execution as industry-standard over LLM-judge.
5. **Selective short-circuit** (chosen). HYBRID mismatch is structurally damaging (user gets a one-sided answer to a question that explicitly wants both); other lanes are defensible to override. Short-circuit uses one recovery round from the existing budget — bounded, reversible, and mimics the existing duplicate-tool warning pattern in [reflect.py:218-238](../../../src/retrieval_agent/graph/nodes/reflect.py#L218-L238).

**Why chosen**: Option 5 is the minimum enforcement that fixes the primary failure mode without introducing doom loops or trapping correct edge cases. The doom-loop cap in FR-010 is explicitly to prevent the classifier from winning an argument it shouldn't win.

---

## R-004 — Vocabulary selection policy for the classifier prompt

**Decision**: Deterministic selection — (a) deduplicate across `get_categories / get_graph_labels / get_vector_categories / get_sql_table_names`, (b) rank by Phoenix-derived tool-call usage frequency from the last 30 days, (c) cluster obvious near-duplicates ("contracts" / "contract" → "contracts"), (d) truncate to 80 tokens. Bounded and tunable via `GRAPH__TURN_INTENT__VOCABULARY_TOKEN_CAP`.

**Alternatives considered**:

1. **Send the entire vocabulary.** Cons: pushes the Haiku prompt past its efficient-reasoning window on tenants with hundreds of categories; risks silently degrading the gate's existing conversational classification (FR-019 acceptance criterion for Phase 1b).
2. **Summarise / cluster via LLM.** Cons: adds another LLM call at startup; harder to audit; drift risk.
3. **Hand-curate per-deployment.** Cons: fragile; requires ops involvement for every AKB schema change; violates the "schema-driven, not hardcoded" convention.
4. **Deterministic selection** (chosen). Pros: repeatable; cheap; tunable; leverages existing Phoenix data for ranking.

**Why chosen**: The selection is a startup-time pure function; it can be unit-tested deterministically; it respects the existing config convention (single env-var override); and it degrades gracefully on cold-start tenants with no Phoenix history (falls back to alphabetical or insertion order until the first 30 days accumulate).

---

## R-005 — Paradigm mapping

**Decision**: Exactly three paradigms — INTERNAL_KB, WEB, UTILITY — declared as a single-value property on every registered tool's metadata. Tools that genuinely span paradigms must be split.

**Alternatives considered**:

1. **Multi-paradigm membership.** Cons: verifier logic becomes set intersection / union rather than scalar comparison; ambiguity creeps into the lane model; diagnostics become fuzzy.
2. **Finer-grained paradigms** (e.g. separate VECTOR / SQL / GRAPH for internal). Cons: the spec's four lanes don't distinguish within-internal paradigms; the prompt's `<parallel_tool_calling>` block at [agent.py:219-249](../../../src/retrieval_agent/graph/nodes/agent.py#L219-L249) already handles the intra-internal fan-out. Phase 2 territory.
3. **Coarse three paradigms** (chosen).

**Why chosen**: Three paradigms is the minimum vocabulary that matches the four-lane model. UTILITY is a pragmatic bucket for non-evidence tools (mermaid, date_time, currency_converter, summarize, request_clarification, analyze_and_plan, think) — they should neither count toward lane observation nor be the target of short-circuit requirements.

---

## R-006 — Rollout gating

**Decision**: Four-state operational flag `disabled | shadow | guided | enforced`, graduated with ≥5 days per state in production and an explicit Phoenix drift review before advancing. Gated by acceptance criteria:

| Transition | Criterion |
|---|---|
| disabled → shadow | Code merged; eval dataset (FR-018) and conversational-gate regression test (FR-019) green in CI |
| shadow → guided | ≥5 days of shadow data; classifier accuracy meets SC-001 targets on real traces |
| guided → enforced | ≥5 days of guided data; paradigm-coverage lift on HYBRID is statistically significant (SC-002); UNDETERMINED rate ≤15% (SC-007); no regression on conversational-gate surface (SC-010) |
| any → disabled | Operational rollback; no state transition required |

**Alternatives considered**:

1. **Single boolean flag.** Cons: conflates logging, hinting, and enforcement into one on/off switch; no way to gather shadow evidence before enforcement.
2. **Feature-flag SaaS (LaunchDarkly, Unleash).** Cons: introduces a new runtime dependency and vendor for no Phase-1 benefit; defer to a separate infrastructure effort.
3. **Four-state env-configured flag** (chosen).

**Why chosen**: Matches the config convention (env var + YAML default in `configs/infra.yaml`); gives ops a rollback switch; encodes the rollout discipline in the feature's code rather than in a Confluence page.

---

## R-007 — Plan-B activation trigger

**Decision**: Plan-B (`declare_intent` zero-cost tool via the stronger `agent_model`) activates iff HYBRID category accuracy on the `tool_lane` eval ≤0.80 for two consecutive weeks of `shadow`-or-`guided` mode AND prompt-tuning passes during that window have not closed the gap.

**Alternatives considered**:

1. **Eager Plan-B parallel shipping.** Cons: double the complexity; the point of Phase 1 is to learn whether the gate extension is sufficient.
2. **Activate on overall accuracy drops.** Cons: clean three lanes are expected to exceed 0.85 routinely; a blended metric would trigger Plan-B on noise, not on the real failure mode.
3. **Activate on HYBRID specifically** (chosen).

**Why chosen**: HYBRID is simultaneously the hardest category to classify and the one where misclassification is most damaging. If Haiku + vocabulary prompt cannot solve HYBRID, a Sonnet-level reasoning pass is the correct escalation. Restricting the trigger to HYBRID prevents the feature from being blamed for noise in easier categories.

---

## R-008 — Golden dataset provenance

**Decision**: ≥150 items with ≥60% drawn from real anonymised production traces, ≥2 independent human authors per item. Disagreements go to a third reviewer.

**Alternatives considered**:

1. **Fully hand-written synthetic set.** Cons: reflects authors' mental model of the problem, not real usage; risks a self-fulfilling prophecy where the classifier ties the eval but misses production behaviour.
2. **Auto-labelled from post-hoc tool traces.** Cons: circular — the agent's tool choice becomes the ground truth the classifier is measured against, so both drift together.
3. **Mixed, production-seeded, human-labelled** (chosen).

**Why chosen**: Matches the rigour of spec 019's validator corpus (≥30 valid + ≥30 invalid patterns with hand-labelled ground truth). The 60% floor for real-trace provenance ensures production distribution is represented; the two-author requirement prevents a single labeller's assumptions from baking into the regression gate.

---

## R-009 — Integration with existing reflect pattern

**Decision**: HYBRID short-circuit emits a `SystemMessage` into the messages stream in the same shape the existing reflect node already emits after tool rounds ([reflect.py:175-300](../../../src/retrieval_agent/graph/nodes/reflect.py#L175-L300)), but triggered by the verifier before tool execution rather than after. The verifier does NOT execute the pending tools on the short-circuit path.

**Alternatives considered**:

1. **Dedicated new node between agent and tools.** Cons: new graph topology; inconsistent with the design principle of minimum-new-nodes.
2. **Mutate `AIMessage.tool_calls` in place to inject the missing paradigm.** Cons: violates the LangGraph message reducer contract; invisible to traces; brittle.
3. **Reflect-shaped message without execution** (chosen). Pros: reuses the agent's existing `<reflection_checkpoints>` handling at [agent.py:112-121](../../../src/retrieval_agent/graph/nodes/agent.py#L112-L121); the agent already knows how to read these and decide next actions.

**Why chosen**: The agent is already trained by its prompt to read reflection checkpoints. The verifier is effectively a deterministic reflect-producer. Reusing the checkpoint shape keeps the agent's side of the contract stable.

---

## R-010 — What NOT to research further

The following were considered and explicitly deferred to later phases, to keep Phase 1 focused:

- **Within-paradigm tool disambiguation** (*which* web-search tool, *which* internal paradigm first). The existing `usage_guidance_for_llm` prose handles this at category level. Only revisit if Phase 1 data shows within-category mis-selection is the next top driver of failures.
- **Judge → agent recovery loop.** Spec's Phase 3. Cost and latency trade-off too high to design before Phase 1 ships data.
- **Multi-step / sequencing intents** ("check internal first, then web if empty"). The existing `<chaining_patterns>` block at [agent.py:379-388](../../../src/retrieval_agent/graph/nodes/agent.py#L379-L388) covers this qualitatively. Adding first-class sequencing to the lane model would turn a finite label set into a small program, which is scope creep.
- **Adversarial input handling.** Prompt-injection attacks designed to force classification into LLM_ONLY for hallucinated answers are a safety concern, not a routing concern. Separate workstream.
