# Observability Platform — Diagrams

Visual companion to [`OBSERVABILITY_EVALUATION_GUIDE.md`](evaluation-guide.md) and [`observability.md`](agent-execution-meta.md). Same content, different angle.

## 1. Request & eval flow

```mermaid
flowchart LR
    Client(["Client"])
    Route["query / copilot route"]
    Graph["LangGraph workflow"]
    Phoenix[("Phoenix project / retrieval-agent")]
    Online["online eval / create_task"]
    EvalPhoenix[("Phoenix project / retrieval-agent-eval")]
    Logger["ResultLogger / span annotations"]

    Client -->|POST| Route
    Route -->|"capture span_id / → ainvoke"| Graph
    Graph -->|spans + attributes| Phoenix
    Route -->|X-Trace-ID header| Client
    Route -.->|sample → schedule| Online
    Online -->|suppress_tracing| Online
    Online --> Logger
    Logger -->|annotations by span_id| Phoenix

    Scripts["Batch scripts"]
    Scripts -->|"OBSERVABILITY__PROJECT_NAME=retrieval-agent-eval"| EvalPhoenix

    style Phoenix fill:#1e40af,color:#fff,stroke:#1e3a8a
    style EvalPhoenix fill:#6d28d9,color:#fff,stroke:#5b21b6
    style Online fill:#0f766e,color:#fff,stroke:#134e4a
    style Logger fill:#b45309,color:#fff,stroke:#92400e
```

Key rules:
- Online eval runs as a **fire-and-forget task** after the response is sent; user latency is never affected.
- Online eval wraps work in `suppress_tracing()` so judge LLM calls don't pollute the agent project.
- All offline / batch scripts write to a separate Phoenix project via `OBSERVABILITY__PROJECT_NAME`.

Batch scripts referenced above:

| Script | Purpose |
|---|---|
| `scripts/run_batch_evaluation.py` | Replays Phoenix traces, scores them, writes span annotations |
| `scripts/run_per_surface_eval.py` | LLM-as-judge rubrics across all five LLM surfaces |
| `scripts/golden_query_suite.py` | Golden query regression suite (smoke + perf) |

## 2. Span attributes written per node

```mermaid
flowchart LR
    subgraph agent["agent span"]
        A1[model.generation]
        A2[model.temperature · max_tokens]
        A3[feature.max_tool_rounds]
        A4[cache.read · created_input_tokens]
    end
    subgraph tool["tool span (per call)"]
        T1[tool.&lt;name&gt;.latency_ms]
        T2[tool.&lt;name&gt;.result_length_chars]
        T3[tool.&lt;name&gt;.category]
        T4[tool.&lt;name&gt;.error_reason]
    end
    subgraph judge["judge span"]
        J1[judge.model]
        J2[judge.verdict_source]
        J3[judge.latency_ms]
    end
    subgraph finalize["finalize span (KPIs)"]
        F1[execution.tool_sequence · tool_rounds]
        F2[execution.confidence · confidence_score · confidence_reason]
        F3[execution.grounding · intent_label]
        F4[execution.total / retrieval / generation _latency_ms]
        F5[execution.input / output / total _tokens]
        F6[execution.gate_classification · judge_skip_reason]
        F7[config.prompt_hash · settings_hash]
    end

    style agent fill:#eff6ff,stroke:#2563eb,color:#1e3a5f
    style tool fill:#fff7ed,stroke:#c2410c,color:#7c2d12
    style judge fill:#f3f4f6,stroke:#374151,color:#1f2937
    style finalize fill:#faf5ff,stroke:#7c3aed,color:#4c1d95
```

Full attribute reference (exact types and values):

| Node | Attribute | Description |
|---|---|---|
| agent | `retrieval_agent.model.generation` | LLM model string, e.g. `vertex_ai/claude-sonnet-4-6` |
| agent | `retrieval_agent.model.temperature` | Temperature |
| agent | `retrieval_agent.model.max_tokens` | Max tokens |
| agent | `retrieval_agent.feature.max_tool_rounds` | Tool iteration budget |
| agent | `retrieval_agent.cache.read_input_tokens` | Anthropic prompt-cache read (when enabled) |
| agent | `retrieval_agent.cache.created_input_tokens` | Anthropic prompt-cache write |
| tool | `retrieval_agent.tool.<name>.latency_ms` | Per-tool latency |
| tool | `retrieval_agent.tool.<name>.result_length_chars` | Output size |
| tool | `retrieval_agent.tool.<name>.category` | Tool registry category |
| tool | `retrieval_agent.tool.<name>.error_reason` | Only on failure |
| judge | `retrieval_agent.judge.model` | Primary judge model |
| judge | `retrieval_agent.judge.verdict_source` | `primary`, `fallback`, `deterministic`, `skipped` |
| judge | `retrieval_agent.judge.latency_ms` | Verdict latency |
| finalize | `retrieval_agent.execution.tool_sequence` | JSON list of tools called in order |
| finalize | `retrieval_agent.execution.tool_rounds` | Tool rounds completed |
| finalize | `retrieval_agent.execution.confidence` | Confidence label |
| finalize | `retrieval_agent.execution.confidence_score` | Float 0.0–1.0 |
| finalize | `retrieval_agent.execution.confidence_reason` | `judge`, `deterministic_fallback`, `agent_metadata_tag` |
| finalize | `retrieval_agent.execution.grounding` | Grounding label |
| finalize | `retrieval_agent.execution.intent_label` | Zero-cost intent |
| finalize | `retrieval_agent.execution.total_latency_ms` | Total latency |
| finalize | `retrieval_agent.execution.retrieval_latency_ms` | Sum of tool elapsed |
| finalize | `retrieval_agent.execution.generation_latency_ms` | Total − retrieval |
| finalize | `retrieval_agent.execution.input_tokens` / `.output_tokens` / `.total_tokens` | LLM tokens |
| finalize | `retrieval_agent.execution.gate_classification` | `conversational` or `substantive` |
| finalize | `retrieval_agent.execution.judge_skip_reason` | `disabled`, `conversational_gate`, `empty_answer`, `zero_rounds`, `timeout`, `error` |
| finalize | `retrieval_agent.config.prompt_hash` | SHA-256[0:8] of rendered system prompt |
| finalize | `retrieval_agent.config.settings_hash` | SHA-256[0:8] of effective model + temperature |

## 3. Project separation

```mermaid
flowchart LR
    subgraph Agent["Agent process"]
        Route["query / copilot route"]
        Online["Online eval / suppress_tracing"]
    end

    subgraph Batch["Batch / offline scripts"]
        BE["run_batch_evaluation.py"]
        PS["run_per_surface_eval.py"]
        VX["run_vertex_eval.py"]
        GS["golden_query_suite.py"]
    end

    subgraph Phoenix["Phoenix"]
        Prod[("retrieval-agent / agent spans + annotations")]
        EvalP[("retrieval-agent-eval / batch eval LLM spans")]
    end

    Route -->|auto-instrumentation| Prod
    Online -->|annotations only| Prod
    BE & PS & VX & GS -->|OBSERVABILITY__PROJECT_NAME| EvalP

    style Prod fill:#1e40af,color:#fff,stroke:#1e3a8a
    style EvalP fill:#6d28d9,color:#fff,stroke:#5b21b6
    style Online fill:#0f766e,color:#fff,stroke:#134e4a
```

## 4. Dataset & acceptance gate flow

```mermaid
flowchart LR
    Jsonl["gold-v1-e2e.jsonl"]
    GCS[("GCS bucket")]
    Suite["golden_query_suite.py"]
    Gates["_check_acceptance_gates"]

    Jsonl <-->|upload / download| GCS
    Jsonl --> Suite
    Suite --> Gates
    Gates -->|"pass ratio ≥ threshold / p95 latency ≤ max / confidence coverage ≥ min"| Deploy(["CI passes → deploy"])

    style GCS fill:#1e40af,color:#fff,stroke:#1e3a8a
    style Gates fill:#b45309,color:#fff,stroke:#92400e
    style Deploy fill:#059669,color:#fff,stroke:#065f46
```

See [`evaluation/PIPELINE_USAGE.md`](../evaluation/pipeline-usage.md) for how to run each script.
