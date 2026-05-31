"""Log evaluation results back to Phoenix as annotations."""

import asyncio

import structlog

from retrieval_agent.evaluation.data_model import EvaluationResult
from retrieval_agent.observability.span_annotations import get_phoenix_client
from retrieval_agent.observability.spans import create_span

logger = structlog.get_logger()


class ResultLogger:
    """Log evaluation results back to Phoenix as annotations.

    Uses the shared Phoenix client singleton from
    ``observability.span_annotations.get_phoenix_client()``.
    """

    def __init__(
        self,
        project_name: str = "retrieval-agent",
    ):
        """Initialize with Phoenix project name.

        Args:
            project_name: Phoenix project name for logging context.
        """
        self.project_name = project_name

    async def log_result(self, result: EvaluationResult) -> bool:
        """Log single evaluation result to Phoenix.

        Args:
            result: Evaluation result to log.

        Returns:
            True if logged successfully.

        Note:
            Logs as annotation with:
            - name: result.evaluator_type
            - score: result.score
            - label: result.label
            - explanation: result.explanation
        """
        if not result.succeeded:
            logger.warning(
                "skipping_failed_result",
                span_id=result.span_id,
                evaluator=result.evaluator_type,
                error=result.error,
            )
            return False

        try:
            client = get_phoenix_client()
            if client is None:
                logger.debug("phoenix_client_unavailable", span_id=result.span_id)
                return False

            # Log evaluation as span annotation using Phoenix client API
            # Wrapped in to_thread because Phoenix client is synchronous
            await asyncio.to_thread(
                client.spans.add_span_annotation,
                span_id=result.span_id,
                annotation_name=result.evaluator_type,
                annotator_kind="LLM",
                score=result.score,
                label=result.label,
                explanation=result.explanation,
                metadata={
                    "display_name": result.display_name,
                    "score_interpretation": result.score_interpretation,
                    "model_used": result.model_used,
                    "latency_ms": result.latency_ms,
                    "evaluated_at": result.evaluated_at.isoformat(),
                },
            )

            logger.debug(
                "result_logged",
                span_id=result.span_id,
                evaluator=result.evaluator_type,
                score=result.score,
            )

            return True

        except Exception as e:
            logger.error(
                "result_logging_failed",
                span_id=result.span_id,
                evaluator=result.evaluator_type,
                error=str(e),
            )
            return False

    async def log_results_batch(
        self,
        results: list[EvaluationResult],
        concurrency: int = 10,  # noqa: ARG002 — kept for back-compat; bulk API self-chunks
    ) -> tuple[int, int]:
        """Log multiple results via Phoenix client 2.4's bulk dataframe API.

        Replaced the previous ``asyncio.Semaphore`` fan-out. ``log_span_annotations_dataframe``
        chunks internally at 100 rows and issues one HTTP request per chunk, cutting a
        100-result batch from ~10 sequential round-trips to ~1.

        Returns:
            Tuple of (successful_count, failed_count). Failures here mean the whole
            batch request raised; per-row partial failures aren't returned by the
            bulk API, so we attribute all rows to success or failure as one.
        """
        if not results:
            return (0, 0)

        candidates = [r for r in results if r.succeeded]
        skipped = len(results) - len(candidates)
        for r in results:
            if not r.succeeded:
                logger.warning(
                    "skipping_failed_result",
                    span_id=r.span_id,
                    evaluator=r.evaluator_type,
                    error=r.error,
                )

        if not candidates:
            return (0, len(results))

        with create_span(
            name="log_results_batch",
            attributes={"result_count": len(results), "skipped": skipped},
        ) as span:
            client = get_phoenix_client()
            if client is None:
                logger.debug("phoenix_client_unavailable", count=len(candidates))
                span.set_attribute("successful", 0)
                span.set_attribute("failed", len(results))
                return (0, len(results))

            try:
                import pandas as pd

                df = pd.DataFrame(
                    [
                        {
                            "span_id": r.span_id,
                            "name": r.evaluator_type,
                            "annotator_kind": "LLM",
                            "label": r.label,
                            "score": r.score,
                            "explanation": r.explanation,
                            "metadata": {
                                "display_name": r.display_name,
                                "score_interpretation": r.score_interpretation,
                                "model_used": r.model_used,
                                "latency_ms": r.latency_ms,
                                "evaluated_at": r.evaluated_at.isoformat(),
                            },
                        }
                        for r in candidates
                    ]
                )
                # Phoenix client is sync; offload so we don't block the event loop.
                await asyncio.to_thread(client.spans.log_span_annotations_dataframe, dataframe=df)
                successful = len(candidates)
                failed = skipped
            except Exception as exc:
                logger.error(
                    "batch_logging_failed",
                    count=len(candidates),
                    error=str(exc),
                )
                successful = 0
                failed = len(results)

            span.set_attribute("successful", successful)
            span.set_attribute("failed", failed)

        logger.info(
            "batch_logging_complete",
            total=len(results),
            successful=successful,
            failed=failed,
        )

        return (successful, failed)
