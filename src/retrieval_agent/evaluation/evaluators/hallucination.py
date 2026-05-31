"""Hallucination evaluator wrapper for Phoenix HallucinationEvaluator."""

from typing import Any

from retrieval_agent.evaluation.data_model import RAGSample
from retrieval_agent.evaluation.evaluators.base import BasePhoenixEvaluator


class HallucinationEvaluatorWrapper(BasePhoenixEvaluator):
    """Wrapper for Phoenix HallucinationEvaluator.

    Evaluates whether the generated answer is grounded in the retrieved context
    or contains hallucinated (unsupported) claims.
    """

    name = "hallucination"
    display_name = "Factual Grounding"
    score_interpretation = "1.0 = fully grounded, 0.0 = hallucinated"
    required_fields = {"question", "answer", "retrieved_contexts"}

    def _create_evaluator(self) -> Any:
        from phoenix.evals import HallucinationEvaluator, LiteLLMModel

        llm = LiteLLMModel(model=self.model, temperature=0.0)
        return HallucinationEvaluator(model=llm)

    def _prepare_eval_input(self, sample: RAGSample) -> dict[str, Any]:
        return sample.to_phoenix_eval_input()

    def _default_label(self, score: float) -> str | None:
        return "factual" if score > 0.5 else "hallucinated"
