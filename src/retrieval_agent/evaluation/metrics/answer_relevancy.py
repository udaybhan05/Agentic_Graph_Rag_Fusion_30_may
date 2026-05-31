"""Answer Relevancy metric wrapper for RAGAS."""

from typing import Any

from retrieval_agent.evaluation.config import get_eval_settings
from retrieval_agent.evaluation.data_model import RAGSample
from retrieval_agent.evaluation.metrics.base import BaseRagasMetric


class AnswerRelevancyMetric(BaseRagasMetric):
    """Wrapper for RAGAS AnswerRelevancy metric.

    Measures how relevant the generated answer is to the user's question.
    Uses embeddings to compare generated questions from the answer
    against the original question.
    """

    name = "answer_relevancy"
    display_name = "Answer Relevancy"
    score_interpretation = "1.0 = highly relevant, 0.0 = irrelevant"
    required_fields = {"question", "answer"}
    requires_reference = False
    # Exclude only ``no_tool_conversational`` (greetings produce noisy 0.0
    # scores). ``no_tool_substantive`` IS included — a substantive question
    # answered without retrieval is exactly where hallucination can hide,
    # and answer_relevancy is the only context-free signal we have to
    # catch it.
    applies_to_categories = frozenset(("tool_using", "no_tool_substantive"))

    def __init__(
        self,
        model: str | None = None,
        embedding_model: str | None = None,
        embedding_dimensions: int | None = None,
    ):
        """Initialize with LLM and embedding models.

        Args:
            model: LLM model identifier (reads from evaluation config if not provided).
            embedding_model: Embedding model identifier (reads from evaluation config if not provided).
            embedding_dimensions: Embedding dimensions (reads from evaluation config if not provided).
        """
        if model is None or embedding_model is None or embedding_dimensions is None:
            pipeline = get_eval_settings().pipeline
            model = model or pipeline.model
            embedding_model = embedding_model or pipeline.embedding_model
            embedding_dimensions = embedding_dimensions or pipeline.embedding_dimensions
        self.embedding_model = embedding_model
        self.embedding_dimensions = embedding_dimensions
        super().__init__(model=model)

    def _create_metric(self) -> Any:
        import instructor
        import litellm
        from ragas.embeddings import LiteLLMEmbeddings
        from ragas.llms import llm_factory
        from ragas.metrics.collections import AnswerRelevancy

        client = instructor.from_litellm(litellm.acompletion)
        llm = llm_factory(
            self.model,
            provider="litellm",
            client=client,
            adapter="litellm",
            temperature=0,
        )

        embeddings = LiteLLMEmbeddings(model=self.embedding_model)

        return AnswerRelevancy(
            llm=llm,
            embeddings=embeddings,
        )

    def _build_score_kwargs(self, sample: RAGSample) -> dict[str, Any]:
        return {
            "user_input": sample.question,
            "response": sample.answer,
        }
