# Research: RAG Evaluation Pipeline

**Feature**: [spec.md](spec.md) | **Plan**: [plan.md](plan.md)
**Date**: 2026-02-11

## Executive Summary

This document consolidates research findings for implementing the RAG Evaluation Pipeline. All technical unknowns have been resolved through documentation review and API exploration.

---

## 1. Phoenix LLM-as-Judge Evaluators

### Decision
Use `phoenix-evals` package with `HallucinationEvaluator`, `QAEvaluator`, and `RelevanceEvaluator`.

### Rationale
- Phoenix evaluators are pre-built, tested, and maintained
- Direct integration with Phoenix tracing system
- Returns structured results (score 0.0-1.0, label, explanation)
- Supports multiple LLM providers via `LLM` class

### API Pattern
```python
from phoenix.evals import HallucinationEvaluator, QAEvaluator, RelevanceEvaluator, LLM

# Create LLM instance (supports openai, anthropic, vertex, etc.)
llm = LLM(provider="openai", model="gpt-4o-mini")

# Create evaluators
hallucination_eval = HallucinationEvaluator(llm=llm)
qa_eval = QAEvaluator(llm=llm)
relevance_eval = RelevanceEvaluator(llm=llm)

# Evaluate (input dict with required fields)
eval_input = {
    "input": "user question",
    "output": "generated answer",
    "context": "retrieved context",  # required for hallucination/relevance
}
result = hallucination_eval(eval_input)
# result[0].score (0.0 or 1.0), result[0].label ("hallucinated"/"factual")
```

### Required Fields by Evaluator
| Evaluator | Required Fields |
|-----------|----------------|
| HallucinationEvaluator | `input`, `output`, `context` |
| QAEvaluator | `input`, `output` |
| RelevanceEvaluator | `input`, `context` |

### Alternatives Considered
- **Custom prompts with Instructor**: More flexible but requires prompt engineering and maintenance
- **LangChain evaluators**: Less integrated with Phoenix tracing system

---

## 2. RAGAS Metrics (v0.4+)

### Decision
Use RAGAS v0.4+ with `SingleTurnSample` schema and async `.ascore()` API.

### Rationale
- Industry-standard RAG evaluation metrics
- Async API enables concurrent evaluation
- Clear separation between sample schema and metric computation
- Well-documented with active maintenance

### API Pattern
```python
from ragas.dataset_schema import SingleTurnSample
from ragas.metrics import Faithfulness, AnswerRelevancy
from ragas.metrics.collections import ContextPrecision, ContextUtilization
from ragas.llms import llm_factory
from ragas.embeddings.base import embedding_factory

# Create LLM and embeddings (required for some metrics)
llm = llm_factory("gpt-4o-mini", client=openai_client)
embeddings = embedding_factory("openai", model="text-embedding-3-small", client=openai_client)

# Create sample
sample = SingleTurnSample(
    user_input="When was the first super bowl?",
    response="The first superbowl was held on Jan 15, 1967",
    retrieved_contexts=["The First AFL-NFL World Championship Game was..."],
    reference="January 15, 1967",  # optional ground truth
)

# Create and run metrics
faithfulness = Faithfulness(llm=llm)
answer_relevancy = AnswerRelevancy(llm=llm, embeddings=embeddings)

score = await faithfulness.single_turn_ascore(sample)  # Returns float 0.0-1.0
```

### Metric Requirements
| Metric | Required Fields | Optional |
|--------|-----------------|----------|
| Faithfulness | `response`, `retrieved_contexts` | - |
| AnswerRelevancy | `user_input`, `response` | - |
| ContextPrecision | `user_input`, `retrieved_contexts` | `reference` |
| ContextRecall | `user_input`, `retrieved_contexts`, `reference` | - |

### Note on ContextPrecision vs ContextUtilization
- **ContextPrecision**: Requires ground truth reference answer
- **ContextUtilization**: Uses generated response instead of reference (no ground truth needed)

For batch evaluation without ground truth, use `ContextUtilization` instead of `ContextPrecision`.

### Alternatives Considered
- **DeepEval**: Less mature, fewer community examples
- **TruLens**: Heavier dependency, less focused on RAG

---

## 3. Phoenix Traces API

### Decision
Use `phoenix.Client()` with `SpanQuery` DSL for fetching traces.

### Rationale
- Native integration with existing Phoenix setup
- Powerful filtering with Python boolean expressions
- Time-windowed queries for batch processing
- Returns pandas DataFrames for easy processing

### API Pattern
```python
import phoenix as px
from phoenix.trace.dsl import SpanQuery
from datetime import datetime, timedelta

px_client = px.Client()

# Query traces from last 24 hours
start = datetime.now() - timedelta(hours=24)

# Query for RAG traces (retriever + LLM spans)
query = SpanQuery().where(
    "span_kind == 'CHAIN' and parent_id is None"  # Root spans
).select(
    span_id="context.span_id",
    input="input.value",
    output="output.value",
)

# Execute with time filter
df = px_client.query_spans(query, start_time=start, project_name="retrieval-agent")

# Get retrieved documents for each trace
retriever_query = SpanQuery().where(
    "span_kind == 'RETRIEVER'"
).select(
    parent_id="parent_id",
).explode(
    "retrieval.documents",
    reference="document.content",
)
```

### Key Capabilities
- Filter by span kind, attributes, evaluation results
- Time-windowed queries (`start_time`, `end_time`)
- Project-specific queries (`project_name` parameter)
- Join parent/child spans for complete RAG context

---

## 4. Phoenix Datasets API

### Decision
Use `phoenix.Client().datasets.create_dataset()` for uploading curated datasets.

### Rationale
- Direct integration with Phoenix experiments feature
- Supports arbitrary metadata per sample
- Enables versioning through dataset naming conventions

### API Pattern
```python
from phoenix.client import Client

px_client = Client()

# Create dataset from objects
dataset = px_client.datasets.create_dataset(
    name="gold-dataset-v1",
    inputs=[
        {"question": "What is X?", "context": "X is..."},
        {"question": "How does Y work?", "context": "Y works by..."},
    ],
    outputs=[
        {"answer": "X is...", "category": "factual"},
        {"answer": "Y works...", "category": "procedural"},
    ],
    metadata={"version": "1.0", "created_by": "curation-script"},
)
```

### Versioning Strategy
- Include version in dataset name: `gold-dataset-v1`, `gold-dataset-v2`
- Or use timestamp: `gold-dataset-2026-02-11`
- Store metadata for traceability

---

## 5. RAGAS TestsetGenerator

### Decision
Use `ragas.testset.TestsetGenerator` with `default_query_distribution`.

### Rationale
- Automated Q&A generation from documents
- Configurable query complexity distribution
- Integrates with existing LLM infrastructure

### API Pattern
```python
from ragas.testset import TestsetGenerator
from ragas.testset.synthesizers import default_query_distribution
from langchain_core.documents import Document

# Prepare documents
documents = [
    Document(page_content="...", metadata={"source": "doc1.pdf"}),
    Document(page_content="...", metadata={"source": "doc2.pdf"}),
]

# Create generator with knowledge graph
generator = TestsetGenerator(
    llm=generator_llm,
    embedding_model=embedding_model,
)

# Define query distribution (simple, reasoning, multi-hop)
query_distribution = default_query_distribution(generator_llm)
# Returns: [(SingleHopSpecificQuerySynthesizer, 0.5),
#           (MultiHopAbstractQuerySynthesizer, 0.25),
#           (MultiHopSpecificQuerySynthesizer, 0.25)]

# Generate testset
testset = generator.generate(
    documents=documents,
    testset_size=200,
    query_distribution=query_distribution,
)

# Convert to pandas for processing
df = testset.to_pandas()
# Columns: user_input, reference, retrieved_contexts, synthesizer_name
```

### Document Loading
Use existing document loaders from the knowledge base, or load from local files:
```python
from langchain_community.document_loaders import DirectoryLoader, TextLoader

loader = DirectoryLoader("./docs", glob="**/*.md", loader_cls=TextLoader)
documents = loader.load()
```

---

## 6. LLM Configuration Integration

### Decision
Reuse existing `LiteLLM` configuration from `src/retrieval_agent/generation/llm.py`.

### Rationale
- Consistent LLM provider configuration across the system
- Leverages existing authentication (Vertex AI, OpenAI, etc.)
- Cost tracking via existing observability

### Integration Pattern
```python
from retrieval_agent.core.config import get_settings
from phoenix.evals import LLM as PhoenixLLM

settings = get_settings()

# Map LiteLLM model string to Phoenix LLM
# LiteLLM format: "vertex_ai/gemini-2.5-flash" or "gpt-4o-mini"
model_string = settings.generation.model

if model_string.startswith("vertex_ai/"):
    provider = "vertex"
    model = model_string.replace("vertex_ai/", "")
elif model_string.startswith("gpt-"):
    provider = "openai"
    model = model_string
else:
    provider = "openai"  # default
    model = model_string

phoenix_llm = PhoenixLLM(provider=provider, model=model)
```

---

## 7. Async Concurrency Strategy

### Decision
Use `asyncio.Semaphore` for configurable concurrency with `asyncio.gather()`.

### Rationale
- Built-in Python async primitives
- Matches existing patterns in `src/retrieval_agent/graph/nodes/retrieve.py`
- Easy to configure via settings

### Implementation Pattern
```python
import asyncio
from typing import Callable, TypeVar

T = TypeVar("T")

async def run_with_concurrency(
    tasks: list[Callable[[], T]],
    max_concurrent: int = 10,
) -> list[T | Exception]:
    """Run async tasks with bounded concurrency."""
    semaphore = asyncio.Semaphore(max_concurrent)

    async def bounded_task(task: Callable[[], T]) -> T | Exception:
        async with semaphore:
            try:
                return await task()
            except Exception as e:
                return e

    return await asyncio.gather(*[bounded_task(t) for t in tasks])
```

---

## 8. JSON Lines Storage Format

### Decision
Use standard JSON Lines (.jsonl) format with one JSON object per line.

### Rationale
- Human-readable and debuggable
- Append-friendly (no need to parse entire file)
- Standard format supported by pandas, Phoenix, etc.

### Schema for Silver/Gold Samples
```json
{
  "id": "sample-uuid-here",
  "question": "What billing plans are available?",
  "expected_answer": "The available billing plans are...",
  "context_references": ["doc1.pdf:page5", "doc2.pdf:page12"],
  "category": "factual",
  "difficulty": "simple",
  "status": "approved",
  "rejection_reason": null,
  "created_at": "2026-02-11T10:30:00Z",
  "reviewed_at": "2026-02-11T14:00:00Z"
}
```

### File Naming Convention
```
data/
├── silver/
│   └── generated-2026-02-11.jsonl
└── gold/
    └── curated-2026-02-11.jsonl
```

---

## Summary: All Unknowns Resolved

| Area | Decision | Status |
|------|----------|--------|
| Phoenix Evaluators | Use `phoenix-evals` package | Resolved |
| RAGAS Metrics | Use v0.4+ with `SingleTurnSample` | Resolved |
| Trace Fetching | Use `SpanQuery` DSL with time filtering | Resolved |
| Dataset Upload | Use `Client().datasets.create_dataset()` | Resolved |
| Synthetic Generation | Use `TestsetGenerator` with default distribution | Resolved |
| LLM Configuration | Reuse existing LiteLLM config | Resolved |
| Concurrency | `asyncio.Semaphore` + `gather()` | Resolved |
| Storage Format | JSON Lines (.jsonl) | Resolved |
