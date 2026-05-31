# Data Model: Observability & Evaluation Platform

**Feature**: 007-observability-eval-platform
**Date**: 2026-04-03

## Entities

### OnlineEvalConfig

Configuration for background evaluation after each synchronous query.

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `enabled` | `bool` | `False` | Whether background evaluation is active |
| `sample_rate` | `float` | `1.0` | Fraction of queries to evaluate (0.0 = none, 1.0 = all) |
| `phoenix_evaluators` | `list[str]` | `["hallucination"]` | Phoenix evaluators to run |
| `ragas_metrics` | `list[str]` | `["answer_relevancy"]` | RAGAS metrics to run |
| `concurrency` | `int` | `3` | Max concurrent eval LLM calls per query |
| `model` | `str` | `""` | Eval model override (empty = read from evaluation.yaml / LLM_MODEL) |

**Validation rules**:
- `sample_rate` must be in range [0.0, 1.0]
- `concurrency` must be >= 1
- `phoenix_evaluators` entries must be valid evaluator names
- `ragas_metrics` entries must be valid metric names

**Environment variable prefix**: `ONLINE_EVAL__` (e.g., `ONLINE_EVAL__ENABLED=true`)

**Relationship**: Nested within the main application `Settings` class alongside existing config sections (generation, retrieval, observability, etc.)

---

### RAGSample (existing — reused)

Evaluation input data extracted from a completed query. Already defined in `src/retrieval_agent/evaluation/data_model.py`.

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `question` | `str` | Yes | User's original query |
| `answer` | `str` | Yes | Agent's response |
| `retrieved_contexts` | `list[str]` | No (default `[]`) | Content from retrieved documents |
| `reference_answer` | `str \| None` | No | Ground truth answer (for batch eval) |
| `reference_contexts` | `list[str] \| None` | No | Ground truth contexts (for batch eval) |
| `source_span_id` | `str \| None` | No | Phoenix span ID for annotation linking |

**Used by**: Online eval (FR-001), batch eval (existing), golden dataset entries (FR-024)

---

### EvaluationResult (existing — reused)

Result of a single evaluator/metric run. Already defined in `src/retrieval_agent/evaluation/data_model.py`.

| Field | Type | Description |
|-------|------|-------------|
| `span_id` | `str` | Target span for annotation |
| `evaluator_type` | `str` | Evaluator name (e.g., "hallucination") |
| `display_name` | `str` | Human-readable name |
| `score` | `float \| None` | Numeric score |
| `label` | `str \| None` | Categorical label |
| `explanation` | `str \| None` | Reasoning text |
| `model_used` | `str` | LLM model that produced the evaluation |
| `score_interpretation` | `str` | How to read the score |

**Relationship**: One-to-many from RAGSample to EvaluationResult (one sample produces multiple results, one per evaluator)

---

### GoldenDatasetEntry

A single test case in a golden dataset file.

| Field | Type | Required | Description |
|-------|------|----------|-------------|
| `question` | `str` | Yes | The test query |
| `expected_tool_path` | `str` | Yes | Expected tool type: "sql", "graph", "lra", "direct" |
| `reference_answer` | `str \| None` | No | Optional ground truth answer |
| `tags` | `list[str]` | No (default `[]`) | Classification tags (e.g., "rates", "senior") |
| `version` | `str` | Yes | Dataset version identifier (e.g., "gold-v1") |

**Validation rules**:
- `expected_tool_path` must be one of: "sql", "graph", "lra", "direct"
- `version` must match pattern `gold-v\d+` or `gold-v\d+-<category>`

**Storage**: JSONL files in `data/golden/` (local) and GCS bucket (remote)

**Relationship**: A golden dataset is a collection of GoldenDatasetEntry objects stored as one entry per line in a JSONL file.

---

### TraceMetadata

Structured metadata attributes added to each agent trace span. Not a stored entity — these are OpenTelemetry span attributes set at runtime.

| Attribute | Type | Set In | Description |
|-----------|------|--------|-------------|
| `retrieval_agent.model.generation` | `str` | Agent node | Full LLM model identifier |
| `retrieval_agent.model.temperature` | `float` | Agent node | Generation temperature |
| `retrieval_agent.model.max_tokens` | `int` | Agent node | Max output tokens |
| `retrieval_agent.feature.reflection_enabled` | `bool` | Graph compilation | Whether reflect node is active |
| `retrieval_agent.feature.max_tool_rounds` | `int` | Graph compilation | Max tool iteration budget |
| `retrieval_agent.config.prompt_hash` | `str` | Finalize node | SHA-256 prefix (8 chars) of system prompt |
| `retrieval_agent.config.settings_hash` | `str` | Finalize node | SHA-256 prefix (8 chars) of key settings |
| `retrieval_agent.execution.tool_sequence` | `str` | Finalize node | JSON array of tool names called |
| `retrieval_agent.execution.tool_rounds` | `int` | Finalize node | Number of tool rounds executed |
| `retrieval_agent.execution.confidence` | `str` | Finalize node | Confidence level |
| `retrieval_agent.tool.error_reason` | `str` | Tool node | Structured error reason on failure spans |

**Relationship**: Attributes are set on individual spans within a trace. Phoenix indexes them for filtering and querying.

---

## Entity Relationships

```text
Query Request
    │
    ├──► Agent Trace (with TraceMetadata attributes)
    │       │
    │       ├──► Tool Spans (with error_reason attribute on failure)
    │       │
    │       └──► Annotations (from EvaluationResult, via ResultLogger)
    │
    └──► RAGSample (extracted from graph state)
            │
            └──► EvaluationResult[] (one per evaluator/metric)

Golden Dataset (JSONL file)
    │
    └──► GoldenDatasetEntry[] (one per line)
            │
            └──► Used by golden_query_suite.py and acceptance gates
```

## State Transitions

### Online Evaluation Lifecycle

```text
Query arrives → Graph executes → Response returned to user
                                        │
                                        ▼
                              Background task created
                                        │
                                        ▼
                              RAGSample extracted from state
                                        │
                                        ▼
                              Sampling check (random vs sample_rate)
                                   │           │
                                   ▼           ▼
                              [sampled]    [not sampled → end]
                                   │
                                   ▼
                              Evaluators + metrics run (with suppress_tracing)
                                   │
                                   ▼
                              Results logged as annotations → end
                              (or failure logged → end)
```

### Golden Dataset Lifecycle

```text
Create JSONL file (data/golden/)
    │
    ├──► Upload to GCS (versioned: gold-v{N}-{category}.jsonl)
    │
    ├──► Upload to Phoenix (for interactive experiments)
    │
    └──► Load in golden_query_suite.py (for acceptance gates)
```
