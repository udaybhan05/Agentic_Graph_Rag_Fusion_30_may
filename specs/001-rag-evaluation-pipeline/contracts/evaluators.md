# Contract: Evaluator Module

**Module**: `src/retrieval_agent/evaluation/evaluators/`

## Overview

The evaluator module provides a unified interface for running Phoenix LLM-as-Judge evaluators.

---

## EvaluatorFactory

**File**: `factory.py`

```python
from typing import Protocol, Literal
from retrieval_agent.evaluation.evaluators import (
    HallucinationEvaluatorWrapper,
    QAEvaluatorWrapper,
    RelevanceEvaluatorWrapper,
)

EvaluatorType = Literal["hallucination", "qa", "relevance"]

class EvaluatorFactory:
    """Factory for creating Phoenix LLM-as-Judge evaluators."""

    def __init__(self, model: str = "gpt-4o-mini"):
        """
        Initialize factory with LLM model.

        Args:
            model: LLM model identifier (OpenAI, Vertex AI, etc.)
        """

    def create(self, evaluator_type: EvaluatorType) -> "BaseEvaluatorWrapper":
        """
        Create an evaluator instance.

        Args:
            evaluator_type: Type of evaluator to create

        Returns:
            Configured evaluator wrapper

        Raises:
            ValueError: If evaluator_type is not supported
        """

    def create_all(self, types: list[EvaluatorType]) -> list["BaseEvaluatorWrapper"]:
        """Create multiple evaluators."""
```

---

## BaseEvaluatorWrapper Protocol

**File**: `__init__.py`

```python
from typing import Protocol
from retrieval_agent.core.types import Result
from ..data_model import EvaluationResult, RAGSample

class BaseEvaluatorWrapper(Protocol):
    """Protocol for evaluator wrappers."""

    @property
    def name(self) -> str:
        """Evaluator name for logging and result identification."""
        ...

    @property
    def required_fields(self) -> set[str]:
        """Fields required in RAGSample for this evaluator."""
        ...

    async def evaluate(self, sample: RAGSample) -> Result[EvaluationResult, str]:
        """
        Run evaluation on a single sample.

        Args:
            sample: RAG sample to evaluate

        Returns:
            Success with EvaluationResult or Failure with error message
        """
        ...

    def validate_sample(self, sample: RAGSample) -> list[str]:
        """
        Validate sample has required fields.

        Returns:
            List of missing/invalid fields (empty if valid)
        """
        ...
```

---

## HallucinationEvaluatorWrapper

**File**: `hallucination.py`

```python
class HallucinationEvaluatorWrapper:
    """Wrapper for Phoenix HallucinationEvaluator."""

    name: str = "hallucination"
    required_fields: set[str] = {"question", "answer", "retrieved_contexts"}

    def __init__(self, model: str = "gpt-4o-mini"):
        """Initialize with LLM model."""

    async def evaluate(self, sample: RAGSample) -> Result[EvaluationResult, str]:
        """
        Evaluate if answer is grounded in context.

        Returns:
            - score: 1.0 if factual, 0.0 if hallucinated
            - label: "factual" or "hallucinated"
            - explanation: LLM reasoning
        """
```

---

## QAEvaluatorWrapper

**File**: `qa.py`

```python
class QAEvaluatorWrapper:
    """Wrapper for Phoenix QAEvaluator."""

    name: str = "qa"
    required_fields: set[str] = {"question", "answer"}

    def __init__(self, model: str = "gpt-4o-mini"):
        """Initialize with LLM model."""

    async def evaluate(self, sample: RAGSample) -> Result[EvaluationResult, str]:
        """
        Evaluate answer quality for the question.

        Returns:
            - score: 0.0-1.0 quality score
            - label: quality classification
            - explanation: LLM reasoning
        """
```

---

## RelevanceEvaluatorWrapper

**File**: `relevance.py`

```python
class RelevanceEvaluatorWrapper:
    """Wrapper for Phoenix RelevanceEvaluator."""

    name: str = "relevance"
    required_fields: set[str] = {"question", "retrieved_contexts"}

    def __init__(self, model: str = "gpt-4o-mini"):
        """Initialize with LLM model."""

    async def evaluate(self, sample: RAGSample) -> Result[EvaluationResult, str]:
        """
        Evaluate context relevance to question.

        Returns:
            - score: 0.0-1.0 relevance score
            - label: relevance classification
            - explanation: LLM reasoning
        """
```

---

## Usage Example

```python
from retrieval_agent.evaluation.evaluators import EvaluatorFactory
from retrieval_agent.evaluation.data_model import RAGSample

# Create factory
factory = EvaluatorFactory(model="gpt-4o-mini")

# Create evaluators
evaluators = factory.create_all(["hallucination", "qa", "relevance"])

# Create sample
sample = RAGSample(
    question="What is X?",
    answer="X is...",
    retrieved_contexts=["Context about X..."],
)

# Run evaluations
for evaluator in evaluators:
    result = await evaluator.evaluate(sample)
    if is_success(result):
        print(f"{evaluator.name}: {result.value.score}")
```
