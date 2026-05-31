"""Factory for creating Phoenix LLM-as-Judge evaluators."""

from retrieval_agent.evaluation.data_model import EvaluatorType
from retrieval_agent.evaluation.evaluators.base import BasePhoenixEvaluator
from retrieval_agent.evaluation.evaluators.hallucination import HallucinationEvaluatorWrapper
from retrieval_agent.evaluation.evaluators.qa import QAEvaluatorWrapper
from retrieval_agent.evaluation.evaluators.relevance import RelevanceEvaluatorWrapper


class EvaluatorFactory:
    """Factory for creating Phoenix LLM-as-Judge evaluator instances.

    Provides a consistent interface for creating evaluator wrappers
    with the same LLM model configuration.
    """

    def __init__(self, model: str | None = None):
        """Initialize factory with LLM model.

        Args:
            model: LLM model identifier (reads from evaluation config if not provided).
        """
        if model is None:
            from retrieval_agent.evaluation.config import get_eval_settings

            model = get_eval_settings().pipeline.model
        self.model = model
        self._evaluator_classes: dict[str, type[BasePhoenixEvaluator]] = {
            "hallucination": HallucinationEvaluatorWrapper,
            "qa": QAEvaluatorWrapper,
            "relevance": RelevanceEvaluatorWrapper,
        }

    def create(self, evaluator_type: EvaluatorType) -> BasePhoenixEvaluator:
        """Create an evaluator instance.

        Args:
            evaluator_type: Type of evaluator to create.

        Returns:
            Configured evaluator wrapper instance.

        Raises:
            ValueError: If evaluator_type is not supported.
        """
        if evaluator_type not in self._evaluator_classes:
            raise ValueError(
                f"Unknown evaluator type: {evaluator_type}. "
                f"Supported types: {list(self._evaluator_classes.keys())}"
            )

        evaluator_class = self._evaluator_classes[evaluator_type]
        return evaluator_class(model=self.model)

    def create_all(self, types: list[EvaluatorType]) -> list[BasePhoenixEvaluator]:
        """Create multiple evaluator instances.

        Args:
            types: List of evaluator types to create.

        Returns:
            List of configured evaluator wrapper instances.
        """
        return [self.create(t) for t in types]

    @property
    def available_types(self) -> list[str]:
        """Get list of available evaluator types."""
        return list(self._evaluator_classes.keys())
