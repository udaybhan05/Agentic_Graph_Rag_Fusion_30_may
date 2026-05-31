"""Unit tests for copilot endpoint input validation.

Tests the defense-in-depth validation added to prevent DoS attacks
and ensure proper input sanitization.
"""

import pytest
from ag_ui.core.types import RunAgentInput, Tool
from fastapi import HTTPException

from retrieval_agent.api.routes.copilot import (
    ValidatedUserProps,
    _extract_validated_user_props,
    _filter_display_only_messages,
    _get_validation_config,
    _validate_input_bounds,
)


class TestValidationConfig:
    """Tests for validation configuration."""

    def test_config_has_expected_fields(self):
        """Config should have all validation limit fields."""
        config = _get_validation_config()
        assert hasattr(config, "max_tools_per_request")
        assert hasattr(config, "max_context_items")
        assert hasattr(config, "max_thread_id_length")
        assert hasattr(config, "max_user_id_length")
        assert hasattr(config, "max_department_length")
        assert hasattr(config, "max_role_length")

    def test_config_has_reasonable_defaults(self):
        """Default limits should be reasonable."""
        config = _get_validation_config()
        assert config.max_tools_per_request >= 10
        assert config.max_context_items >= 10
        assert config.max_thread_id_length >= 36  # UUID length


class TestValidateInputBounds:
    """Tests for _validate_input_bounds function."""

    def _create_input(
        self,
        thread_id: str = "test-thread",
        tools: list | None = None,
        context: list | None = None,
    ) -> RunAgentInput:
        """Helper to create RunAgentInput for testing."""
        return RunAgentInput(
            thread_id=thread_id,
            run_id="test-run",
            messages=[],
            tools=tools or [],
            context=context or [],
            state={},
            forwarded_props={},
        )

    def test_accepts_valid_input(self):
        """Valid input should not raise exception."""
        input_data = self._create_input(
            thread_id="valid-thread-id",
            tools=[Tool(name="tool1", description="desc", parameters={})],
            context=[],
        )
        # Should not raise
        _validate_input_bounds(input_data)

    def test_accepts_empty_input(self):
        """Empty tools and context should be valid."""
        input_data = self._create_input(tools=[], context=[])
        _validate_input_bounds(input_data)

    def test_rejects_too_many_tools(self):
        """Should reject when tools exceed limit."""
        config = _get_validation_config()
        # Create more tools than allowed
        tools = [
            Tool(name=f"tool{i}", description="desc", parameters={})
            for i in range(config.max_tools_per_request + 1)
        ]
        input_data = self._create_input(tools=tools)

        with pytest.raises(HTTPException) as exc_info:
            _validate_input_bounds(input_data)

        assert exc_info.value.status_code == 400
        assert "Too many tools" in exc_info.value.detail

    def test_rejects_too_large_context(self):
        """Should reject when context items exceed limit."""
        config = _get_validation_config()
        # Create more context items than allowed
        from ag_ui.core.types import Context

        context = [
            Context(description=f"ctx{i}", value="value")
            for i in range(config.max_context_items + 1)
        ]
        input_data = self._create_input(context=context)

        with pytest.raises(HTTPException) as exc_info:
            _validate_input_bounds(input_data)

        assert exc_info.value.status_code == 400
        assert "Context too large" in exc_info.value.detail

    def test_rejects_long_thread_id(self):
        """Should reject when thread_id exceeds length limit."""
        config = _get_validation_config()
        long_thread_id = "x" * (config.max_thread_id_length + 1)
        input_data = self._create_input(thread_id=long_thread_id)

        with pytest.raises(HTTPException) as exc_info:
            _validate_input_bounds(input_data)

        assert exc_info.value.status_code == 400
        assert "thread_id too long" in exc_info.value.detail

    def test_accepts_max_allowed_tools(self):
        """Should accept exactly the max number of tools."""
        config = _get_validation_config()
        tools = [
            Tool(name=f"tool{i}", description="desc", parameters={})
            for i in range(config.max_tools_per_request)
        ]
        input_data = self._create_input(tools=tools)
        # Should not raise
        _validate_input_bounds(input_data)


class TestFilterDisplayOnlyMessages:
    """Tests for _filter_display_only_messages — strips AG-UI ``reasoning``
    and ``activity`` messages that ``ag_ui_langgraph`` can't convert.
    """

    @staticmethod
    def _make_input(messages: list) -> RunAgentInput:
        return RunAgentInput(
            thread_id="t1",
            run_id="r1",
            messages=messages,
            tools=[],
            context=[],
            state={},
            forwarded_props={},
        )

    def test_no_op_when_no_messages(self):
        input_data = self._make_input([])
        _filter_display_only_messages(input_data)
        assert input_data.messages == []

    def test_no_op_when_only_supported_roles(self):
        from ag_ui.core.types import AssistantMessage, UserMessage

        msgs = [
            UserMessage(id="u1", content="hi"),
            AssistantMessage(id="a1", content="hello"),
        ]
        input_data = self._make_input(msgs)
        _filter_display_only_messages(input_data)
        assert len(input_data.messages) == 2
        assert [m.role for m in input_data.messages] == ["user", "assistant"]

    def test_strips_reasoning_messages(self):
        """Reasoning messages echoed back from FE replay are dropped."""
        from ag_ui.core.types import (
            AssistantMessage,
            ReasoningMessage,
            UserMessage,
        )

        msgs = [
            UserMessage(id="u1", content="explain X"),
            ReasoningMessage(id="r1", content="<thinking>...</thinking>"),
            AssistantMessage(id="a1", content="here is X"),
            UserMessage(id="u2", content="follow-up"),
        ]
        input_data = self._make_input(msgs)
        _filter_display_only_messages(input_data)

        roles = [m.role for m in input_data.messages]
        assert roles == ["user", "assistant", "user"]
        assert all(m.role != "reasoning" for m in input_data.messages)

    def test_strips_activity_messages(self):
        from ag_ui.core.types import ActivityMessage, UserMessage

        msgs = [
            UserMessage(id="u1", content="run a tool"),
            ActivityMessage(id="act1", activity_type="tool_progress", content={}),
        ]
        input_data = self._make_input(msgs)
        _filter_display_only_messages(input_data)
        assert len(input_data.messages) == 1
        assert input_data.messages[0].role == "user"

    def test_strips_mixed_display_only_messages(self):
        from ag_ui.core.types import (
            ActivityMessage,
            AssistantMessage,
            ReasoningMessage,
            UserMessage,
        )

        msgs = [
            UserMessage(id="u1", content="q"),
            ReasoningMessage(id="r1", content="thinking"),
            ActivityMessage(id="act1", activity_type="tool", content={}),
            AssistantMessage(id="a1", content="answer"),
        ]
        input_data = self._make_input(msgs)
        _filter_display_only_messages(input_data)
        assert [m.role for m in input_data.messages] == ["user", "assistant"]


class TestValidatedUserProps:
    """Tests for ValidatedUserProps Pydantic model."""

    def test_accepts_valid_props(self):
        """Valid props should be accepted."""
        props = ValidatedUserProps(
            user_id="user123",
            department="engineering",
            role="admin",
        )
        assert props.user_id == "user123"
        assert props.department == "engineering"
        assert props.role == "admin"

    def test_handles_missing_fields(self):
        """Missing fields should use defaults."""
        props = ValidatedUserProps()
        assert props.user_id == ""
        assert props.department == ""
        assert props.role == ""

    def test_handles_partial_fields(self):
        """Partial fields should work with defaults for missing."""
        props = ValidatedUserProps(user_id="user123")
        assert props.user_id == "user123"
        assert props.department == ""
        assert props.role == ""

    def test_rejects_overly_long_user_id(self):
        """Should reject user_id exceeding max length."""
        config = _get_validation_config()
        long_user_id = "x" * (config.max_user_id_length + 1)

        with pytest.raises(Exception):  # Pydantic ValidationError
            ValidatedUserProps(user_id=long_user_id)

    def test_rejects_overly_long_department(self):
        """Should reject department exceeding max length."""
        config = _get_validation_config()
        long_dept = "x" * (config.max_department_length + 1)

        with pytest.raises(Exception):  # Pydantic ValidationError
            ValidatedUserProps(department=long_dept)

    def test_rejects_overly_long_role(self):
        """Should reject role exceeding max length."""
        config = _get_validation_config()
        long_role = "x" * (config.max_role_length + 1)

        with pytest.raises(Exception):  # Pydantic ValidationError
            ValidatedUserProps(role=long_role)

    def test_accepts_max_length_fields(self):
        """Should accept fields at exactly max length."""
        config = _get_validation_config()
        props = ValidatedUserProps(
            user_id="x" * config.max_user_id_length,
            department="x" * config.max_department_length,
            role="x" * config.max_role_length,
        )
        assert len(props.user_id) == config.max_user_id_length
        assert len(props.department) == config.max_department_length
        assert len(props.role) == config.max_role_length


class TestExtractValidatedUserProps:
    """Tests for _extract_validated_user_props function."""

    def _create_input(self, forwarded_props: dict | None = None) -> RunAgentInput:
        """Helper to create RunAgentInput with forwarded_props."""
        return RunAgentInput(
            thread_id="test-thread",
            run_id="test-run",
            messages=[],
            tools=[],
            context=[],
            state={},
            forwarded_props=forwarded_props,
        )

    def test_extracts_valid_props(self):
        """Should extract and return valid props."""
        input_data = self._create_input(
            forwarded_props={
                "user_id": "user123",
                "department": "sales",
                "role": "manager",
            }
        )
        props = _extract_validated_user_props(input_data)
        assert props.user_id == "user123"
        assert props.department == "sales"
        assert props.role == "manager"

    def test_handles_none_forwarded_props(self):
        """Should handle None forwarded_props gracefully."""
        input_data = self._create_input(forwarded_props=None)
        props = _extract_validated_user_props(input_data)
        assert props.user_id == ""
        assert props.department == ""
        assert props.role == ""

    def test_handles_empty_forwarded_props(self):
        """Should handle empty forwarded_props gracefully."""
        input_data = self._create_input(forwarded_props={})
        props = _extract_validated_user_props(input_data)
        assert props.user_id == ""
        assert props.department == ""
        assert props.role == ""

    def test_ignores_extra_fields(self):
        """Should ignore extra fields in forwarded_props."""
        input_data = self._create_input(
            forwarded_props={
                "user_id": "user123",
                "extra_field": "should_be_ignored",
                "another_extra": 123,
            }
        )
        props = _extract_validated_user_props(input_data)
        assert props.user_id == "user123"
        assert not hasattr(props, "extra_field")

    def test_raises_for_invalid_props(self):
        """Should raise HTTPException for invalid props."""
        config = _get_validation_config()
        input_data = self._create_input(
            forwarded_props={
                "user_id": "x" * (config.max_user_id_length + 1),
            }
        )

        with pytest.raises(HTTPException) as exc_info:
            _extract_validated_user_props(input_data)

        assert exc_info.value.status_code == 400
        detail = exc_info.value.detail
        assert isinstance(detail, dict)
        assert detail["message"] == "Invalid forwarded_props"
        assert any(err["field"] == "user_id" for err in detail["errors"])
        # Sanity: the offending value is NOT echoed back (privacy + size).
        assert all("input" not in err for err in detail["errors"])


class TestInputValidationConfigFromSettings:
    """Tests for InputValidationConfig loaded from settings."""

    def test_config_is_accessible(self):
        """Config should be accessible from get_validation_config."""
        config = _get_validation_config()
        assert config is not None

    def test_config_values_are_positive(self):
        """All config values should be positive integers."""
        config = _get_validation_config()
        assert config.max_tools_per_request > 0
        assert config.max_context_items > 0
        assert config.max_thread_id_length > 0
        assert config.max_user_id_length > 0
        assert config.max_department_length > 0
        assert config.max_role_length > 0


class TestBoundaryConditions:
    """Tests for boundary conditions in validation."""

    def _create_input(
        self,
        thread_id: str = "test-thread",
        tools: list | None = None,
        context: list | None = None,
    ) -> RunAgentInput:
        """Helper to create RunAgentInput for testing."""
        return RunAgentInput(
            thread_id=thread_id,
            run_id="test-run",
            messages=[],
            tools=tools or [],
            context=context or [],
            state={},
            forwarded_props={},
        )

    def test_accepts_exactly_max_thread_id_length(self):
        """Should accept thread_id at exactly max length."""
        config = _get_validation_config()
        max_thread_id = "x" * config.max_thread_id_length
        input_data = self._create_input(thread_id=max_thread_id)
        # Should not raise
        _validate_input_bounds(input_data)

    def test_rejects_one_over_max_thread_id_length(self):
        """Should reject thread_id one character over max."""
        config = _get_validation_config()
        long_thread_id = "x" * (config.max_thread_id_length + 1)
        input_data = self._create_input(thread_id=long_thread_id)

        with pytest.raises(HTTPException) as exc_info:
            _validate_input_bounds(input_data)
        assert exc_info.value.status_code == 400

    def test_accepts_empty_thread_id(self):
        """Should accept empty thread_id (optional field)."""
        input_data = self._create_input(thread_id="")
        # Should not raise - empty string is valid
        _validate_input_bounds(input_data)

    def test_pydantic_rejects_none_tools(self):
        """Pydantic enforces tools cannot be None (defense in depth)."""
        with pytest.raises(Exception):  # Pydantic ValidationError
            RunAgentInput(
                thread_id="test",
                run_id="test-run",
                messages=[],
                tools=None,  # type: ignore - testing None handling
                context=[],
                state={},
                forwarded_props={},
            )

    def test_pydantic_rejects_none_context(self):
        """Pydantic enforces context cannot be None (defense in depth)."""
        with pytest.raises(Exception):  # Pydantic ValidationError
            RunAgentInput(
                thread_id="test",
                run_id="test-run",
                messages=[],
                tools=[],
                context=None,  # type: ignore - testing None handling
                state={},
                forwarded_props={},
            )
