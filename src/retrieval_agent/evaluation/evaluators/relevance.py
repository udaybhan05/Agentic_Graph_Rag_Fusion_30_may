"""Relevance evaluator wrapper for Phoenix RelevanceEvaluator."""

from typing import Any

from retrieval_agent.evaluation.data_model import RAGSample
from retrieval_agent.evaluation.evaluators.base import BasePhoenixEvaluator


class RelevanceEvaluatorWrapper(BasePhoenixEvaluator):
    """Wrapper for Phoenix RelevanceEvaluator.

    Evaluates how relevant the retrieved context is to the user's question.
    """

    name = "relevance"
    display_name = "Answer Relevance"
    score_interpretation = "1.0 = fully relevant, 0.0 = irrelevant"
    required_fields = {"question", "retrieved_contexts"}

    def _create_evaluator(self) -> Any:
        from phoenix.evals import LiteLLMModel, RelevanceEvaluator

        llm = LiteLLMModel(model=self.model, temperature=0.0)
        return RelevanceEvaluator(model=llm)

    def _prepare_eval_input(self, sample: RAGSample) -> dict[str, Any]:
        return {
            "input": sample.question,
            "reference": "\n\n".join(sample.retrieved_contexts),
        }
