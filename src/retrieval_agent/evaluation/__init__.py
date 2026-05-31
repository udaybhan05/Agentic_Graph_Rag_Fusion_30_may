"""RAG Evaluation Pipeline module.

This module provides tools for evaluating RAG system quality using
Phoenix LLM-as-Judge evaluators and RAGAS metrics.

Submodules:
    - evaluators: Phoenix LLM-as-Judge evaluator wrappers
    - metrics: RAGAS metric wrappers
    - batch_runner: Async batch evaluation orchestrator
    - trace_fetcher: Phoenix trace query utilities
    - result_logger: Log results back to Phoenix
    - data_model: Evaluation data types
    - model_comparison: Multi-model comparison runner
    - comparison_report: Comparison report generation
    - workflow_state: Smart caching and workflow state management

Note: Heavy dependencies (ragas, phoenix-evals) are optional extras.
    Imports that depend on them are guarded so that lightweight submodules
    (data_model, online, result_logger) remain importable without them.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

# Always-available lightweight imports (no optional deps)
from retrieval_agent.evaluation.data_model import (
    EvaluationBatch,
    EvaluationConfig,
    EvaluationResult,
    EvaluatorType,
    MetricType,
    RAGSample,
)
from retrieval_agent.evaluation.online import run_online_evaluation
from retrieval_agent.evaluation.result_logger import ResultLogger
from retrieval_agent.evaluation.workflow_state import (
    WorkflowManifest,
    WorkflowStateManager,
)

_logger = logging.getLogger(__name__)

# Guard heavy imports that require optional 'evaluation' extras (ragas, phoenix-evals)
try:
    from retrieval_agent.evaluation.batch_runner import BatchRunner, run_with_concurrency
    from retrieval_agent.evaluation.comparison_report import ComparisonReport
    from retrieval_agent.evaluation.evaluators import (
        BasePhoenixEvaluator,
        EvaluatorFactory,
        HallucinationEvaluatorWrapper,
        QAEvaluatorWrapper,
        RelevanceEvaluatorWrapper,
    )
    from retrieval_agent.evaluation.metrics import (
        AnswerRelevancyMetric,
        BaseRagasMetric,
        ContextPrecisionMetric,
        ContextRecallMetric,
        FaithfulnessMetric,
        MetricFactory,
    )
    from retrieval_agent.evaluation.model_comparison import (
        ModelComparisonRun,
        ModelEvaluationResult,
        SampleEvaluationResult,
        run_model_comparison,
    )
    from retrieval_agent.evaluation.trace_fetcher import TraceFetcher
except ImportError:
    _logger.debug(
        "Optional evaluation dependencies not installed. Install with: uv sync --extra evaluation"
    )

if TYPE_CHECKING:
    from retrieval_agent.evaluation.batch_runner import BatchRunner, run_with_concurrency
    from retrieval_agent.evaluation.comparison_report import ComparisonReport
    from retrieval_agent.evaluation.evaluators import (
        BasePhoenixEvaluator,
        EvaluatorFactory,
        HallucinationEvaluatorWrapper,
        QAEvaluatorWrapper,
        RelevanceEvaluatorWrapper,
    )
    from retrieval_agent.evaluation.metrics import (
        AnswerRelevancyMetric,
        BaseRagasMetric,
        ContextPrecisionMetric,
        ContextRecallMetric,
        FaithfulnessMetric,
        MetricFactory,
    )
    from retrieval_agent.evaluation.model_comparison import (
        ModelComparisonRun,
        ModelEvaluationResult,
        SampleEvaluationResult,
        run_model_comparison,
    )
    from retrieval_agent.evaluation.trace_fetcher import TraceFetcher

__all__ = [
    # Data models
    "EvaluationBatch",
    "EvaluationConfig",
    "EvaluationResult",
    "EvaluatorType",
    "MetricType",
    "RAGSample",
    # Model comparison
    "ModelComparisonRun",
    "ModelEvaluationResult",
    "SampleEvaluationResult",
    "ComparisonReport",
    "run_model_comparison",
    # Online evaluation
    "run_online_evaluation",
    # Core components
    "BatchRunner",
    "TraceFetcher",
    "ResultLogger",
    "run_with_concurrency",
    # Evaluators
    "BasePhoenixEvaluator",
    "EvaluatorFactory",
    "HallucinationEvaluatorWrapper",
    "QAEvaluatorWrapper",
    "RelevanceEvaluatorWrapper",
    # Metrics
    "BaseRagasMetric",
    "MetricFactory",
    "FaithfulnessMetric",
    "AnswerRelevancyMetric",
    "ContextPrecisionMetric",
    "ContextRecallMetric",
    # Workflow state
    "WorkflowManifest",
    "WorkflowStateManager",
]
