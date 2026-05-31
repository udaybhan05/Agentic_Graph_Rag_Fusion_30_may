---
description: "Run the agent against golden fixtures and analyze retrieval quality + tool selection patterns from FRESH traces. Use when investigating tool selection, retrieval accuracy, or comparing before/after changes. Requires a running agent."
argument-hint: "[mode: full | quick | compare <run1> <run2>]"
allowed-tools: Bash Read Grep Glob Write
---

# Retrieval & Tool Selection Analysis

## Mode

$ARGUMENTS

Modes:
- **`full`** (default): pre-flight → run fresh eval → analyze → compare with previous → save report
- **`quick`**: skip running, analyze the latest existing results only
- **`compare <run1> <run2>`**: diff two existing runs (e.g., `compare 20260417-102605 20260421-143000`)

## Pre-injected Context

Agent health:
```!
curl -sf http://localhost:8005/api/internal/health 2>/dev/null | python3 -c "import sys,json; d=json.load(sys.stdin); print(f'status={d.get(\"status\",\"unknown\")} kb={d.get(\"kb_connection\",\"?\")} llm={d.get(\"llm_connection\",\"?\")}')" 2>/dev/null || echo "AGENT NOT RUNNING"
```

Phoenix:
```!
curl -sf http://localhost:6006/v1/projects 2>/dev/null | python3 -c "import sys,json; print(f'Phoenix running, {len(json.load(sys.stdin).get(\"data\",[]))} projects')" 2>/dev/null || echo "Phoenix not running (retrieval quality metrics unavailable)"
```

Latest existing run:
```!
ls -td tests/golden/results/20*/ 2>/dev/null | head -1 || echo "No previous runs"
```

Golden datasets:
```!
ls tests/golden/datasets/ 2>/dev/null
```

---

## Phase 1: Pre-flight (all modes except `quick`)

Before running anything:
1. Check the agent health output above. If "AGENT NOT RUNNING", stop and tell the user to start it (`make agent-real`).
2. Warn (don't block) if Phoenix is not running — retrieval quality metrics won't be available.
3. Confirm `CHECKPOINTER__BACKEND` is set to `memory` for eval safety:
   ```bash
   grep -r 'CHECKPOINTER__BACKEND' .env configs/ 2>/dev/null || echo "Using default (check infra.yaml)"
   ```

## Phase 2: Run fresh eval (mode=`full` only)

Execute the per-surface eval for `agent_tool_decision` using the project's existing tooling:

```bash
CHECKPOINTER__BACKEND=memory make per-surface-eval-single SURFACE=agent_tool_decision
```

This runs 15 golden cases × configured models × effort levels. Wait for it to complete (~2-5 min). Capture the new run directory from stdout.

If the user asked for a specific focus (e.g., just one model or effort), adjust:
```bash
CHECKPOINTER__BACKEND=memory uv run python scripts/run_per_surface_eval.py \
  --surface agent_tool_decision \
  --models "vertex_ai/claude-sonnet-4-6" \
  --reasoning-effort low
```

## Phase 3: Analyze results

Read the fresh (or latest, if `quick` mode) `raw_results.json` and `summaries.json`.

**Important: analyze in this order (answer quality first, NOT tool counts first):**

### 3a. Answer Quality

For each case, assess `final_answer_preview` in `raw_results.json`:
- Was the answer grounded in tool results?
- Did it address the user's actual question?
- Did it acknowledge gaps honestly?
- Separate **structural pass** (tool count in bounds) from **quality pass** (rubric score >= 4.0)

### 3b. Tool Efficiency

Per-criterion rubric scores from `tests/golden/rubrics.yaml`:
- `tool_vs_direct_answer` — does it search when it should?
- `parallel_fanout_quality` — complementary vs redundant parallel calls
- `clarification_vs_search` — appropriate use of clarification
- `post_tool_commitment` — synthesizes after getting data vs calls more tools
- `analyze_and_plan_discipline` — uses strategic reasoning tool appropriately

### 3c. Per-Tool Breakdown

Compute from `raw_results.json` → `actual.tool_sequence`:
- Each tool: total calls, cases where used, pass rate when used, avg rubric when used
- Flag tools that appear in >80% of failures

### 3d. Failure Pattern Classification

For each failed case, classify the failure as one of:
- **Over-calling**: tool calls exceeded budget (most common historically)
- **Wrong source**: SQL when vector needed, or vice versa
- **Stalling**: `analyze_and_plan` or `request_clarification` used as delay
- **Redundant parallel**: same data source queried via multiple tools
- **Under-retrieval**: answered directly when search was needed
- **Post-tool abandonment**: got data but ignored it

### 3e. Code Path Tracing (if failures found)

For the worst-performing cases, trace why:
- Read `src/retrieval_agent/graph/nodes/agent.py` — the `<parallel_tool_calling>` and `<tool_policy>` prompt blocks
- Read `src/retrieval_agent/graph/nodes/reflect.py` — what checkpoint/warning it injects
- Read `configs/tools.yaml` — tool descriptions and `usage_guidance_for_llm`
- Read `src/retrieval_agent/graph/retrieval_graph.py` — `should_continue()` and `_count_productive_rounds()`

## Phase 4: Compare (mode=`full` or `compare`)

If a previous run exists, diff the two:

| Metric | Previous | Current | Delta |
|--------|----------|---------|-------|
| Pass rate (overall) | | | |
| Pass rate (per model) | | | |
| Rubric score (overall) | | | |
| Rubric (per criterion) | | | |
| Avg latency | | | |
| Avg tool calls per case | | | |

Highlight improvements and regressions. If a case flipped pass→fail or fail→pass, call it out explicitly.

## Phase 5: Save report

Write the full analysis report to:
```
tests/golden/results/<run-id>/retrieval_analysis.md
```

If mode=`quick`, save to the existing run's directory. If mode=`compare`, save to a new file alongside the newer run.

## Output Format

```
# Retrieval & Tool Selection Analysis
**Run:** [id] | **Mode:** [full/quick/compare] | **Date:** [date]
**Previous run:** [id or "none"]

## Executive Summary
[2-3 sentences: what changed, what's working, what's broken]

## Answer Quality
| Case | Answer Grounded? | Gap Acknowledged? | Quality |
|------|-----------------|-------------------|---------|

## Tool Selection Health
| Criterion | Score | vs Previous | Issue |
|-----------|-------|-------------|-------|

## Per-Tool Performance
| Tool | Calls | Pass Rate | Avg Rubric | Failure Mode |
|------|-------|-----------|------------|--------------|

## Failure Patterns
1. [Pattern] — [frequency] — [impact] — [root cause in code]

## Delta vs Previous Run (if applicable)
[What improved, what regressed, what's unchanged]

## Recommendations
[Prioritized, with file paths and specific changes. Distinguish:
 - Config fixes (minutes)
 - Prompt fixes (hours)
 - Architecture fixes (days)]
```

## Known Biases to Flag in Report

Always include a "Caveats" section noting:
- Tool count bounds (`min_tool_calls`/`max_tool_calls`) test efficiency, not answer quality
- `short_user_correction` is duplicated in both golden datasets — inflates that case's failure count
- Rubric scoring uses an LLM judge — scores are approximate, not ground truth
- Golden fixtures are synthetic — real user queries may have different patterns
