# Agent Observability — Backend Reference

Execution metadata that every response carries back to the frontend / Phoenix, where the numbers come from in code, and which knobs tune them.

This document is a field reference. For the full tracing platform (what gets traced, Phoenix setup, evaluators), see [`OBSERVABILITY_EVALUATION_GUIDE.md`](evaluation-guide.md). For dashboard contracts, see [`ANALYTICS_DASHBOARD_CONTRACT.md`](dashboard-contract.md).

## `ExecutionMeta` — what is emitted

The `finalize` node ([`graph/nodes/finalize.py`](../../src/retrieval_agent/graph/nodes/finalize.py)) runs on every request and produces a single `ExecutionMeta` object with three fan-outs:

```mermaid
flowchart LR
    FIN[finalize node] --> META[ExecutionMeta]
    META -->|fan-out 1| PUB["PublicState / AG-UI STATE_SNAPSHOT → UI"]
    META -->|fan-out 2| SPAN["Phoenix span attrs / retrieval_agent.execution.*"]
    META -->|fan-out 3| DB["PostgreSQL / conversation_metadata.metadata.analytics.runs[]"]

    style FIN fill:#1e40af,color:#fff,stroke:#1e3a8a
    style META fill:#6d28d9,color:#fff,stroke:#5b21b6
    style PUB fill:#059669,color:#fff,stroke:#065f46
    style SPAN fill:#b45309,color:#fff,stroke:#92400e
    style DB fill:#0f766e,color:#fff,stroke:#134e4a
```

1. Written into `PublicState` so AG-UI's `STATE_SNAPSHOT` carries it to the UI.
2. Fanned out as Phoenix span attributes under the `retrieval_agent.execution.*` namespace.
3. Persisted into `conversation_metadata.metadata.analytics.runs[]` for the analytics API.

| Field | Type | Source |
|---|---|---|
| `total_latency_ms` | int | `time.monotonic()` delta captured at request entry in the copilot / query route |
| `retrieval_latency_ms` | int | Sum of tool-batch elapsed time, reduced across ReAct rounds |
| `generation_latency_ms` | int | `total − retrieval` — LLM + network overhead |
| `input_tokens` / `output_tokens` / `total_tokens` | int | Summed from `AIMessage.usage_metadata` (LiteLLM native) |
| `tool_rounds` / `max_tool_rounds` | int | State reducer + `graph.max_tool_rounds` config |
| `source_count` | int | Count of `ToolMessage` instances in the transcript |
| `tool_sequence` | list[str] | Ordered list of tool names as called |
| `intent_type` / `intent_label` | str | Derived from the **tool category** that ran (`conversational`, `domain_search`, `general`) |
| `confidence` / `confidence_score` / `confidence_reason` | str / float / str | Judge verdict → deterministic fallback → `<agent_metadata>` safety net |
| `grounding` | str | Same layered derivation as confidence (`well_grounded`, `partially_grounded`, `not_grounded`, `unavailable`, `not_applicable`) |
| `model_id` / `model_display_name` | str | From active `GenerationConfig` |
| `template_id` | str \| None | Logged from `user_context` |
| `gate_classification` | str \| None | `"conversational"` or `"substantive"` from the gate |
| `judge_skip_reason` | str \| None | Why judge was skipped: `disabled`, `conversational_gate`, `empty_answer`, `zero_rounds`, `timeout`, `error` |

## Signal derivation — confidence & grounding

Confidence / grounding are layered so every surface has a value — `finalize_node` runs the three in order and stops at the first usable signal:

```mermaid
flowchart LR
    START[finalize] --> J{"parallel judge / available?"}
    J -->|yes| PRIM["Primary — judge verdict / confidence_reason = judge"]
    J -->|no / timeout / error| D{"deterministic / fallback computable?"}
    D -->|yes| FB["Fallback — tool-evidence heuristic / confidence_reason = deterministic_fallback"]
    D -->|no| TAG{"legacy / agent_metadata tag?"}
    TAG -->|yes| META["Safety net — parsed from tag / confidence_reason = agent_metadata_tag"]
    TAG -->|no| UNK["unknown / unavailable / confidence_reason = unavailable"]

    style PRIM fill:#059669,color:#fff,stroke:#065f46
    style FB fill:#b45309,color:#fff,stroke:#92400e
    style META fill:#6d28d9,color:#fff,stroke:#5b21b6
    style UNK fill:#6b7280,color:#fff,stroke:#374151
```

All three layers emit the same enum values (`high / medium / low / unknown / unavailable / not_applicable`) so downstream consumers don't branch on source. The `confidence_reason` string always records which layer produced the answer.

Conversational turns (`gate_classification == "conversational"`) short-circuit to `confidence = "not_applicable"` with `confidence_score` omitted — retrieval never ran, so a numeric grounding score is meaningless. Dashboards should filter those out of confidence aggregates.

### Deterministic fallback thresholds

From [`configs/infra.yaml`](../../configs/infra.yaml) → `observability.confidence`:

```yaml
observability:
  confidence:
    high_min_sources: 3
    high_min_tool_rounds: 1
    medium_min_sources: 1
```

Logic: errors → `low`; meets both high thresholds → `high`; meets medium → `medium`; no tools called → `unknown`; else → `low`. Keeping the thresholds in config means they can be re-tuned from production data without code changes.

## Intent classification (zero-cost)

No separate classifier. Intent follows the tools the LLM chose:

- Any tool with category `RETRIEVAL` or `PERSONAL` → `intent_label` becomes that tool's `display_name` (e.g. `"Rate Explorer"`, `"Employee Graph"`).
- Gate classified the turn as `conversational` → `intent_label = "Conversational"`.
- No domain tool fired → `intent_label = "General Query"`.

Adding a new domain to [`configs/tools.yaml`](../../configs/tools.yaml) automatically makes it a first-class intent label — no code change, no separate classifier cost.

## Per-tool metadata

`TOOL_CALL_RESULT` AG-UI events are enriched in [`api/routes/copilot.py`](../../src/retrieval_agent/api/routes/copilot.py):

| Field | Source |
|---|---|
| `latency_ms` | `time.monotonic()` around `execute(request)` |
| `result_length_chars` | `len(result.content)` |
| `category` | `ToolRegistry.get(name).metadata.category` |
| `display_name` | `ToolRegistry.get(name).metadata.display_name` |

We deliberately do **not** add a per-tool `source_count`: tool outputs are heterogeneous opaque strings and parsing counts reliably would be fragile. The aggregate `source_count` in `ExecutionMeta` covers analytics needs.

## Lifecycle, reasoning & custom events

| AG-UI event | Status | Notes |
|---|---|---|
| `STEP_STARTED` / `STEP_FINISHED` | Automatic | Emitted per graph node by `ag-ui-langgraph` |
| `CUSTOM("execution_meta")` | Dispatched by finalize | Fallback for clients that don't read `STATE_SNAPSHOT` |
| `REASONING_*` | Automatic | Library forwards Gemini thinking + Anthropic extended-thinking blocks |
| `TOOL_CALL_*` | Automatic + enriched | See table above |

The `<agent_metadata>` self-report envelope is stripped server-side (`AgentMetadataStripper` for SSE, `strip_agent_metadata_text` for sync) so it never reaches the UI. It is parsed only for backfilling confidence on replayed checkpoints from before the parallel judge rolled out.

## Feedback endpoint

Not implemented. PostgreSQL is available when we decide to persist user feedback — no schema changes needed to add it.

## Key design decisions

1. **Finalize node, not middleware.** Execution metadata is computed in one graph node that runs on every termination path. Keeps the streaming layer dumb, keeps tests focused on a single function, and makes the computation inspectable as a normal LangGraph node in Phoenix traces.
2. **Layered signal derivation.** Confidence / grounding always have a value even when the judge is disabled, times out, or errors. The `confidence_reason` field makes the source explicit for debugging.
3. **Retrieval vs generation latency.** `retrieval_latency_ms` is the sum of tool-batch elapsed times (accumulated via the `accumulate_latency` reducer); `generation_latency_ms = total − retrieval`. Per-tool `latency_ms` in each `TOOL_CALL_RESULT` provides finer granularity when needed.
4. **Intent = tool display name.** Zero extra LLM cost, zero maintenance. Adding a new tool with a `display_name` automatically creates a new intent label.
5. **Confidence thresholds in config.** Tunable without code changes from observed production data.
6. **No per-tool `source_count`.** Tool outputs are heterogeneous; aggregate `source_count` is the reliable signal.
