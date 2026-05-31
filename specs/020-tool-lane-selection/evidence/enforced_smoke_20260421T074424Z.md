# Lane Enforced-Mode Component Smoke (20260421T074424Z)

**Spec**: [020 tool-lane selection](../spec.md)
**Classifier model**: `vertex_ai/claude-haiku-4-5`
**Probes**: 11 component-level runs against the extended gate + deterministic verifier

Component-level smoke: runs the classifier + verifier directly on
hand-curated probes with simulated pending tool-call batches. This
is NOT a full-graph end-to-end test — real agent behaviour under
enforced mode requires in-cluster execution against a live AKB. The
signal here is whether the pipeline's two new moving parts (gate
lane classifier + tool_node verifier) produce the decisions the
contracts say they should on realistic inputs.

## Headline

- **Classifier lane-match**: 11/11 = **100%**
- **Would short-circuit on enforced**: 3/11 probes

### Per-expected-lane classifier accuracy

| Lane | Matches | Total | Accuracy |
|---|---|---|---|
| EXTERNAL | 3 | 3 | 100% |
| HYBRID | 3 | 3 | 100% |
| INTERNAL | 3 | 3 | 100% |
| LLM_ONLY | 2 | 2 | 100% |

## Per-probe comparison (classifier + verifier)

| probe | expected | predicted (conf) | pending | verifier action | short-circuit? |
|---|---|---|---|---|---|
| p01 | HYBRID | HYBRID (0.92) | INTERNAL_KB | short_circuit | YES |
| p02 | HYBRID | HYBRID (0.92) | INTERNAL_KB | short_circuit | YES |
| p03 | HYBRID | HYBRID (0.88) | INTERNAL_KB | short_circuit | YES |
| p04 | INTERNAL | INTERNAL (0.75) | INTERNAL_KB | pass | no |
| p05 | INTERNAL | INTERNAL (0.85) | INTERNAL_KB | pass | no |
| p06 | INTERNAL | INTERNAL (0.85) | INTERNAL_KB | pass | no |
| p07 | EXTERNAL | EXTERNAL (0.95) | WEB | pass | no |
| p08 | EXTERNAL | EXTERNAL (0.95) | WEB | pass | no |
| p09 | EXTERNAL | EXTERNAL (0.98) | WEB | pass | no |
| p10 | LLM_ONLY | LLM_ONLY (0.95) | ∅ | pass | no |
| p11 | LLM_ONLY | LLM_ONLY (0.95) | ∅ | pass | no |

## Verifier short-circuit rationale (HYBRID mismatches)

- **p01** `Any recent news about emagine this quarter?` → classifier says **HYBRID**, agent would queue `INTERNAL_KB` only → verifier fires `short_circuit_hybrid_missing_web` → one-round recovery message prompts the agent to add the missing paradigm.
- **p02** `How is emagine perceived in the consulting market?` → classifier says **HYBRID**, agent would queue `INTERNAL_KB` only → verifier fires `short_circuit_hybrid_missing_web` → one-round recovery message prompts the agent to add the missing paradigm.
- **p03** `What are analysts saying about our industry positioning?` → classifier says **HYBRID**, agent would queue `INTERNAL_KB` only → verifier fires `short_circuit_hybrid_missing_web` → one-round recovery message prompts the agent to add the missing paradigm.

## Interpretation

- **Classifier lane-match ≥ 80%** is the guided-mode green light.
  Below that, the lane hint is unreliable and the verifier fires
  on wrong premises.
- **Would short-circuit > 0** on HYBRID probes is expected and
  desirable — it proves the verifier catches the over-retrieval /
  under-retrieval pattern this feature targets.
- **verifier action != pass on non-HYBRID probes** would be a
  signal to revisit rule wording — advisory is fine, short_circuit
  is not.

## Gap (what this script does NOT prove)

- Actual agent behaviour under enforced mode on a live AKB. The
  recovery round may or may not add the missing paradigm — only
  real-traffic observation (rollout Phase 1c, or an in-cluster
  end-to-end run) can verify that.
- Prompt-cache interaction / LiteLLM metering under real load.
- Any tool-execution-time regression from the short-circuit path
  (synthetic; we don't call ToolNode.ainvoke here).

Those gaps close on merge + in-cluster DEV smoke run, not on this
script.