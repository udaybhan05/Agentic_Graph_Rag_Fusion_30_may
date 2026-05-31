"""Unit tests for trace metadata attributes (US3)."""

import sys
from unittest.mock import MagicMock, patch

from retrieval_agent.observability.attributes import compute_hash


class TestComputeHash:
    """Tests for compute_hash helper."""

    def test_returns_8_char_hex_prefix(self) -> None:
        result = compute_hash("hello world")
        assert len(result) == 8
        # Should be valid hex
        int(result, 16)

    def test_stable_output(self) -> None:
        """Same input always produces same hash."""
        assert compute_hash("test") == compute_hash("test")

    def test_different_inputs_different_hashes(self) -> None:
        assert compute_hash("model_a") != compute_hash("model_b")

    def test_empty_string(self) -> None:
        result = compute_hash("")
        assert len(result) == 8


def _mock_openinference():
    """Create mock openinference module with SpanAttributes."""
    mock_semconv = MagicMock()
    mock_semconv.trace.SpanAttributes.GRAPH_NODE_NAME = "graph.node.name"
    return mock_semconv


class TestModelAttributes:
    """Tests for model/parameter attributes set in agent node."""

    def test_model_attributes_are_set(self) -> None:
        """add_node_attributes should be called with model info after LLM invocation."""
        mock_semconv = _mock_openinference()

        with (
            patch("retrieval_agent.observability.attributes._check_openinference", return_value=True),
            patch("retrieval_agent.observability.attributes._get_current_span") as mock_span,
            patch.dict(sys.modules, {"openinference.semconv.trace": mock_semconv.trace}),
        ):
            mock_span_obj = MagicMock()
            mock_span.return_value = mock_span_obj

            from retrieval_agent.observability.attributes import add_node_attributes

            add_node_attributes(
                "agent",
                **{
                    "model.generation": "vertex_ai/gemini-2.5-flash",
                    "model.temperature": 0.1,
                    "model.max_tokens": 2048,
                },
            )

            calls = mock_span_obj.set_attribute.call_args_list
            attr_names = [c[0][0] for c in calls]
            assert "retrieval_agent.model.generation" in attr_names
            assert "retrieval_agent.model.temperature" in attr_names
            assert "retrieval_agent.model.max_tokens" in attr_names


class TestFeatureFlagAttributes:
    """Tests for feature flag attributes set at graph level."""

    def test_feature_flags_are_set(self) -> None:
        mock_semconv = _mock_openinference()

        with (
            patch("retrieval_agent.observability.attributes._check_openinference", return_value=True),
            patch("retrieval_agent.observability.attributes._get_current_span") as mock_span,
            patch.dict(sys.modules, {"openinference.semconv.trace": mock_semconv.trace}),
        ):
            mock_span_obj = MagicMock()
            mock_span.return_value = mock_span_obj

            from retrieval_agent.observability.attributes import add_node_attributes

            add_node_attributes(
                "agent",
                **{
                    "feature.reflection_enabled": True,
                    "feature.max_tool_rounds": 5,
                },
            )

            calls = mock_span_obj.set_attribute.call_args_list
            attr_names = [c[0][0] for c in calls]
            assert "retrieval_agent.feature.reflection_enabled" in attr_names
            assert "retrieval_agent.feature.max_tool_rounds" in attr_names


class TestExecutionAttributes:
    """Tests for tool_sequence and config hash attributes in finalize node."""

    def test_tool_sequence_and_config_hashes(self) -> None:
        import json

        mock_semconv = _mock_openinference()

        with (
            patch("retrieval_agent.observability.attributes._check_openinference", return_value=True),
            patch("retrieval_agent.observability.attributes._get_current_span") as mock_span,
            patch.dict(sys.modules, {"openinference.semconv.trace": mock_semconv.trace}),
        ):
            mock_span_obj = MagicMock()
            mock_span.return_value = mock_span_obj

            from retrieval_agent.observability.attributes import add_node_attributes

            tool_seq = json.dumps(["legal_search", "sql_search"])
            add_node_attributes(
                "finalize",
                **{
                    "execution.tool_sequence": tool_seq,
                    "execution.tool_rounds": 2,
                    "execution.confidence": "high",
                    "config.prompt_hash": compute_hash("system prompt"),
                    "config.settings_hash": compute_hash("vertex_ai/gemini-2.5-flash|0.1"),
                },
            )

            calls = mock_span_obj.set_attribute.call_args_list
            attr_names = [c[0][0] for c in calls]
            assert "retrieval_agent.execution.tool_sequence" in attr_names
            assert "retrieval_agent.execution.tool_rounds" in attr_names
            assert "retrieval_agent.execution.confidence" in attr_names
            assert "retrieval_agent.config.prompt_hash" in attr_names
            assert "retrieval_agent.config.settings_hash" in attr_names
