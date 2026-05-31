# Quickstart: RAG Evaluation Pipeline

**Feature**: [spec.md](spec.md) | **Plan**: [plan.md](plan.md)
**Date**: 2026-02-11

## Prerequisites

1. **Phoenix running** - Evaluation results are stored in Phoenix
   ```bash
   make phoenix-up
   # Verify at http://localhost:6006
   ```

2. **RAG traces in Phoenix** - Run some queries to generate traces
   ```bash
   make agent-real
   make chat
   # Ask a few questions
   ```

3. **LLM API access** - Evaluators need LLM access
   ```bash
   # OpenAI (recommended for evaluation)
   export OPENAI_API_KEY=sk-...

   # Or Vertex AI (existing config)
   # Uses existing GOOGLE_CLOUD_PROJECT
   ```

---

## Installation

Add evaluation dependencies to your environment:

```bash
# Install evaluation extras
uv sync --extra evaluation

# Or add manually to pyproject.toml
# [project.optional-dependencies]
# evaluation = [
#     "arize-phoenix-client>=1.0.0",
#     "phoenix-evals>=0.5.0",
#     "ragas>=0.4.0",
# ]
```

---

## Quick Start: Batch Evaluation

### 1. Run batch evaluation on recent traces

```bash
# Evaluate last 24 hours of traces
uv run python scripts/run_batch_evaluation.py

# Evaluate last 48 hours with specific evaluators
uv run python scripts/run_batch_evaluation.py \
    --hours 48 \
    --evaluators hallucination,qa \
    --metrics faithfulness
```

### 2. View results in Phoenix

Open http://localhost:6006 and navigate to your project's traces. Each trace will have evaluation annotations showing scores from each evaluator.

### 3. Filter traces by evaluation results

In Phoenix UI search bar:
```
evals['hallucination'].label == 'hallucinated'
evals['faithfulness'].score < 0.5
```

---

## Quick Start: Golden Dataset Creation

### 1. Generate synthetic Q&A pairs

```bash
# Generate from knowledge base documents
uv run python scripts/generate_synthetic_dataset.py \
    --docs ./knowledge_base \
    --count 200

# Output: data/silver/generated.jsonl
```

### 2. Curate samples interactively

```bash
# Start interactive curation CLI
uv run python scripts/curate_dataset.py

# For each sample:
# - Review question and expected answer
# - [a] Approve with category
# - [r] Reject with reason
# - [s] Skip for later
# - [q] Quit and save progress
```

### 3. Upload to Phoenix

```bash
# Upload curated dataset
uv run python scripts/upload_dataset_to_phoenix.py \
    --name gold-dataset-v1 \
    --validate

# View at http://localhost:6006 → Datasets tab
```

---

## Configuration

### Environment Variables

```bash
# Phoenix connection (uses existing observability config)
OBSERVABILITY__ENDPOINT=http://localhost:6006/v1/traces
OBSERVABILITY__PROJECT_NAME=retrieval-agent

# LLM for evaluations
OPENAI_API_KEY=sk-...  # Recommended for eval
# Or use existing Vertex AI config

# Optional: Override default model
EVALUATION_MODEL=gpt-4o-mini
```

### Default Settings

| Setting | Default | Description |
|---------|---------|-------------|
| Time window | 24 hours | Traces to evaluate |
| Concurrency | 10 | Max concurrent evaluations |
| Model | gpt-4o-mini | LLM for evaluators |
| Target samples | 200 | Synthetic generation target |

---

## Example Workflows

### Workflow A: Daily Quality Check

```bash
# Add to cron or CI pipeline
uv run python scripts/run_batch_evaluation.py \
    --hours 24 \
    --evaluators hallucination,qa,relevance \
    --metrics faithfulness,answer_relevancy

# Check for quality issues
# In Phoenix: filter by evals['hallucination'].label == 'hallucinated'
```

### Workflow B: Create Test Dataset for New KB

```bash
# 1. Generate samples from new knowledge base
uv run python scripts/generate_synthetic_dataset.py \
    --docs ./new_knowledge_base \
    --count 250 \
    --output data/silver/new_kb.jsonl

# 2. Curate samples
uv run python scripts/curate_dataset.py \
    --silver data/silver/new_kb.jsonl \
    --gold data/gold/new_kb.jsonl

# 3. Upload for experiments
uv run python scripts/upload_dataset_to_phoenix.py \
    --gold data/gold/new_kb.jsonl \
    --name new-kb-gold-v1
```

### Workflow C: Evaluate Specific Traces

```python
# Programmatic evaluation for testing
from retrieval_agent.evaluation.batch_runner import BatchRunner
from retrieval_agent.evaluation.data_model import EvaluationConfig, RAGSample

# Create samples directly
samples = [
    RAGSample(
        question="What is the billing cycle?",
        answer="Billing occurs monthly on the 1st.",
        retrieved_contexts=["Billing is processed on the first day of each month..."],
    ),
]

# Run evaluation
config = EvaluationConfig(
    phoenix_evaluators=["hallucination"],
    ragas_metrics=["faithfulness"],
)
runner = BatchRunner(config)
results = await runner.run_on_samples(samples)

for result in results:
    print(f"{result.evaluator_type}: {result.score:.2f}")
```

---

## Troubleshooting

### "No traces found"

- Verify Phoenix is running: `curl http://localhost:6006/health`
- Check project name matches: `--project retrieval-agent`
- Widen time window: `--hours 48`

### "Rate limit exceeded"

- Reduce concurrency: `--concurrency 5`
- Switch to smaller model: `--model gpt-4o-mini`

### "Missing required field"

Some traces may be missing fields needed for evaluation:
- Hallucination evaluator needs: question, answer, context
- Traces without retrieval results will be skipped

Check logs for specific traces that were skipped.

### "Phoenix connection refused"

```bash
# Start Phoenix
make phoenix-up

# Verify endpoint
echo $OBSERVABILITY__ENDPOINT
# Should be http://localhost:6006/v1/traces
```

---

## Directory Structure After Setup

```
data/
├── silver/
│   └── generated.jsonl      # Synthetic samples (pending curation)
└── gold/
    └── curated.jsonl        # Approved samples

# JSONL format (one JSON object per line):
{"id": "...", "question": "...", "expected_answer": "...", "status": "approved", ...}
```

---

## Next Steps

- **Run experiments**: Use Phoenix experiments to compare RAG configurations
- **Set up alerts**: Monitor evaluation scores for quality regression
- **Expand dataset**: Generate more samples from additional documents
- **Custom evaluators**: Extend evaluator wrappers for domain-specific checks

See [plan.md](plan.md) for full implementation details.
