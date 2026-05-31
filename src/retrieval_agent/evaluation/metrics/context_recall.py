"""Context Recall metric wrapper for RAGAS."""

from typing import Any

from retrieval_agent.evaluation.data_model import RAGSample
from retrieval_agent.evaluation.metrics.base import BaseRagasMetric


class ContextRecallMetric(BaseRagasMetric):
    """Wrapper for RAGAS ContextRecall metric.

    Measures what fraction of ground truth context was retrieved.
    Requires a ground truth reference answer.
    """

    name = "context_recall"
    display_name = "Context Recall"
    score_interpretation = "1.0 = all relevant info found, 0.0 = none found"
    required_fields = {"question", "retrieved_contexts", "reference_answer"}
    requires_reference = True

    def _create_metric(self) -> Any:
        import instructor
        import litellm
        from ragas.llms import llm_factory
        from ragas.metrics.collections import ContextRecall

        client = instructor.from_litellm(litellm.acompletion)
        llm = llm_factory(
            self.model,
            provider="litellm",
            client=client,
            adapter="litellm",
            temperature=0,
        )
        return ContextRecall(llm=llm)

    def _build_score_kwargs(self, sample: RAGSample) -> dict[str, Any]:
        return {
            "user_input": sample.question,
            "retrieved_contexts": sample.retrieved_contexts,
            "reference": sample.reference_answer,
        }

    def _extract_score(self, result: Any) -> float:
        try:
            return max(0.0, min(1.0, float(result)))
        except (ValueError, TypeError) as exc:
            raise ValueError(
                f"Cannot extract {self.name} score from {type(result).__name__}: {result!r}"
            ) from exc
