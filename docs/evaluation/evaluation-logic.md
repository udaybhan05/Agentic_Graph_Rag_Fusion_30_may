# RAG Evaluation Pipeline

The Retrieval Agent includes a comprehensive evaluation pipeline that integrates with Phoenix for automated RAG quality measurement.

## Overview

```mermaid
flowchart LR
    subgraph Evaluation["Batch Evaluation"]
        T[Phoenix Traces] --> F[TraceFetcher]
        F --> E[Evaluators]
        E --> R[ResultLogger]
        R --> P[Phoenix Annotations]
    end

    subgraph Dataset["Golden Dataset"]
        D[Documents] --> G[SyntheticGenerator]
        G --> S[Silver Samples]
        S --> C[DatasetCurator]
        C --> Gold[Gold Dataset]
        Gold --> U[PhoenixUploader]
    end

    style Evaluation fill:#e3f2fd,stroke:#2196f3
    style Dataset fill:#fff3e0,stroke:#ff9800
```

## Installation

```bash
# Install evaluation dependencies
uv sync --extra evaluation
```

## Available Evaluators & Metrics

| Type | Name | What It Measures |
|------|------|------------------|
| **Phoenix** | `hallucination` | Whether answer contains unsupported claims |
| **Phoenix** | `qa` | Answer correctness given context |
| **Phoenix** | `relevance` | Context relevance to query |
| **RAGAS** | `faithfulness` | Answer grounded in context |
| **RAGAS** | `answer_relevancy` | Answer addresses the question |
| **RAGAS** | `context_precision` | Retrieved context is relevant |
| **RAGAS** | `context_recall` | All needed context was retrieved |

### Signal coverage at a glance

```mermaid
flowchart LR
    subgraph Need["Evidence needed"]
        N1["needs retrieval context"]
        N2["Q + A only"]
        N3["needs reference answer"]
    end

    subgraph Suite["Evaluator / Metric"]
        S1[hallucination]
        S2[qa]
        S3[relevance]
        S4[faithfulness]
        S5[answer_relevancy]
        S6[context_precision]
        S7[context_recall]
    end

    N1 --> S1
    N1 --> S2
    N1 --> S3
    N1 --> S4
    N2 --> S5
    N3 --> S6
    N3 --> S7

    style N1 fill:#fff7ed,stroke:#c2410c,color:#7c2d12
    style N2 fill:#ecfdf5,stroke:#059669,color:#064e3b
    style N3 fill:#fef3c7,stroke:#d97706,color:#78350f
```

### Per-surface rubric map

```mermaid
flowchart TB
    G[judge_golden.yaml] --> R[run_per_surface_eval.py]
    R -->|LiteLLM judge| Gate[conversational_gate rubric]
    R -->|LiteLLM judge| ATD[agent_tool_decision rubric]
    R -->|LiteLLM judge| AP[analyze_and_plan rubric]
    R -->|LiteLLM judge| SR[finalize_self_report rubric]
    R -->|LiteLLM judge| JG[judge_grounding rubric]
    Gate & ATD & AP & SR & JG --> REP["Markdown reports / tests/golden/results/<timestamp>/"]

    V[run_vertex_eval.py] -.Vertex twin.-> Gate
    V -.Vertex twin.-> ATD
    V -.Vertex twin.-> AP
    V -.Vertex twin.-> SR
    V -.Vertex twin.-> JG

    style G fill:#1e40af,color:#fff,stroke:#1e3a8a
    style REP fill:#6d28d9,color:#fff,stroke:#5b21b6
    style V fill:#0f766e,color:#fff,stroke:#134e4a
```

## Quick Start: Batch Evaluation

Run evaluators on recent Phoenix traces:

```bash
# Evaluate last 24 hours (default)
uv run python scripts/run_batch_evaluation.py

# Evaluate last 48 hours with specific evaluators
uv run python scripts/run_batch_evaluation.py \
    --hours 48 \
    --evaluators hallucination,qa \
    --metrics faithfulness

# Dry run to see trace count
uv run python scripts/run_batch_evaluation.py --dry-run
```

Results are logged back to Phoenix as span annotations, viewable in the UI.

## Quick Start: Golden Dataset Creation

Create a curated test dataset for systematic evaluation:

```bash
# 1. Generate synthetic Q&A from documents
uv run python scripts/generate_synthetic_dataset.py \
    --docs ./knowledge_base \
    --count 200

# 2. Curate samples interactively
uv run python scripts/curate_dataset.py
# [a] approve, [r] reject, [s] skip, [q] quit

# 3. Upload to Phoenix for experiments
uv run python scripts/upload_dataset_to_phoenix.py \
    --name gold-dataset-v1 \
    --validate
```

## Programmatic API

```python
from retrieval_agent.evaluation import (
    BatchRunner,
    EvaluationConfig,
    RAGSample,
    EvaluatorFactory,
    MetricFactory,
)

# Create config
config = EvaluationConfig(
    phoenix_evaluators=["hallucination", "qa"],
    ragas_metrics=["faithfulness", "answer_relevancy"],
    concurrency=10,
)

# Run batch evaluation on Phoenix traces
runner = BatchRunner(config)
batch = await runner.run()
print(f"Evaluated {batch.total_traces} traces, {batch.completion_rate:.0%} success")

# Or evaluate specific samples
samples = [
    RAGSample(
        question="What billing plans exist?",
        answer="We offer monthly and annual plans.",
        retrieved_contexts=["Billing plans: monthly ($10), annual ($100)..."],
    ),
]
results = await runner.run_on_samples(samples)
for r in results:
    print(f"{r.evaluator_type}: {r.score:.2f}")
```

## CLI Reference

| Script | Purpose | Key Flags |
|--------|---------|-----------|
| `run_batch_evaluation.py` | Evaluate Phoenix traces | `--hours`, `--evaluators`, `--metrics`, `--dry-run` |
| `run_per_surface_eval.py` | Golden-set eval over the 5 LLM surfaces | `--surface`, `--model`, `--reasoning-effort`, `--concurrency` |
| `run_vertex_eval.py` | Vertex AI PointwiseMetric twin of per-surface eval | `--surface`, `--model`, `--reasoning-effort`, `--concurrency` |
| `eval_full.py` | Orchestrator: traces + batch + (optionally) surfaces + vertex | `--with-surfaces`, `--skip-surfaces`, `--skip-vertex` |
| `generate_synthetic_dataset.py` | Generate Q&A pairs | `--docs`, `--count`, `--output` |
| `curate_dataset.py` | Interactive curation | `--silver`, `--gold`, `--reviewer` |
| `upload_dataset_to_phoenix.py` | Upload to Phoenix | `--name`, `--validate`, `--replace` |

## Viewing Results in Phoenix

After running batch evaluation:

1. Open Phoenix UI at http://localhost:6006
2. Navigate to your project's traces
3. Each trace shows evaluation annotations with scores
4. Filter by evaluation results:
   ```
   evals['hallucination'].label == 'hallucinated'
   evals['faithfulness'].score < 0.5
   ```

## Best Practices

1. **Start with Phoenix evaluators** - They're faster and don't require ground truth
2. **Use RAGAS metrics for deeper analysis** - When you have reference answers
3. **Create golden datasets** - For reproducible regression testing
4. **Run evaluations in CI** - Catch quality regressions early
5. **Monitor trends** - Track evaluation scores over time in Phoenix
