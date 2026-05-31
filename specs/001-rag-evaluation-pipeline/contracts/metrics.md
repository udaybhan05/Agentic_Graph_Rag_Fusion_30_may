# Contract: RAGAS Metrics Module

**Module**: `src/retrieval_agent/evaluation/metrics/`

## Overview

The metrics module provides wrappers for RAGAS v0.4+ metrics with unified async interface.

---

## MetricFactory

**File**: `__init__.py`

```python
from typing import Literal

MetricType = Literal["faithfulness", "answer_relevancy", "context_precision", "context_recall"]

class MetricFactory:
    """Factory for creating RAGAS metric scorers."""

    def __init__(
        self,
        model: str = "gpt-4o-mini",
        embedding_model: str = "text-embedding-3-small",
    ):
        """
        Initialize factory with LLM and embedding models.

        Args:
            model: LLM model for metric computation
            embedding_model: Embedding model for AnswerRelevancy
        """

    def create(self, metric_type: MetricType) -> "BaseMetricWrapper":
        """Create a metric scorer instance."""

    def create_all(self, types: list[MetricType]) -> list["BaseMetricWrapper"]:
        """Create multiple metric scorers."""
```

---

## BaseMetricWrapper Protocol

```python
from typing import Protocol
from retrieval_agent.core.types import Result
from ..data_model import EvaluationResult, RAGSample

class BaseMetricWrapper(Protocol):
    """Protocol for RAGAS metric wrappers."""

    @property
    def name(self) -> str:
        """Metric name."""
        ...

    @property
    def required_fields(self) -> set[str]:
        """Fields required in RAGSample."""
        ...

    @property
    def requires_reference(self) -> bool:
        """Whether metric requires ground truth reference."""
        ...

    async def score(self, sample: RAGSample) -> Result[EvaluationResult, str]:
        """
        Compute metric score for sample.

        Args:
            sample: RAG sample to score

        Returns:
            Success with EvaluationResult (score in 0.0-1.0) or Failure
        """
        ...
```

---

## FaithfulnessMetric

**File**: `faithfulness.py`

```python
class FaithfulnessMetric:
    """Wrapper for RAGAS Faithfulness metric."""

    name: str = "faithfulness"
    required_fields: set[str] = {"answer", "retrieved_contexts"}
    requires_reference: bool = False

    async def score(self, sample: RAGSample) -> Result[EvaluationResult, str]:
        """
        Measure what fraction of answer claims are supported by context.

        Implementation:
        1. Convert to SingleTurnSample
        2. Call metric.single_turn_ascore()
        3. Wrap result in EvaluationResult

        Returns:
            Score 0.0-1.0 indicating faithfulness
        """
```

---

## AnswerRelevancyMetric

**File**: `answer_relevancy.py`

```python
class AnswerRelevancyMetric:
    """Wrapper for RAGAS AnswerRelevancy metric."""

    name: str = "answer_relevancy"
    required_fields: set[str] = {"question", "answer"}
    requires_reference: bool = False

    def __init__(self, model: str, embedding_model: str):
        """Requires both LLM and embedding model."""

    async def score(self, sample: RAGSample) -> Result[EvaluationResult, str]:
        """
        Measure how relevant the answer is to the question.

        Returns:
            Score 0.0-1.0 indicating relevancy
        """
```

---

## ContextPrecisionMetric

**File**: `context_precision.py`

```python
class ContextPrecisionMetric:
    """Wrapper for RAGAS ContextPrecision metric."""

    name: str = "context_precision"
    required_fields: set[str] = {"question", "retrieved_contexts"}
    requires_reference: bool = True  # Needs reference_answer

    async def score(self, sample: RAGSample) -> Result[EvaluationResult, str]:
        """
        Measure what fraction of retrieved context is relevant.

        Note: Requires reference_answer in sample.
        For evaluation without ground truth, use ContextUtilization instead.

        Returns:
            Score 0.0-1.0 indicating precision
        """
```

---

## ContextRecallMetric

**File**: `context_recall.py`

```python
class ContextRecallMetric:
    """Wrapper for RAGAS ContextRecall metric."""

    name: str = "context_recall"
    required_fields: set[str] = {"question", "retrieved_contexts", "reference_answer"}
    requires_reference: bool = True

    async def score(self, sample: RAGSample) -> Result[EvaluationResult, str]:
        """
        Measure what fraction of ground truth is covered by retrieved context.

        Note: Requires reference_answer (ground truth) in sample.

        Returns:
            Score 0.0-1.0 indicating recall
        """
```

---

## Usage Example

```python
from retrieval_agent.evaluation.metrics import MetricFactory
from retrieval_agent.evaluation.data_model import RAGSample

# Create factory
factory = MetricFactory(
    model="gpt-4o-mini",
    embedding_model="text-embedding-3-small",
)

# Create metrics (only those that don't need reference for batch eval)
metrics = factory.create_all(["faithfulness", "answer_relevancy"])

# Score sample
sample = RAGSample(
    question="When was X?",
    answer="X was in 1967",
    retrieved_contexts=["X happened on January 15, 1967..."],
)

for metric in metrics:
    result = await metric.score(sample)
    if is_success(result):
        print(f"{metric.name}: {result.value.score:.2f}")
```
