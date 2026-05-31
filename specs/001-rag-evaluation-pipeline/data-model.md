# Data Model: RAG Evaluation Pipeline

**Feature**: [spec.md](spec.md) | **Plan**: [plan.md](plan.md)
**Date**: 2026-02-11

## Overview

This document defines the data entities for the RAG Evaluation Pipeline feature. All entities are defined as Pydantic models for runtime validation and serialization.

---

## Core Entities

### 1. EvaluationResult

Represents the result of a single evaluation on a RAG trace.

```python
from pydantic import BaseModel, Field
from datetime import datetime
from typing import Literal

class EvaluationResult(BaseModel):
    """Result of running an evaluator on a single trace."""

    # Identity
    span_id: str = Field(..., description="Phoenix span ID being evaluated")
    evaluator_type: str = Field(..., description="Evaluator name (e.g., 'hallucination', 'faithfulness')")

    # Score
    score: float = Field(..., ge=0.0, le=1.0, description="Evaluation score (0.0-1.0)")
    label: str | None = Field(None, description="Categorical label (e.g., 'factual', 'hallucinated')")
    explanation: str | None = Field(None, description="LLM's reasoning for the score")

    # Metadata
    model_used: str = Field(..., description="LLM model used for evaluation")
    evaluated_at: datetime = Field(default_factory=datetime.utcnow)
    latency_ms: float | None = Field(None, description="Evaluation latency in milliseconds")

    # Error handling
    error: str | None = Field(None, description="Error message if evaluation failed")

    @property
    def succeeded(self) -> bool:
        return self.error is None
```

**Validation Rules**:
- `score` must be in range [0.0, 1.0]
- `span_id` must be a valid Phoenix span identifier
- `evaluator_type` should match configured evaluator names

---

### 2. EvaluationBatch

Represents a collection of evaluations run together.

```python
from pydantic import BaseModel, Field
from datetime import datetime

class EvaluationBatch(BaseModel):
    """A batch of evaluations run together."""

    # Identity
    batch_id: str = Field(..., description="Unique batch identifier")

    # Scope
    start_time: datetime = Field(..., description="Start of trace time window")
    end_time: datetime = Field(..., description="End of trace time window")
    project_name: str = Field(default="retrieval-agent", description="Phoenix project")

    # Configuration
    evaluator_types: list[str] = Field(..., description="Evaluators used in this batch")
    concurrency: int = Field(default=10, ge=1, le=50, description="Max concurrent evaluations")

    # Results
    total_traces: int = Field(default=0, description="Total traces processed")
    successful_evaluations: int = Field(default=0, description="Evaluations completed without error")
    failed_evaluations: int = Field(default=0, description="Evaluations that failed")

    # Timing
    batch_started_at: datetime = Field(default_factory=datetime.utcnow)
    batch_completed_at: datetime | None = Field(None)

    @property
    def completion_rate(self) -> float:
        """Percentage of evaluations that succeeded."""
        total = self.successful_evaluations + self.failed_evaluations
        return self.successful_evaluations / total if total > 0 else 0.0

    @property
    def duration_seconds(self) -> float | None:
        if self.batch_completed_at is None:
            return None
        return (self.batch_completed_at - self.batch_started_at).total_seconds()
```

**State Transitions**:
```
[Created] → [Running] → [Completed]
                     → [Completed with errors]
```

---

### 3. RAGSample

Represents a single RAG interaction for evaluation or testing.

```python
from pydantic import BaseModel, Field
from typing import Literal

class RAGSample(BaseModel):
    """A single RAG interaction sample."""

    # Core fields (required)
    question: str = Field(..., min_length=1, description="User question/input")
    answer: str = Field(..., description="Generated answer/response")

    # Context (optional, needed for some evaluations)
    retrieved_contexts: list[str] = Field(default_factory=list, description="Retrieved document chunks")

    # Ground truth (optional, needed for some metrics)
    reference_answer: str | None = Field(None, description="Expected correct answer")
    reference_contexts: list[str] | None = Field(None, description="Ground truth relevant contexts")

    # Metadata
    source_span_id: str | None = Field(None, description="Original Phoenix span ID if from traces")

    def to_phoenix_eval_input(self) -> dict:
        """Convert to Phoenix evaluator input format."""
        return {
            "input": self.question,
            "output": self.answer,
            "context": "\n\n".join(self.retrieved_contexts),
        }

    def to_ragas_sample(self):
        """Convert to RAGAS SingleTurnSample."""
        from ragas.dataset_schema import SingleTurnSample
        return SingleTurnSample(
            user_input=self.question,
            response=self.answer,
            retrieved_contexts=self.retrieved_contexts,
            reference=self.reference_answer,
        )
```

**Field Requirements by Evaluator**:
| Field | Hallucination | QA | Relevance | Faithfulness | AnswerRelevancy | ContextPrecision | ContextRecall |
|-------|--------------|-----|-----------|--------------|-----------------|------------------|---------------|
| question | Required | Required | Required | - | Required | Required | Required |
| answer | Required | Required | - | Required | Required | - | - |
| retrieved_contexts | Required | - | Required | Required | - | Required | Required |
| reference_answer | - | - | - | - | - | Optional | Required |

---

### 4. SilverSample

Represents a generated Q&A pair awaiting curation.

```python
from pydantic import BaseModel, Field
from datetime import datetime
from typing import Literal
import uuid

SampleStatus = Literal["pending", "approved", "rejected"]
SampleCategory = Literal["factual", "reasoning", "comparison", "procedural", "clarification", "multi-hop"]
DifficultyLevel = Literal["simple", "medium", "complex"]

class SilverSample(BaseModel):
    """A generated sample awaiting curation."""

    # Identity
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))

    # Content (from generator)
    question: str = Field(..., min_length=1)
    expected_answer: str = Field(...)
    context_references: list[str] = Field(default_factory=list, description="Source document references")

    # Classification
    category: SampleCategory | None = Field(None, description="Question type category")
    difficulty: DifficultyLevel = Field(default="medium")
    synthesizer_name: str | None = Field(None, description="RAGAS synthesizer that generated this")

    # Curation status
    status: SampleStatus = Field(default="pending")
    rejection_reason: str | None = Field(None, description="Why sample was rejected")

    # Timestamps
    created_at: datetime = Field(default_factory=datetime.utcnow)
    reviewed_at: datetime | None = Field(None)
    reviewed_by: str | None = Field(None, description="Reviewer identifier")

    def approve(self, category: SampleCategory, reviewer: str | None = None) -> None:
        """Mark sample as approved with category."""
        self.status = "approved"
        self.category = category
        self.reviewed_at = datetime.utcnow()
        self.reviewed_by = reviewer

    def reject(self, reason: str, reviewer: str | None = None) -> None:
        """Mark sample as rejected with reason."""
        self.status = "rejected"
        self.rejection_reason = reason
        self.reviewed_at = datetime.utcnow()
        self.reviewed_by = reviewer

    def to_gold_sample(self) -> "GoldSample":
        """Convert approved sample to gold sample."""
        if self.status != "approved":
            raise ValueError("Only approved samples can be converted to gold")
        if self.category is None:
            raise ValueError("Category must be set before conversion")
        return GoldSample(
            id=self.id,
            question=self.question,
            expected_answer=self.expected_answer,
            context_references=self.context_references,
            category=self.category,
            difficulty=self.difficulty,
            source_silver_id=self.id,
            approved_at=self.reviewed_at or datetime.utcnow(),
        )
```

---

### 5. GoldSample

Represents a curated, approved sample in the gold dataset.

```python
from pydantic import BaseModel, Field
from datetime import datetime

class GoldSample(BaseModel):
    """A curated sample in the gold dataset."""

    # Identity
    id: str = Field(...)

    # Content
    question: str = Field(...)
    expected_answer: str = Field(...)
    context_references: list[str] = Field(default_factory=list)

    # Classification (required for gold)
    category: SampleCategory = Field(...)
    difficulty: DifficultyLevel = Field(default="medium")

    # Provenance
    source_silver_id: str | None = Field(None, description="Original silver sample ID")
    approved_at: datetime = Field(...)

    def to_phoenix_dataset_row(self) -> tuple[dict, dict]:
        """Convert to Phoenix dataset format (inputs, outputs)."""
        inputs = {
            "question": self.question,
            "context_references": self.context_references,
        }
        outputs = {
            "expected_answer": self.expected_answer,
            "category": self.category,
            "difficulty": self.difficulty,
        }
        return inputs, outputs
```

---

### 6. GoldenDataset

Represents a collection of gold samples with metadata.

```python
from pydantic import BaseModel, Field
from datetime import datetime
from collections import Counter

class GoldenDataset(BaseModel):
    """A curated collection of gold samples."""

    # Identity
    name: str = Field(..., description="Dataset name for Phoenix")
    version: str = Field(default="1.0")

    # Content
    samples: list[GoldSample] = Field(default_factory=list)

    # Metadata
    created_at: datetime = Field(default_factory=datetime.utcnow)
    description: str | None = Field(None)

    @property
    def total_samples(self) -> int:
        return len(self.samples)

    @property
    def category_distribution(self) -> dict[str, int]:
        return dict(Counter(s.category for s in self.samples))

    @property
    def difficulty_distribution(self) -> dict[str, int]:
        return dict(Counter(s.difficulty for s in self.samples))

    def validate_completeness(self) -> list[str]:
        """Check if dataset meets success criteria."""
        issues = []

        # SC-003: At least 150 samples
        if self.total_samples < 150:
            issues.append(f"Need 150+ samples, have {self.total_samples}")

        # SC-004: At least 6 categories with 10+ samples each
        cat_dist = self.category_distribution
        if len(cat_dist) < 6:
            issues.append(f"Need 6 categories, have {len(cat_dist)}")

        for cat, count in cat_dist.items():
            if count < 10:
                issues.append(f"Category '{cat}' has {count} samples (need 10+)")

        return issues

    def to_phoenix_format(self) -> tuple[list[dict], list[dict]]:
        """Convert to Phoenix datasets API format."""
        inputs = []
        outputs = []
        for sample in self.samples:
            inp, out = sample.to_phoenix_dataset_row()
            inputs.append(inp)
            outputs.append(out)
        return inputs, outputs
```

---

## Configuration Entities

### 7. EvaluationConfig

Configuration for batch evaluation runs.

```python
from pydantic import BaseModel, Field
from typing import Literal

EvaluatorType = Literal["hallucination", "qa", "relevance", "faithfulness", "answer_relevancy", "context_precision", "context_recall"]

class EvaluationConfig(BaseModel):
    """Configuration for batch evaluation."""

    # Scope
    time_window_hours: int = Field(default=24, ge=1, description="Hours of traces to evaluate")
    project_name: str = Field(default="retrieval-agent")

    # Evaluators
    phoenix_evaluators: list[Literal["hallucination", "qa", "relevance"]] = Field(
        default=["hallucination", "qa", "relevance"]
    )
    ragas_metrics: list[Literal["faithfulness", "answer_relevancy", "context_precision", "context_recall"]] = Field(
        default=["faithfulness", "answer_relevancy"]
    )

    # Performance
    concurrency: int = Field(default=10, ge=1, le=50)

    # LLM
    model: str = Field(default="gpt-4o-mini", description="LLM model for evaluations")
```

### 8. DatasetGenerationConfig

Configuration for synthetic dataset generation.

```python
from pydantic import BaseModel, Field

class DatasetGenerationConfig(BaseModel):
    """Configuration for synthetic dataset generation."""

    # Target
    target_samples: int = Field(default=200, ge=10)

    # Sources
    documents_path: str = Field(..., description="Path to knowledge base documents")

    # Generation
    model: str = Field(default="gpt-4o-mini")

    # Output
    output_path: str = Field(default="data/silver/generated.jsonl")
```

---

## Entity Relationships

```
┌─────────────────┐     generates     ┌─────────────────┐
│  TestsetGenerator │ ───────────────→ │  SilverSample   │
└─────────────────┘                   └────────┬────────┘
                                               │
                                          curate
                                               │
                                               ▼
┌─────────────────┐     contains      ┌─────────────────┐
│  GoldenDataset  │ ◄──────────────── │   GoldSample    │
└────────┬────────┘                   └─────────────────┘
         │
    upload to
         │
         ▼
┌─────────────────┐
│ Phoenix Dataset │
└─────────────────┘

┌─────────────────┐     evaluates     ┌─────────────────┐
│ Phoenix Traces  │ ───────────────→  │ EvaluationResult │
└─────────────────┘                   └────────┬────────┘
                                               │
                                         part of
                                               │
                                               ▼
                                      ┌─────────────────┐
                                      │ EvaluationBatch │
                                      └─────────────────┘
```

---

## JSONL Serialization

All sample entities serialize to JSON Lines format:

```python
# Silver sample JSONL line
{"id": "abc123", "question": "...", "expected_answer": "...", "status": "pending", ...}

# Gold sample JSONL line
{"id": "abc123", "question": "...", "expected_answer": "...", "category": "factual", ...}
```

Storage utilities in `src/retrieval_agent/datasets/storage.py` handle reading/writing:

```python
def write_samples_jsonl(samples: list[BaseModel], path: Path) -> int:
    """Write samples to JSONL file. Returns count written."""

def read_samples_jsonl(path: Path, model: type[T]) -> list[T]:
    """Read samples from JSONL file with validation."""
```
