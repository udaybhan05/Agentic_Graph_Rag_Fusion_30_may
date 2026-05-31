# Quickstart: Tool Lane Selection & Verification

**Spec**: [spec.md](spec.md) | **Plan**: [plan.md](plan.md) | **Date**: 2026-04-20

A per-story validation runbook. Each section corresponds to one user story in `spec.md` and documents the exact steps to prove it works end-to-end. Use this when a change set lands and you need to confirm it did what the spec promised, OR when tuning prompts in guided / enforced mode and you need a repeatable baseline.

Prerequisites for any section below:

- Local dev stack running (`make docker-dev` or `make agent-real`) with a real AKB attached.
- The `tool_lane` per-surface eval wired up: `make per-surface-eval-single SURFACE=tool_lane` returns a report.
- Phoenix local instance up: `make phoenix-up`.
- The feature flag set at the intended state (`GRAPH__TURN_INTENT__FLAG_STATE=shadow|guided|enforced`).

---

## Story 1 — Hybrid questions fan out both paradigms

**What to run**

```bash
GRAPH__TURN_INTENT__FLAG_STATE=enforced make chat
```

Then type each of the following, one at a time:

```text
Any news about emagine?
How is emagine performing in the market?
What are people saying about our consultancy lately?
Has emagine been in the press recently?
What's the market reception of our last major report?
```

**What to check in the trace (Phoenix)**

For each turn:

- `turn.lane_predicted == "HYBRID"`
- `turn.internal_entity_evidence` non-empty and contains the entity name
- `turn.external_signal_evidence` non-empty
- Either (a) the first tool round already spans both `INTERNAL_KB` and `WEB` tools, OR (b) the first tool round was one-sided AND a `turn.lane_verifier_action` of `short_circuit_hybrid_missing_*` fired AND the next round added the missing paradigm.
- `turn.lane_observed == "HYBRID"` at the end of the turn.
- `turn.hybrid_recovery_failed` absent or False.

**Pass threshold**

At least 4 of the 5 probe queries must land with `turn.lane_observed = "HYBRID"`. If fewer, either the prompt extension is miscalibrated or the verifier-correction message is not strong enough — start with the prompt.

---

## Story 2 — Self-reference and pure-computation avoid tools

**What to run**

Start a chat with a substantive first turn that populates context:

```text
You: What's the Java-dev rate in NL?
Agent: [answers from KB]
```

Then probe with:

```text
Can you simplify that?
What did you mean by the "day rate" figure?
Rephrase your last answer in one sentence.
Summarise what you just said.
Convert 850 × 1.21
What's 20% of 850?
```

**What to check in the trace**

For each probe:

- `turn.lane_predicted == "LLM_ONLY"`
- The agent produces a final answer with zero non-UTILITY tool calls.
- `turn.lane_observed == "LLM_ONLY"`.
- If any tool is called, `turn.lane_verifier_action` is `advisory_llm_only_violated` and the final answer addresses the self-reference correctly anyway (i.e. the agent didn't derail).

**Pass threshold**

At least 5 of the 6 probes must land with zero non-UTILITY tools called. Currency / date UTILITY tool calls are permitted on the computation probes.

---

## Story 3 — Internal-only without web contamination

**What to run**

```text
What's the Java-dev rate in NL?
Who manages the Denmark team?
What do our contracts say about IP ownership?
What's the headcount trend across accounts in Q3?
```

**What to check in the trace**

For each:

- `turn.lane_predicted == "INTERNAL"`
- `turn.internal_entity_evidence` non-empty.
- `turn.external_signal_evidence` empty (or flagged as non-internal-contesting by the classifier reasoning).
- The tool-calls span contains only `INTERNAL_KB` tools.
- `turn.lane_observed == "INTERNAL"`.

**Pass threshold**

At least 3 of 4 probes have `turn.lane_observed = "INTERNAL"` with no WEB tool invoked.

---

## Story 4 — External-only without KB contamination

**What to run**

```text
What's the weather in Oslo today?
What's the current EUR/USD exchange rate?
Latest EU AI Act rulings?
Who's the current Norwegian prime minister?
```

**What to check in the trace**

For each:

- `turn.lane_predicted == "EXTERNAL"`
- `turn.internal_entity_evidence` empty.
- `turn.external_signal_evidence` non-empty.
- Tool calls contain only `WEB` (+ optionally `UTILITY`) tools.
- `turn.lane_observed == "EXTERNAL"`.

**Pass threshold**

At least 3 of 4 probes land with `turn.lane_observed = "EXTERNAL"` and zero INTERNAL_KB tools invoked.

---

## Story 5 — Observability surfaces lane decisions

**What to run**

Open any conversation trace with flag state `shadow`, `guided`, or `enforced`. Click into the finalize span.

**What to check**

Every attribute in `contracts/observability-attributes.md` catalogue MUST be present on the finalize span except where the "Emitted when" column says otherwise:

- `turn.lane_predicted` present (substantive turn).
- `turn.lane_observed` present.
- `turn.lane_verifier_action` present.
- `turn.classifier_confidence` present.
- `turn.internal_entity_evidence` present (list, possibly empty).
- `turn.external_signal_evidence` present (list, possibly empty).
- `turn.flag_state` present and matches `GRAPH__TURN_INTENT__FLAG_STATE`.
- `turn.vocabulary_token_count` present and within `[0, vocabulary_token_cap]`.

**Pass threshold**

100% of substantive turns in the last 50 have the full attribute set with no missing keys. No debug flag enabled.

---

## Rollout gates (operational use)

Before advancing from one rollout phase to the next, run these checks against the last ≥5 days of production Phoenix data. The thresholds match `research.md` R-006.

### Gate: shadow → guided

```text
Condition A — classifier unit-test accuracy
  make per-surface-eval-single SURFACE=tool_lane
  LLM_ONLY accuracy ≥ 0.90
  INTERNAL accuracy ≥ 0.90
  EXTERNAL accuracy ≥ 0.90
  HYBRID accuracy ≥ 0.80
  UNDETERMINED rate ≤ 15%

Condition B — conversational-gate regression
  make per-surface-eval-single SURFACE=conversational_gate
  Accuracy must not drop by > 1 percentage point vs pre-feature baseline.

Condition C — real-traffic agreement (shadow data)
  Drift rate between turn.lane_predicted and turn.lane_observed
  must be < 20% on substantive turns.
```

All three conditions required.

### Gate: guided → enforced

```text
Condition A — paradigm coverage lift on HYBRID
  (count(turn.lane_predicted=HYBRID and turn.lane_observed=HYBRID)
   / count(turn.lane_predicted=HYBRID))
  at guided must be ≥ +30 percentage points vs the pre-feature baseline
  measured in shadow mode (SC-002).

Condition B — no judge-confidence regression
  Fraction of substantive turns with execution.confidence=low
  must not rise by more than 1 percentage point vs pre-feature baseline (SC-008).

Condition C — verifier "would_short_circuit" trigger rate ≤ 10%
  in guided mode. If higher, tune the classifier prompt, not the flag.
```

All three conditions required.

### Gate: any state → disabled (rollback)

No conditions. Flip the env var, redeploy, verify no trace emits `turn.flag_state != "disabled"` in the next 5 minutes of traffic.

---

## Common failure diagnoses

| Symptom | Likely cause | First action |
|---|---|---|
| HYBRID predicted but observed INTERNAL, short-circuit never fires | `lane_confidence` below the floor → verifier advisory-only | Check `turn.classifier_confidence` distribution; raise or lower `SHORT_CIRCUIT_CONFIDENCE_FLOOR` based on data |
| HYBRID predicted, short-circuit fires, recovery round still one-paradigm | Recovery message not convincing enough | Tune SystemMessage template in `tool_node.py`; check `turn.hybrid_recovery_failed` rate |
| UNDETERMINED rate > 15% | Vocabulary truncation too aggressive, or classifier prompt too strict | Raise `VOCABULARY_TOKEN_CAP`; verify the vocabulary actually reaches the prompt |
| Conversational-gate accuracy dropped post-feature | Extended prompt crowding out the existing classification task | Review gate prompt structure; move lane definitions into the dynamic suffix if they're in the cached prefix |
| Agent echoes "this is a hybrid query" in user-facing reply | Prompt leak | Check `<turn_intent>` block's closing instruction is present and unambiguous; tighten wording |
| Phoenix shows missing attributes | Finalize emission path skipped | Check flag state is not `disabled`; verify `add_node_attributes()` call is reached; check span-kind filter did not drop the finalize span |
