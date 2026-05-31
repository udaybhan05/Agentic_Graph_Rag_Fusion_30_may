"""Fetch RAG traces from Phoenix for evaluation."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import structlog

if TYPE_CHECKING:
    import pandas as pd

from retrieval_agent.evaluation.config import TraceFetcherConfig, get_eval_settings
from retrieval_agent.evaluation.context_utils import extract_contexts
from retrieval_agent.evaluation.data_model import RAGSample
from retrieval_agent.observability.url_utils import strip_otlp_path

logger = structlog.get_logger()


@dataclass
class TraceFilterStats:
    """Statistics about trace filtering."""

    total: int = 0
    passed: int = 0
    filtered_short_answer: int = 0
    filtered_error_status: int = 0
    filtered_span_kind: int = 0
    filtered_health_check: int = 0


class TraceFetcher:
    """Fetch RAG traces from Phoenix for evaluation.

    Queries Phoenix for traces within a time window and converts them
    to RAGSample objects for evaluation.

    Uses arize-phoenix-client API (not full arize-phoenix package).
    """

    def __init__(
        self,
        project_name: str = "retrieval-agent",
        phoenix_url: str | None = None,
    ):
        """Initialize with Phoenix connection details.

        Args:
            project_name: Phoenix project name to query.
            phoenix_url: Phoenix base URL. Uses OBSERVABILITY__ENDPOINT
                         environment variable if not provided (strips /v1/traces).
        """
        self.project_name = project_name
        # Get base URL (strip /v1/traces suffix if present from collector endpoint)
        raw_url = phoenix_url or os.environ.get("OBSERVABILITY__ENDPOINT", "http://localhost:6006")
        self.phoenix_url = strip_otlp_path(raw_url).rstrip("/")
        self._client = None
        self._client_lock = asyncio.Lock()

    async def _get_client_safe(self):
        """Thread-safe lazy initialization of Phoenix client."""
        if self._client is None:
            async with self._client_lock:
                # Double-check after acquiring lock
                if self._client is None:
                    from phoenix.client import Client

                    self._client = Client(base_url=self.phoenix_url)
        return self._client

    def _should_include_span(
        self, row: object, config: TraceFetcherConfig
    ) -> tuple[bool, str | None]:
        """Check if a span should be included based on filter config.

        Args:
            row: DataFrame row representing a span.
            config: Trace fetcher filter configuration.

        Returns:
            Tuple of (should_include, filter_reason).
            filter_reason is None if the span passes all filters.
        """
        # Filter by span_kind
        if config.required_span_kinds:
            span_kind = getattr(row, "span_kind", None) if hasattr(row, "span_kind") else None
            if span_kind is None:
                # Try dict-like access for DataFrame rows
                try:
                    span_kind = row.get("span_kind")  # type: ignore[union-attr]
                except (AttributeError, TypeError):
                    pass
            if span_kind and str(span_kind) not in config.required_span_kinds:
                return False, "span_kind"

        # Filter by status_code
        if config.exclude_status:
            status_code = None
            for col in ["status_code", "status.code", "status_message"]:
                try:
                    status_code = row.get(col)  # type: ignore[union-attr]
                except (AttributeError, TypeError):
                    pass
                if status_code:
                    break
            if status_code and str(status_code).upper() in [
                s.upper() for s in config.exclude_status
            ]:
                return False, "error_status"

        # Filter by health check patterns
        if config.health_check_patterns:
            input_value = None
            for col in ["input.value", "attributes.input.value", "input"]:
                try:
                    input_value = row.get(col)  # type: ignore[union-attr]
                except (AttributeError, TypeError):
                    pass
                if input_value:
                    break
            if input_value:
                input_stripped = str(input_value).strip().lower()
                for pattern in config.health_check_patterns:
                    if input_stripped == pattern.lower():
                        return False, "health_check"

        # Filter by answer length
        if config.min_answer_length > 0:
            answer = None
            for col in ["output.value", "attributes.output.value", "output"]:
                try:
                    answer = row.get(col)  # type: ignore[union-attr]
                except (AttributeError, TypeError):
                    pass
                if answer:
                    break
            if answer and len(str(answer)) < config.min_answer_length:
                return False, "short_answer"

        return True, None

    @staticmethod
    def _build_child_span_query():
        """Build a SpanQuery for TOOL, RETRIEVER, and LangGraph child spans."""
        from phoenix.client.types.spans import SpanFilter, SpanQuery

        return SpanQuery(
            _filter=SpanFilter(
                condition="span_kind in ('TOOL', 'RETRIEVER') or name == 'LangGraph'"
            )
        )

    def _extract_contexts_from_dataframe(self, df: pd.DataFrame) -> dict[str, list[str]]:
        """Extract retrieved contexts from TOOL/RETRIEVER spans in the DataFrame.

        Reuses the DataFrame already fetched by fetch_traces() instead of
        making a redundant second API call.

        Returns mapping of trace_id -> list of document contents.
        """
        if df.empty or "span_kind" not in df.columns:
            return {}

        # Filter for TOOL and RETRIEVER spans (domain_search creates TOOL,
        # @retriever decorator creates RETRIEVER for weaviate/neo4j)
        tool_df = df[df["span_kind"].isin(["TOOL", "RETRIEVER"])]
        if tool_df.empty:
            logger.debug("no_tool_or_retriever_spans_found")
            return {}

        # Build mapping: trace_id -> list of document contents
        contexts_map: dict[str, list[str]] = {}
        for _, row in tool_df.iterrows():
            trace_id = row.get("context.trace_id")
            if not trace_id:
                continue

            # Get tool output (contains retrieval results)
            output = row.get("attributes.output.value") or row.get("output.value")

            # For RETRIEVER spans, output is just "Retrieved N documents" —
            # actual content is in OpenInference semantic attributes
            if not output or (isinstance(output, str) and output.startswith("Retrieved ")):
                contents = self._extract_from_retriever_attributes(row)
            else:
                contents = extract_contexts(output)
            if contents:
                contexts_map.setdefault(str(trace_id), []).extend(contents)

        logger.debug(
            "contexts_extracted",
            tool_spans=len(tool_df),
            traces_with_contexts=len(contexts_map),
        )

        return contexts_map

    def _extract_from_retriever_attributes(self, row) -> list[str]:
        """Extract document contents from OpenInference RETRIEVER span attributes.

        RETRIEVER spans store documents in semantic attributes like:
        retrieval.documents.0.document.content, retrieval.documents.1.document.content, etc.

        Handles pandas NaN values and potential gaps in document indices.
        """
        import pandas as pd

        contents = []
        consecutive_misses = 0
        for i in range(50):  # reasonable upper bound
            key = f"retrieval.documents.{i}.document.content"
            val = row.get(key)
            if val is None:
                consecutive_misses += 1
                if consecutive_misses >= 3:
                    break  # no more documents likely
                continue
            consecutive_misses = 0
            if pd.notna(val) and val:
                contents.append(str(val))
        return contents

    def _extract_from_langgraph_span(self, row: object) -> tuple[str | None, str | None]:
        """Extract question and answer from a LangGraph span's messages JSON.

        LangGraph spans (from POST /copilot SSE) store input/output as JSON with
        a 'messages' array containing typed message objects.

        Args:
            row: DataFrame row for a LangGraph span.

        Returns:
            Tuple of (question, answer) or (None, None) if extraction fails.
        """
        import pandas as pd

        try:
            inp_raw = row.get("attributes.input.value") or row.get("input.value")  # type: ignore[union-attr]
            out_raw = row.get("attributes.output.value") or row.get("output.value")  # type: ignore[union-attr]

            if not inp_raw or not out_raw or not pd.notna(inp_raw) or not pd.notna(out_raw):
                return None, None

            inp_data = json.loads(str(inp_raw)) if isinstance(inp_raw, str) else inp_raw
            out_data = json.loads(str(out_raw)) if isinstance(out_raw, str) else out_raw

            # Extract question from last human message in input
            question = None
            inp_messages = inp_data.get("messages", []) if isinstance(inp_data, dict) else []
            for msg in reversed(inp_messages):
                if isinstance(msg, dict) and msg.get("type") == "human":
                    question = msg.get("content", "")
                    break

            # Extract answer from last AI message in output
            answer = None
            out_messages = out_data.get("messages", []) if isinstance(out_data, dict) else []
            for msg in reversed(out_messages):
                if isinstance(msg, dict) and msg.get("type") == "ai":
                    content = msg.get("content", "")
                    if content:  # Skip empty AI messages (tool call steps)
                        answer = content
                        break

            return question, answer

        except (json.JSONDecodeError, TypeError, AttributeError, KeyError):
            return None, None

    async def fetch_traces(
        self,
        start_time: datetime,
        end_time: datetime | None = None,
        limit: int | None = None,
    ) -> list[RAGSample]:
        """Fetch RAG traces within time window.

        Args:
            start_time: Start of time window.
            end_time: End of time window (defaults to now).
            limit: Maximum traces to fetch (default from config).

        Returns:
            List of RAGSample objects extracted from traces.

        Note:
            Uses two targeted Phoenix queries:
            1. Root spans only for question/answer extraction (efficient)
            2. TOOL/RETRIEVER + LangGraph spans via filter_condition (targeted)

            This avoids wasting the span limit on LLM/HTTP/internal spans.
        """
        if end_time is None:
            end_time = datetime.now(UTC)

        filter_config = get_eval_settings().pipeline.trace_fetcher
        client = await self._get_client_safe()
        assert client is not None  # guaranteed by _get_client_safe

        effective_limit = limit or filter_config.default_limit

        try:
            # Query 1: Root spans only — efficient, gets all question/answer pairs
            # from POST /api/internal/query traces
            root_df = await asyncio.to_thread(
                client.spans.get_spans_dataframe,
                project_name=self.project_name,
                start_time=start_time,
                end_time=end_time,
                root_spans_only=True,
                limit=effective_limit,
                timeout=15,
            )

            # Query 2: TOOL/RETRIEVER + LangGraph child spans via filter
            # - TOOL/RETRIEVER: for context extraction
            # - LangGraph: for copilot SSE question/answer extraction
            child_df = await asyncio.to_thread(
                client.spans.get_spans_dataframe,
                project_name=self.project_name,
                start_time=start_time,
                end_time=end_time,
                root_spans_only=False,
                limit=effective_limit * filter_config.span_fetch_multiplier,
                timeout=15,
                query=self._build_child_span_query(),
            )

            if root_df is None or root_df.empty:
                logger.info(
                    "no_traces_found",
                    project=self.project_name,
                    start_time=start_time.isoformat(),
                    end_time=end_time.isoformat(),
                )
                return []

            logger.debug(
                "span_queries_complete",
                root_spans=len(root_df),
                child_spans=len(child_df) if child_df is not None and not child_df.empty else 0,
            )

            # Extract question/answer pairs
            valid_spans: list[tuple[str, str | None, str, str, object, object]] = []
            seen_trace_ids: set[str] = set()

            # Build trace_id → root span_id mapping for annotation targeting
            trace_to_root_span: dict[str, str] = {}
            for idx, row in root_df.iterrows():
                trace_id = row.get("context.trace_id")
                root_span_id = row.get("context.span_id") or row.get("span_id") or idx
                if trace_id:
                    trace_to_root_span[str(trace_id)] = str(root_span_id)

            # Source 1: Root spans with direct input/output (POST /api/internal/query)
            for idx, row in root_df.iterrows():
                question = (
                    row.get("input.value") or row.get("attributes.input.value") or row.get("input")
                )
                answer = (
                    row.get("output.value")
                    or row.get("attributes.output.value")
                    or row.get("output")
                )
                if question and answer and str(question).strip() and str(answer).strip():
                    span_id = row.get("context.span_id") or row.get("span_id") or idx
                    trace_id = row.get("context.trace_id")
                    span_kind = row.get("span_kind")
                    status_code = row.get("status_code") or row.get("status.code")
                    if trace_id:
                        seen_trace_ids.add(str(trace_id))
                    valid_spans.append(
                        (
                            str(span_id),
                            str(trace_id) if trace_id else None,
                            str(question),
                            str(answer),
                            span_kind,
                            status_code,
                        )
                    )

            # Source 2: LangGraph child spans with messages JSON (POST /copilot SSE)
            if child_df is not None and not child_df.empty and "name" in child_df.columns:
                langgraph_df = child_df[child_df["name"] == "LangGraph"]
                for idx, row in langgraph_df.iterrows():
                    trace_id = row.get("context.trace_id")
                    if trace_id and str(trace_id) in seen_trace_ids:
                        continue

                    question, answer = self._extract_from_langgraph_span(row)
                    if question and answer:
                        if trace_id and str(trace_id) in trace_to_root_span:
                            span_id = trace_to_root_span[str(trace_id)]
                        else:
                            span_id = str(row.get("context.span_id") or row.get("span_id") or idx)
                        span_kind = row.get("span_kind")
                        status_code = row.get("status_code") or row.get("status.code")
                        if trace_id:
                            seen_trace_ids.add(str(trace_id))
                        valid_spans.append(
                            (
                                span_id,
                                str(trace_id) if trace_id else None,
                                question,
                                answer,
                                span_kind,
                                status_code,
                            )
                        )

            # Apply quality filters
            stats = TraceFilterStats(total=len(valid_spans))
            filtered_spans = []

            for span_id, trace_id, question, answer, span_kind, status_code in valid_spans:
                span_data = {
                    "input.value": question,
                    "output.value": answer,
                    "attributes.input.value": question,
                    "attributes.output.value": answer,
                    "span_kind": span_kind,
                    "status_code": status_code,
                }
                include, reason = self._should_include_span(span_data, filter_config)
                if not include:
                    if reason == "span_kind":
                        stats.filtered_span_kind += 1
                    elif reason == "error_status":
                        stats.filtered_error_status += 1
                    elif reason == "health_check":
                        stats.filtered_health_check += 1
                    elif reason == "short_answer":
                        stats.filtered_short_answer += 1
                    continue
                filtered_spans.append((span_id, trace_id, question, answer))

            stats.passed = len(filtered_spans)
            filtered_total = (
                stats.filtered_short_answer
                + stats.filtered_error_status
                + stats.filtered_span_kind
                + stats.filtered_health_check
            )

            if filtered_total > 0:
                logger.info(
                    "trace_filter_summary",
                    total=stats.total,
                    passed=stats.passed,
                    filtered=filtered_total,
                    filtered_short_answer=stats.filtered_short_answer,
                    filtered_error_status=stats.filtered_error_status,
                    filtered_span_kind=stats.filtered_span_kind,
                    filtered_health_check=stats.filtered_health_check,
                )

            if not filtered_spans:
                if stats.total > 0:
                    logger.warning(
                        "all_traces_filtered",
                        total=stats.total,
                        message=f"All traces filtered — 0 valid traces remain out of {stats.total}. "
                        "Check filter settings.",
                    )
                else:
                    logger.info("no_valid_traces", project=self.project_name)
                return []

            # Extract contexts from TOOL/RETRIEVER spans (from Query 2)
            if child_df is not None and not child_df.empty:
                contexts_map = self._extract_contexts_from_dataframe(child_df)
            else:
                contexts_map = {}

            # Diagnostic: show context linkage
            wanted_trace_ids = {tid for _, tid, _, _ in filtered_spans if tid}
            matched_trace_ids = wanted_trace_ids & contexts_map.keys()
            no_retrieval_ids = wanted_trace_ids - contexts_map.keys()
            if no_retrieval_ids:
                logger.info(
                    "context_linkage",
                    traces_wanted=len(wanted_trace_ids),
                    traces_with_contexts=len(matched_trace_ids),
                    traces_no_contexts=len(no_retrieval_ids),
                )

            # Build samples
            samples = []
            for span_id, trace_id, question, answer in filtered_spans:
                contexts = contexts_map.get(trace_id, []) if trace_id is not None else []
                sample = RAGSample(
                    question=question,
                    answer=answer,
                    retrieved_contexts=contexts,
                    source_span_id=span_id,
                )
                samples.append(sample)

            logger.info(
                "traces_fetched",
                project=self.project_name,
                root_spans=len(root_df),
                child_spans=len(child_df) if child_df is not None and not child_df.empty else 0,
                candidates=len(valid_spans),
                filtered=filtered_total,
                valid_samples=len(samples),
                with_contexts=sum(1 for s in samples if s.retrieved_contexts),
            )

            return samples

        except Exception as e:
            logger.error("trace_fetch_failed", project=self.project_name, error=str(e))
            raise

    async def fetch_traces_stream(
        self,
        start_time: datetime,
        end_time: datetime | None = None,
    ) -> AsyncIterator[list[RAGSample]]:
        """Stream RAG traces in configurable pages for memory-efficient processing.

        Subdivides the time range into windows and fetches each independently,
        yielding results per window before fetching the next.

        Yields:
            Lists of RAGSample objects (one list per page/window).
        """
        if end_time is None:
            end_time = datetime.now(UTC)

        config = get_eval_settings().pipeline.trace_fetcher
        page_size = config.page_size
        total_duration = (end_time - start_time).total_seconds()

        # If duration is very small or page size is large, single fetch
        if total_duration <= 0 or page_size >= config.default_limit:
            samples = await self.fetch_traces(start_time, end_time)
            if samples:
                yield samples
            return

        # Estimate number of windows needed
        # Use proportional time windows based on page_size / default_limit ratio
        num_windows = max(1, config.default_limit // page_size)
        window_seconds = total_duration / num_windows

        page_num = 0
        current_start = start_time

        while current_start < end_time:
            window_end = min(
                current_start + timedelta(seconds=window_seconds),
                end_time,
            )
            page_num += 1

            logger.debug(
                "fetching_trace_page",
                page=page_num,
                window_start=current_start.isoformat(),
                window_end=window_end.isoformat(),
            )

            samples = await self.fetch_traces(current_start, window_end, limit=page_size)

            if samples:
                logger.info(
                    "trace_page_fetched",
                    page=page_num,
                    sample_count=len(samples),
                )
                yield samples

            current_start = window_end

    async def get_trace_count(
        self,
        start_time: datetime,
        end_time: datetime | None = None,
    ) -> int:
        """Get count of traces in time window without fetching full content.

        Args:
            start_time: Start of time window.
            end_time: End of time window (defaults to now).

        Returns:
            Number of RAG traces in the time window.
        """
        if end_time is None:
            end_time = datetime.now(UTC)

        client = await self._get_client_safe()
        assert client is not None  # guaranteed by _get_client_safe

        try:
            # Fetch just root spans to count traces
            # Wrapped in to_thread because Phoenix client is synchronous
            df = await asyncio.to_thread(
                client.spans.get_spans_dataframe,
                project_name=self.project_name,
                start_time=start_time,
                end_time=end_time,
                root_spans_only=True,
                limit=10000,  # High limit for counting
            )

            return len(df) if df is not None else 0

        except Exception as e:
            logger.error(
                "trace_count_failed",
                project=self.project_name,
                error=str(e),
            )
            raise
