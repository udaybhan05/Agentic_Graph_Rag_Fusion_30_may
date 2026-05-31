"""RAGAS metric wrappers.

This module provides a unified async interface for running RAGAS v0.4+
metrics on RAG samples.
"""

from retrieval_agent.evaluation.data_model import MetricType
from retrieval_agent.evaluation.metrics.answer_relevancy import AnswerRelevancyMetric
from retrieval_agent.evaluation.metrics.base import BaseRagasMetric
from retrieval_agent.evaluation.metrics.batch_evaluate import (
    batch_evaluate_samples,
    batch_evaluate_with_fallback,
)
from retrieval_agent.evaluation.metrics.context_precision import ContextPrecisionMetric
from retrieval_agent.evaluation.metrics.context_recall import ContextRecallMetric
from retrieval_agent.evaluation.metrics.factory import MetricFactory
from retrieval_agent.evaluation.metrics.faithfulness import FaithfulnessMetric

__all__ = [
    "BaseRagasMetric",
    "MetricType",
    "FaithfulnessMetric",
    "AnswerRelevancyMetric",
    "ContextPrecisionMetric",
    "ContextRecallMetric",
    "MetricFactory",
    "batch_evaluate_samples",
    "batch_evaluate_with_fallback",
]
