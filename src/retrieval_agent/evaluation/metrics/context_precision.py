"""Context Precision metric wrapper for RAGAS."""

from typing import Any

from retrieval_agent.evaluation.data_model import RAGSample
from retrieval_agent.evaluation.metrics.base import BaseRagasMetric


class ContextPrecisionMetric(BaseRagasMetric):
    """Wrapper for RAGAS ContextPrecision metric.

    Measures what fraction of retrieved context is relevant to the question.
    Requires a ground truth reference answer.

    Note: For evaluation without ground truth, use ContextUtilization instead.
    """

    name = "context_precision"
    display_name = "Context Precision"
    score_interpretation = "1.0 = all context relevant, 0.0 = no relevant context"
    required_fields = {"question", "retrieved_contexts", "reference_answer"}
    requires_reference = True

    def _create_metric(self) -> Any:
        import instructor
        import litellm
        from ragas.llms import llm_factory
        from ragas.metrics.collections import ContextPrecisionWithReference

        client = instructor.from_litellm(litellm.acompletion)
        llm = llm_factory(
            self.model,
            provider="litellm",
            client=client,
            adapter="litellm",
            temperature=0,
        )
        return ContextPrecisionWithReference(llm=llm)

    def _build_score_kwargs(self, sample: RAGSample) -> dict[str, Any]:
        return {
            "user_input": sample.question,
            "reference": sample.reference_answer,
            "retrieved_contexts": sample.retrieved_contexts,
        }

    def _extract_score(self, result: Any) -> float:
        try:
            return max(0.0, min(1.0, float(result)))
        except (ValueError, TypeError) as exc:
            raise ValueError(
                f"Cannot extract {self.name} score from {type(result).__name__}: {result!r}"
            ) from exc
