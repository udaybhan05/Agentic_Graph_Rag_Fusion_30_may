# Contract: Batch Evaluation Runner

**Module**: `src/retrieval_agent/evaluation/`

## Overview

The batch runner orchestrates fetching traces from Phoenix, running evaluators/metrics, and logging results back to Phoenix.

---

## TraceFetcher

**File**: `trace_fetcher.py`

```python
from datetime import datetime
from typing import AsyncIterator
from retrieval_agent.evaluation.data_model import RAGSample

class TraceFetcher:
    """Fetch RAG traces from Phoenix for evaluation."""

    def __init__(
        self,
        project_name: str = "retrieval-agent",
        phoenix_url: str | None = None,  # Uses OBSERVABILITY__ENDPOINT if None
    ):
        """Initialize with Phoenix connection details."""

    async def fetch_traces(
        self,
        start_time: datetime,
        end_time: datetime | None = None,
        limit: int | None = None,
    ) -> list[RAGSample]:
        """
        Fetch RAG traces within time window.

        Args:
            start_time: Start of time window
            end_time: End of time window (defaults to now)
            limit: Maximum traces to fetch (None = no limit)

        Returns:
            List of RAGSample objects extracted from traces

        Note:
            Joins root spans with retriever spans to get full context.
            Skips traces missing required fields (question, answer).
        """

    async def fetch_traces_stream(
        self,
        start_time: datetime,
        end_time: datetime | None = None,
    ) -> AsyncIterator[RAGSample]:
        """
        Stream RAG traces for memory-efficient processing.

        Yields:
            RAGSample objects one at a time
        """

    async def get_trace_count(
        self,
        start_time: datetime,
        end_time: datetime | None = None,
    ) -> int:
        """Get count of traces in time window without fetching content."""
```

---

## ResultLogger

**File**: `result_logger.py`

```python
from retrieval_agent.evaluation.data_model import EvaluationResult

class ResultLogger:
    """Log evaluation results back to Phoenix as annotations."""

    def __init__(
        self,
        project_name: str = "retrieval-agent",
        phoenix_url: str | None = None,
    ):
        """Initialize with Phoenix connection details."""

    async def log_result(self, result: EvaluationResult) -> bool:
        """
        Log single evaluation result to Phoenix.

        Args:
            result: Evaluation result to log

        Returns:
            True if logged successfully

        Note:
            Uses add_evaluation() from observability.scoring module.
            Logs as annotation with:
            - name: result.evaluator_type
            - score: result.score
            - label: result.label
            - explanation: result.explanation
        """

    async def log_results_batch(
        self,
        results: list[EvaluationResult],
        concurrency: int = 10,
    ) -> tuple[int, int]:
        """
        Log multiple results with bounded concurrency.

        Returns:
            Tuple of (successful_count, failed_count)
        """
```

---

## BatchRunner

**File**: `batch_runner.py`

```python
from datetime import datetime, timedelta
from retrieval_agent.evaluation.data_model import EvaluationBatch, EvaluationConfig
from retrieval_agent.evaluation.evaluators import EvaluatorFactory
from retrieval_agent.evaluation.metrics import MetricFactory

class BatchRunner:
    """Orchestrate batch evaluation of RAG traces."""

    def __init__(self, config: EvaluationConfig):
        """
        Initialize batch runner.

        Args:
            config: Evaluation configuration
        """

    async def run(self) -> EvaluationBatch:
        """
        Execute batch evaluation.

        Process:
        1. Calculate time window from config
        2. Fetch traces from Phoenix
        3. Create evaluators/metrics from config
        4. Run evaluations with bounded concurrency
        5. Log results back to Phoenix
        6. Return batch summary

        Returns:
            EvaluationBatch with statistics

        Note:
            Continues processing even if individual evaluations fail.
            Errors are logged but don't stop the batch.
        """

    async def run_on_samples(
        self,
        samples: list[RAGSample],
    ) -> list[EvaluationResult]:
        """
        Run evaluation on provided samples (for testing).

        Args:
            samples: Pre-loaded samples to evaluate

        Returns:
            List of evaluation results
        """
```

---

## Concurrency Utilities

**File**: `batch_runner.py` (internal)

```python
import asyncio
from typing import Callable, TypeVar

T = TypeVar("T")

async def run_with_concurrency(
    tasks: list[Callable[[], T]],
    max_concurrent: int = 10,
) -> list[T | Exception]:
    """
    Run async tasks with bounded concurrency.

    Args:
        tasks: List of async callables
        max_concurrent: Maximum concurrent executions

    Returns:
        List of results or exceptions (same order as tasks)

    Note:
        Uses asyncio.Semaphore for concurrency control.
        Exceptions are captured, not raised.
    """
```

---

## CLI Interface

**File**: `scripts/run_batch_evaluation.py`

```python
"""
CLI for running batch evaluation.

Usage:
    uv run python scripts/run_batch_evaluation.py
    uv run python scripts/run_batch_evaluation.py --hours 48
    uv run python scripts/run_batch_evaluation.py --evaluators hallucination,qa
    uv run python scripts/run_batch_evaluation.py --metrics faithfulness,answer_relevancy
    uv run python scripts/run_batch_evaluation.py --concurrency 20

Arguments:
    --hours         Time window in hours (default: 24)
    --project       Phoenix project name (default: retrieval-agent)
    --evaluators    Comma-separated Phoenix evaluators (default: all)
    --metrics       Comma-separated RAGAS metrics (default: faithfulness,answer_relevancy)
    --concurrency   Max concurrent evaluations (default: 10)
    --model         LLM model for evaluations (default: gpt-4o-mini)
    --dry-run       Count traces without running evaluations

Output:
    Prints batch summary to stdout including:
    - Total traces processed
    - Successful/failed evaluations
    - Completion rate
    - Duration
"""
```

---

## Usage Example

```python
from retrieval_agent.evaluation.batch_runner import BatchRunner
from retrieval_agent.evaluation.data_model import EvaluationConfig

# Configure batch
config = EvaluationConfig(
    time_window_hours=24,
    phoenix_evaluators=["hallucination", "qa", "relevance"],
    ragas_metrics=["faithfulness", "answer_relevancy"],
    concurrency=10,
    model="gpt-4o-mini",
)

# Run batch
runner = BatchRunner(config)
batch = await runner.run()

# Print results
print(f"Processed {batch.total_traces} traces")
print(f"Success rate: {batch.completion_rate:.1%}")
print(f"Duration: {batch.duration_seconds:.1f}s")
```
