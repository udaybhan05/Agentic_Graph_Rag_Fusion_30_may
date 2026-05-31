"""Factory for creating RAGAS metric scorers."""

from retrieval_agent.evaluation.data_model import MetricType
from retrieval_agent.evaluation.metrics.answer_relevancy import AnswerRelevancyMetric
from retrieval_agent.evaluation.metrics.base import BaseRagasMetric
from retrieval_agent.evaluation.metrics.context_precision import ContextPrecisionMetric
from retrieval_agent.evaluation.metrics.context_recall import ContextRecallMetric
from retrieval_agent.evaluation.metrics.faithfulness import FaithfulnessMetric


class MetricFactory:
    """Factory for creating RAGAS metric scorer instances.

    Provides a consistent interface for creating metric wrappers
    with the same LLM and embedding model configuration.
    """

    def __init__(
        self,
        model: str | None = None,
        embedding_model: str | None = None,
        embedding_dimensions: int | None = None,
    ):
        """Initialize factory with LLM and embedding models.

        Args:
            model: LLM model for metric computation (reads from evaluation config if not provided).
            embedding_model: Embedding model for AnswerRelevancy (reads from evaluation config).
            embedding_dimensions: Embedding dimensions (reads from evaluation config).
        """
        if model is None or embedding_model is None or embedding_dimensions is None:
            from retrieval_agent.evaluation.config import get_eval_settings

            pipeline = get_eval_settings().pipeline
            model = model or pipeline.model
            embedding_model = embedding_model or pipeline.embedding_model
            embedding_dimensions = embedding_dimensions or pipeline.embedding_dimensions

        self.model = model
        self.embedding_model = embedding_model
        self.embedding_dimensions = embedding_dimensions
        self._metric_classes: dict[str, type[BaseRagasMetric]] = {
            "faithfulness": FaithfulnessMetric,
            "answer_relevancy": AnswerRelevancyMetric,
            "context_precision": ContextPrecisionMetric,
            "context_recall": ContextRecallMetric,
        }

    def create(self, metric_type: MetricType) -> BaseRagasMetric:
        """Create a metric scorer instance.

        Args:
            metric_type: Type of metric to create.

        Returns:
            Configured metric wrapper instance.

        Raises:
            ValueError: If metric_type is not supported.
        """
        if metric_type not in self._metric_classes:
            raise ValueError(
                f"Unknown metric type: {metric_type}. "
                f"Supported types: {list(self._metric_classes.keys())}"
            )

        metric_class = self._metric_classes[metric_type]

        # AnswerRelevancy needs embedding model and dimensions
        if metric_type == "answer_relevancy":
            return AnswerRelevancyMetric(
                model=self.model,
                embedding_model=self.embedding_model,
                embedding_dimensions=self.embedding_dimensions,
            )

        return metric_class(model=self.model)

    def create_all(self, types: list[MetricType]) -> list[BaseRagasMetric]:
        """Create multiple metric scorer instances.

        Args:
            types: List of metric types to create.

        Returns:
            List of configured metric wrapper instances.
        """
        return [self.create(t) for t in types]

    @property
    def available_types(self) -> list[str]:
        """Get list of available metric types."""
        return list(self._metric_classes.keys())

    @property
    def types_requiring_reference(self) -> list[str]:
        """Get list of metric types that require ground truth reference."""
        return ["context_precision", "context_recall"]
