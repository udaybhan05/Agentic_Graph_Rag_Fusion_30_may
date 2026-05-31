"""Faithfulness metric wrapper for RAGAS."""

from typing import Any

from retrieval_agent.evaluation.data_model import RAGSample
from retrieval_agent.evaluation.metrics.base import BaseRagasMetric


class FaithfulnessMetric(BaseRagasMetric):
    """Wrapper for RAGAS Faithfulness metric.

    Measures what fraction of answer claims are supported by the
    retrieved context. A higher score indicates the answer is more
    grounded in the provided context.
    """

    name = "faithfulness"
    display_name = "Faithfulness"
    score_interpretation = "1.0 = faithful to context, 0.0 = unfaithful"
    required_fields = {"answer", "retrieved_contexts"}
    requires_reference = False

    def _create_metric(self) -> Any:
        import instructor
        import litellm
        from ragas.llms import llm_factory
        from ragas.metrics.collections import Faithfulness

        client = instructor.from_litellm(litellm.acompletion)
        llm = llm_factory(
            self.model,
            provider="litellm",
            client=client,
            adapter="litellm",
            temperature=0,
        )
        return Faithfulness(llm=llm)

    def _build_score_kwargs(self, sample: RAGSample) -> dict[str, Any]:
        return {
            "user_input": sample.question,
            "response": sample.answer,
            "retrieved_contexts": sample.retrieved_contexts,
        }
