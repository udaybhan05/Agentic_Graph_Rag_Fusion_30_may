# Rollout Runbook — Tool Lane Selection (spec 020)

**Spec**: [spec.md](spec.md) | **Plan**: [plan.md](plan.md) | **Tasks**: [tasks.md](tasks.md)

Four-state rollout gated by `GRAPH__TURN_INTENT__FLAG_STATE`. Each
transition has explicit acceptance criteria — do not skip ahead.

```
disabled ──► shadow ──► guided ──► enforced
   │            │            │           │
   └── default ─┘            │           │
                     ≥5 days + gates ────┘
```

## State definitions

| State | Classifier runs? | `<turn_intent>` in agent prompt? | Verifier fires? | End-user effect |
|---|---|---|---|---|
| `disabled` | No | No | No | None — pre-020 behaviour |
| `shadow` | Yes (observability only) | No | No | None |
| `guided` | Yes | Yes | Advisory only (even HYBRID is `would_short_circuit`) | Agent sees the lane hint; prompt wording may shift tool selection |
| `enforced` | Yes | Yes | HYBRID short-circuit active | HYBRID turns may skip one tool round and retry with both paradigms |

---

## Pre-flight (once)

1. **T052 gate passed** — see [pre-implementation-gate-results.md](pre-implementation-gate-results.md). On DEV we observed 8% clean wrong-lane (15-30% accounting for undercounting). Strict threshold not met; treating as marginal per clarification C-005.
2. **CI green** — `make test` and `make per-surface-eval-single SURFACE=conversational_gate` show no regression vs. pre-020 baseline.

---

## disabled → shadow

**Trigger**: T056 (activate shadow mode on non-prod or shadow env).

```bash
export GRAPH__TURN_INTENT__FLAG_STATE=shadow
# redeploy or restart the retrieval-agent pod
```

**Run for** ≥ 5 days.

**Data to collect** (Phoenix):
- `turn.lane_predicted` distribution across real traffic
- `turn.lane_observed` distribution
- Drift: `turn.lane_predicted != turn.lane_observed` grouped by predicted lane
- `turn.classifier_confidence` histogram
- `turn.classifier_evidence_mismatch` rate (should be < 5%)
- `turn.flag_state == "shadow"` presence rate (should be ~100% on substantive turns)

**Gate to advance**:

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
  Accuracy must not drop by > 1 percentage point vs pre-020 baseline

Condition C — real-traffic agreement (shadow data)
  Drift rate between turn.lane_predicted and turn.lane_observed
  must be < 20% on substantive turns

Condition D — observability catalogue complete
  make lane-dashboard-probe
  all 10 turn.* attributes present on ≥ 95% of substantive turns
```

All four required to promote.

---

## shadow → guided

**Trigger**: T057 (inject the `<turn_intent>` block into the agent prompt; verifier stays advisory-only for all lanes including HYBRID).

```bash
export GRAPH__TURN_INTENT__FLAG_STATE=guided
# redeploy
```

**Run for** ≥ 5 days.

**Data to collect** (Phoenix):
- `turn.lane_verifier_action` distribution (`pass` / `would_short_circuit_*` / `advisory_*`)
- Paradigm-coverage rate on HYBRID: `count(lane_predicted == HYBRID AND lane_observed == HYBRID) / count(lane_predicted == HYBRID)`
- Judge-confidence distribution per lane (compare to pre-020 baseline)
- Agent-override rate — how often the lane block gets overridden, visible in turn traces

**Gate to advance**:

```text
Condition A — paradigm coverage lift on HYBRID
  Coverage at guided must be ≥ +30 percentage points vs the pre-020
  baseline from shadow mode (SC-002).

Condition B — no judge-confidence regression
  Fraction of substantive turns with execution.confidence=low
  must not rise by more than 1pp vs pre-020 baseline (SC-008).

Condition C — verifier "would_short_circuit" trigger rate ≤ 10%
  in guided mode. If higher, tune the classifier prompt — do NOT
  proceed to enforced with a trigger rate that high.

Condition D — T056b gate clears ≥ 30% wrong-lane on real data
  The initial T052 run on DEV was marginal. Re-run:
  make lane-pre-impl-gate
  against ≥ 5 days of prod or QA-INTERNAL shadow-mode data.
  This is the explicit gate blocker registered on tasks.md T056b.
```

All four required to promote.

---

## guided → enforced

**Trigger**: T058. HYBRID short-circuit is now active — agent queueing only one paradigm on HYBRID turns pays one recovery tool round.

```bash
export GRAPH__TURN_INTENT__FLAG_STATE=enforced
# redeploy
```

**Run for** ≥ 5 days under close monitoring.

**Monitor**:
- `turn.lane_verifier_action = short_circuit_*` rate (steady state ≤ 10% per SC-005)
- `turn.hybrid_recovery_failed` rate (steady state ≤ 3% of short-circuits per SC-006)
- p95 latency on HYBRID turns (should not regress by more than 5% per SC-009)
- User-facing quality signals (feedback, judge confidence, judge grounding)

**Rollback trigger**:

Any of the following flips the flag back to `guided` or `shadow`:

1. `turn.hybrid_recovery_failed` rate > 5% for any two consecutive hours.
2. p95 HYBRID latency up by > 15% vs guided baseline.
3. Judge `execution.confidence=low` rate up by > 3pp on any lane.
4. User-facing complaint volume clearly above baseline.

---

## Any state → disabled (rollback)

```bash
export GRAPH__TURN_INTENT__FLAG_STATE=disabled
# redeploy
```

No data conditions. Verify within 5 minutes of redeploy:

```bash
make lane-dashboard-probe
# should now print: "turn.flag_state not present on any span — feature
# appears disabled OR observability not emitting."
```

Rollback leaves the classifier code loaded but inactive — safe at any
phase boundary.

---

## Operational commands

| Command | What it does |
|---|---|
| `make lane-pre-impl-gate` | Runs T052 / T056b — pull Phoenix finalize spans, categorise, gate on ≥40% wrong-lane |
| `make lane-provenance-check` | Asserts `tests/golden/datasets/tool_lane.yaml` meets the production-trace-floor and two-author invariants |
| `make lane-dashboard-probe` | Polls Phoenix for the last 7 days of finalize spans and checks every `turn.*` attribute is present on ≥ 95% of substantive turns |
| `make per-surface-eval-single SURFACE=tool_lane` | Runs the `tool_lane` per-surface eval against the golden dataset (stub in Phase 1; full runner in T049 follow-up) |
| `make per-surface-eval-single SURFACE=conversational_gate` | Regression check for the pre-020 conversational-gate surface — must not drop before advancing states |

---

## Troubleshooting

| Symptom | Likely cause | First action |
|---|---|---|
| `turn.flag_state` absent on every span | Flag not applied (redeploy missed) OR app reading stale env | Verify pod env, restart deployment |
| High `turn.classifier_evidence_mismatch` rate | Classifier is emitting invariant-violating combinations | Tune `_LANE_DEFINITIONS_BLOCK` prompt; mismatch demotes to UNDETERMINED so no user-visible breakage |
| HYBRID predicted correctly but short-circuits never fire | `lane_confidence` below `short_circuit_confidence_floor` (default 0.7) → rule 2 softens to advisory | Check `turn.classifier_confidence` distribution; raise / lower floor via `GRAPH__TURN_INTENT__SHORT_CIRCUIT_CONFIDENCE_FLOOR` |
| `turn.hybrid_recovery_failed` rate high | Recovery SystemMessage not convincing the agent to add the missing paradigm | Tune the template in `_build_verifier_message` (`tool_node.py`) |
| UNDETERMINED rate > 15% | Vocabulary truncation too aggressive OR classifier prompt too strict | Raise `GRAPH__TURN_INTENT__VOCABULARY_TOKEN_CAP`; verify vocabulary actually reaches the prompt |
| Conversational-gate accuracy dropped | Extended prompt crowding the existing classification task | Check gate per-surface eval; if systematic, move lane block to the dynamic suffix of the gate prompt |
| Agent echoes "this is a hybrid query" in user-facing reply | Prompt leak | Verify `<turn_intent>` block's closing instruction is present (lives in `agent.py::_build_turn_intent_block`) |

---

## Decision ownership

| Decision | Owner |
|---|---|
| Shadow → guided | Retrieval-agent tech lead (Anmol) + QA team sign-off |
| Guided → enforced | Above + engineering leadership (Christian) explicitly noted as stakeholder |
| Rollback | On-call retrieval-agent engineer — no approval required |
| Gate-blocker override (T056b below 30%) | Eng leadership, documented in this runbook with rationale |
