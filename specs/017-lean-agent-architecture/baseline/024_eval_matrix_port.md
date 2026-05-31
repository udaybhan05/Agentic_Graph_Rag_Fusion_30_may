# 024 — Per-surface golden eval + Vertex AI rubric scoring (port from pre-017)

Builds on [023_tighten_analyze_and_plan](./023_tighten_analyze_and_plan.md).

## Problem

Before spec 017 landed, the repo had two evaluation scripts anchored in
the old five-node graph (`gate` / `planner` / `reflect` / `verify` /
`finalize`):

- `scripts/run_per_node_eval.py` — golden-dataset runner with two
  layers: structural pass/fail + LLM-as-judge rubric scoring, swept
  over `nodes × models × reasoning-effort`.
- `scripts/run_vertex_eval.py` — decoupled Vertex AI `PointwiseMetric`
  re-scoring layer that consumed `raw_results.json` from the runner.

Both were deleted in commit `6c3db78` when the deterministic
reflect/verify nodes were removed and the node vocabulary collapsed.
The nodes the rubrics targeted (`planner`, `reflect`, `verify`) no
longer exist as independent LLM calls in the lean graph, so a blind
restore would wire up scoring for surfaces that don't produce LLM
output any more.

The post-017 graph still has LLM-driven decision points — they're just
placed differently — so the correct move is a **retargeted port**:
same two-layer architecture, same Vertex decoupling, but against the
new surfaces.

## Post-017 LLM-driven surfaces

The lean graph has five surfaces where an LLM-driven decision shapes
behaviour the user can observe:

| Surface                  | Separate LLM call? | What it produces                                                          |
| ------------------------ | ------------------ | ------------------------------------------------------------------------- |
| `conversational_gate`    | Yes (pre-agent)    | `ConversationalGateResult(classification, confidence)` — routes to direct vs agent path |
| `agent_tool_decision`    | Yes (main agent)   | Tool calls + final assistant text on the agent path                       |
| `finalize_self_report`   | No (harvested)     | `<agent_metadata>` XML block appended by the agent's final no-tool turn   |
| `judge_grounding`        | Yes (parallel)     | `JudgeVerdict(confidence, grounding, reasoning)` from the calibration judge |
| `analyze_and_plan`       | No (harvested)     | The agent's choice to invoke the zero-cost strategic-reasoning tool       |

The two harvested surfaces ride on the agent's primary call; we don't
spawn a fresh LLM request for them.  Instead, the runner records the
agent's output on `agent_tool_decision` cases and scores the harvested
envelope / tool-call choice against the same rubric machinery.

## Dataset strategy

Per the user's direction ("author for where LLM as a separate call is
needed, use best samples to test all edge cases for the rest"):

| Surface                  | Dataset                                                                      |
| ------------------------ | ---------------------------------------------------------------------------- |
| `conversational_gate`    | Reuse `tests/golden/datasets/gate_golden.yaml` (already hermetic).           |
| `agent_tool_decision`    | Reuse `conversational_grounding.yaml` + `diverse_query_coverage.yaml`.       |
| `finalize_self_report`   | Harvested from `agent_tool_decision` runs — no new dataset.                  |
| `judge_grounding`        | **New**: `tests/golden/datasets/judge_golden.yaml` — 10 hand-crafted edge cases covering fully-grounded / partial / speculative / conversational / tool-errors / incomplete answers / conflicting sources / creative replies. |
| `analyze_and_plan`       | Harvested from `agent_tool_decision` runs — no new dataset.                  |

This keeps the dataset count small (only one new file to maintain) and
makes every golden case pull its weight on at least one surface.

## Files added

| File                                                                 | Role                                                 |
| -------------------------------------------------------------------- | ---------------------------------------------------- |
| `tests/golden/rubrics.yaml`                                          | 5-surface rubric with 1-5 scale per criterion        |
| `tests/golden/datasets/judge_golden.yaml`                            | 10-case golden dataset for the parallel judge        |
| `scripts/run_per_surface_eval.py`                                    | Two-layer runner (structural + rubric), 5 surfaces   |
| `scripts/run_vertex_eval.py`                                         | Decoupled Vertex AI `PointwiseMetric` re-scorer      |
| `Makefile` targets (mirror pre-017 `node-*`): `per-surface-eval`, `per-surface-eval-single`, `per-surface-eval-fast`, `per-surface-eval-matrix`, `vertex-eval` | One-liner usage           |
| `tests/unit/test_per_surface_eval_*.py`                              | Unit tests for rubric schema + runner wiring         |

## Runner architecture

Same two-layer shape as pre-017:

```
run_per_surface_eval.py
├── Layer 1: structural pass/fail + wall-clock latency per case
│   ├── dispatch → 5 surface evaluators
│   ├── LLM-direct surfaces run in parallel
│   └── Harvest surfaces serialized (shared singleton + checkpointer)
└── Layer 2: LLM-as-judge rubric scoring (1–5 per criterion)
    └── same judge model for every combo (default: gemini-2.5-flash)

            ↓ emits raw_results.json

run_vertex_eval.py
└── Vertex AI PointwiseMetric over raw_results.json
    ├── one isolated ProcessPoolExecutor per (surface, effort, model)
    └── emits vertex_eval_report.md
```

### Reasoning effort sweep

For the two LLM-direct surfaces we pass `reasoning_effort` as a
kwarg to `generate_structured` directly.  For the three harvest
surfaces (agent / finalize / analyze_and_plan) the runner mutates
`GenerationConfig` in-place (via `_patch_reasoning_effort`) and
resets the cached graph + generator singletons, because the agent
node reads `settings.generation.agent_reasoning_effort` at graph
compile time.  Harvest combos are serialized to avoid a settings
race across parallel runs.

### Thread-ID hygiene

Every case gets a unique `thread_id=eval-agent-{case_id}` so running
in Postgres-checkpointer mode doesn't leak history.  The Makefile
target still forces `CHECKPOINTER__BACKEND=memory` by default to
keep eval runs hermetic.

## Usage

### Defaults (match pre-017 per-node eval)

The Makefile `EVAL_*` variables default to the pre-017 matrix so
`make per-surface-eval` without overrides runs the full sweep:

| Variable           | Default                                                                            | Purpose                                   |
| ------------------ | ---------------------------------------------------------------------------------- | ----------------------------------------- |
| `EVAL_MODELS`      | `vertex_ai/claude-haiku-4-5,vertex_ai/claude-sonnet-4-6,vertex_ai/gemini-2.5-flash` | Models to sweep                           |
| `EVAL_EFFORT`      | `low,medium,high`                                                                  | Reasoning-effort levels to sweep          |
| `EVAL_CONCURRENCY` | `120`                                                                              | Per-combo semaphore for LLM calls         |
| `EVAL_JUDGE_MODEL` | `vertex_ai/gemini-2.5-flash`                                                       | Rubric + executive-summary judge          |
| `EVAL_RUN`         | `latest`                                                                           | Run-id selector for `make vertex-eval`    |
| `SURFACE`          | *(required for `-single`)*                                                         | One of the five surface names             |

The per-surface CLI (`scripts/run_per_surface_eval.py`) carries the
same defaults (`--concurrency 120`, `--reasoning-effort low,medium,high`)
so invoking the script directly gives identical behaviour.

### Makefile targets

| Target                       | Role                                                                       | Pre-017 analogue     |
| ---------------------------- | -------------------------------------------------------------------------- | -------------------- |
| `per-surface-eval`           | Full matrix across all 5 surfaces (structural + rubric)                    | `node-eval`          |
| `per-surface-eval-single`    | One surface only (`SURFACE=<name>` required); skips the judge executive    | `node-eval-single`   |
| `per-surface-eval-fast`      | All surfaces, skip rubric (Layer 1 only) — no pre-017 analogue             | *(new)*              |
| `per-surface-eval-matrix`    | Full matrix **chained** to Vertex AI rubric scoring                        | `node-eval-matrix`   |
| `vertex-eval`                | Vertex AI scoring on an existing run (`EVAL_RUN=latest` by default)        | `node-eval-vertex`   |

### Common invocations

```bash
# Full matrix (all 5 surfaces x 3 models x 3 efforts), Layer 1 + Layer 2 only
make per-surface-eval

# Focused — gate only, single model / effort
make per-surface-eval-single SURFACE=conversational_gate \
  EVAL_MODELS=vertex_ai/gemini-2.5-pro EVAL_EFFORT=high

# Narrow the sweep without changing targets
make per-surface-eval \
  EVAL_MODELS="vertex_ai/gemini-2.5-flash,vertex_ai/gemini-2.5-pro" \
  EVAL_EFFORT="medium,high" \
  EVAL_CONCURRENCY=60

# Fast Layer-1-only (iteration loop)
make per-surface-eval-fast

# The "piped version" — full matrix + Vertex AI re-scoring in one shot
make per-surface-eval-matrix

# Vertex AI re-scoring on an existing run
make vertex-eval                                  # latest run
make vertex-eval EVAL_RUN=20260417-095454         # specific run id
make vertex-eval INPUT=tests/golden/results/20260417-095454/raw_results.json
```

### Optional hook into `scripts/eval_full.py`

The post-017 per-surface runner and Vertex grading layer can also be
appended to the existing `eval_full.py` orchestrator via a single
opt-in flag. The default workflow (seven steps, from GCS download
through report upload) is unchanged byte-for-byte when the flag is
absent:

```bash
# Standard seven-step workflow (unchanged)
uv run python scripts/eval_full.py

# Add the per-surface rubric + Vertex grading as steps 8 and 9
uv run python scripts/eval_full.py --with-surfaces

# Per-surface only (skip Vertex)
uv run python scripts/eval_full.py --with-surfaces --skip-vertex

# Focus the surface step on one LLM surface
uv run python scripts/eval_full.py --with-surfaces \
  --surfaces conversational_gate \
  --reasoning-effort high
```

The hook reserves two new exit codes — `70` for a per-surface failure
and `80` for a Vertex grading failure — documented in the module
docstring. Step 9's `--input` path is resolved at runtime from the
most recently written `tests/golden/results/<run-id>/raw_results.json`,
so no extra plumbing is needed between the two steps. If the
per-surface step is skipped or produces no output, the Vertex step
gracefully skips as well.

## Validation

1. `uv run python scripts/run_per_surface_eval.py --dry-run` — prints the
   plan (no LLM calls), confirms dataset loading (17 non-judge cases +
   10 judge cases).
2. Unit tests cover rubric schema shape, surface enumeration, the
   Vertex client offline stub (no real network), and the
   `eval_full.py --with-surfaces` wiring.
3. `ruff check` + `ruff format` both clean on the new files.
4. End-to-end smoke: 30-case live run against gemini-2.5-flash @ medium
   effort (`--skip-rubric`) to confirm the full Layer 1 pipeline plus
   all three markdown layers (`<surface>/<effort>.md`,
   `consolidated.md`, optional `judge_summary.md`) and the
   `latest` symlink land on disk alongside `raw_results.json` +
   `summaries.json`.

## Why this is a follow-up PR (not a merge into 017)

Spec 017 shipped as a self-contained graph-restructure PR; adding the
eval layer on top of it keeps the diff small, keeps the rubric churn
separate from the graph churn, and lets the evals be authored with the
final post-017 signatures already stable.

## Markdown report layers

The runner now emits the same three-layer markdown artefact shape the
pre-017 `run_per_node_eval.py` did, so downstream viewers and anyone
skimming a run by eye keep working without extra JSON-parsing:

```
tests/golden/results/<run-id>/
├── raw_results.json                  # unchanged machine-readable payload
├── summaries.json                    # unchanged aggregate stats
├── consolidated.md                   # executive view across surfaces/models/efforts
├── judge_summary.md                  # LLM-as-judge narrative (only when >1 surface)
└── <surface>/<effort>.md             # per-combo deep dive with per-case verdicts
```

The three formatters — per-combo, consolidated, and LLM-as-judge — are
ports of `_format_node_effort_report`, `_format_consolidated_report`,
and `_generate_llm_judge_report` from the pre-017 runner. The only
semantic change is "node" → "surface" and a surface-aware emoji map
(`🚪 🤖 🏁 ⚖️ 🧠`). The `Difficulty` column in per-case tables is
populated only for surfaces whose dataset carries that field today
(`conversational_gate`); the rest render as `?`, matching the
pre-017 fallback behaviour.

A best-effort `tests/golden/results/latest` symlink points at the most
recent run so tooling and Makefile targets can resolve a stable path
without a timestamp. The symlink is `.gitignore`d alongside the rest
of the per-run artefacts.

A new `--skip-judge` flag lets callers opt out of the executive summary
on big sweeps where the extra LLM call is wasteful; single-surface runs
skip it automatically (there's nothing cross-surface to synthesise).

## Deliberate non-goals

- No port of the deleted `planner_golden.yaml` / `reflect_golden.yaml`
  / `verify_golden.yaml` / `finalize_golden.yaml` datasets. Their
  inputs don't exist as separately-invocable LLM calls any more.
- No dataset for `finalize_self_report` or `analyze_and_plan`. Per
  user direction we harvest the agent's output on the existing
  agent-decision datasets.
- No hook into `scripts/eval_full.py`'s smart-caching system. The
  surface steps run against curated local YAMLs, not GCS/Phoenix, so
  the manifest-based `check_*_valid` logic doesn't apply; they use
  only the existing `--skip-*` manual flags.
