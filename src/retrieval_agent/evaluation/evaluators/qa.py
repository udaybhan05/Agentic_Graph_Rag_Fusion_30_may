"""QA evaluator wrapper for Phoenix QAEvaluator."""

from typing import Any

from retrieval_agent.evaluation.data_model import RAGSample
from retrieval_agent.evaluation.evaluators.base import BasePhoenixEvaluator


class QAEvaluatorWrapper(BasePhoenixEvaluator):
    """Wrapper for Phoenix QAEvaluator.

    Evaluates whether the answer correctly addresses the user's question
    based on the provided reference context (retrieved documents).
    """

    name = "qa"
    display_name = "Answer Correctness"
    score_interpretation = "1.0 = correct answer, 0.0 = incorrect"
    required_fields = {"question", "answer", "retrieved_contexts"}

    def _create_evaluator(self) -> Any:
        from phoenix.evals import LiteLLMModel, QAEvaluator

        llm = LiteLLMModel(model=self.model, temperature=0.0)
        return QAEvaluator(model=llm)

    def _prepare_eval_input(self, sample: RAGSample) -> dict[str, Any]:
        return {
            "input": sample.question,
            "reference": "\n\n".join(sample.retrieved_contexts),
            "output": sample.answer,
        }
