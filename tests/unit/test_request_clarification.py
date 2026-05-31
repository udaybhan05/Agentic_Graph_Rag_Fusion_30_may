"""Tests for the request_clarification tool (B4)."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from retrieval_agent.tools.definitions.utility.request_clarification import (
    ClarificationInput,
    RequestClarificationTool,
    request_clarification_tool,
)

# =============================================================================
# ClarificationInput schema validation
# =============================================================================


class TestClarificationInput:
    """Tests for the Pydantic input schema exposed to the LLM."""

    def test_valid_two_options(self):
        inp = ClarificationInput(
            question="Which rates?",
            options=["Daily rates", "Billing rates"],
        )
        assert len(inp.options) == 2
        assert inp.allow_free_text is True

    def test_valid_six_options(self):
        inp = ClarificationInput(
            question="Choose topic",
            options=["A", "B", "C", "D", "E", "F"],
        )
        assert len(inp.options) == 6

    def test_rejects_one_option(self):
        with pytest.raises(ValidationError):
            ClarificationInput(
                question="Pick one",
                options=["Only option"],
            )

    def test_rejects_seven_options(self):
        with pytest.raises(ValidationError):
            ClarificationInput(
                question="Too many",
                options=["A", "B", "C", "D", "E", "F", "G"],
            )

    def test_rejects_empty_options(self):
        with pytest.raises(ValidationError):
            ClarificationInput(question="Pick one", options=[])

    def test_allow_free_text_defaults_true(self):
        inp = ClarificationInput(
            question="q?",
            options=["opt1", "opt2"],
        )
        assert inp.allow_free_text is True

    def test_allow_free_text_can_be_false(self):
        inp = ClarificationInput(
            question="q?",
            options=["opt1", "opt2"],
            allow_free_text=False,
        )
        assert inp.allow_free_text is False

    def test_dispatch_values_default_none(self):
        # Backward-compat: omitting the field keeps the legacy shape.
        inp = ClarificationInput(question="q?", options=["a", "b"])
        assert inp.option_dispatch_values is None

    def test_dispatch_values_align_to_options(self):
        # Skill-routing case: each label maps to a slash command.
        inp = ClarificationInput(
            question="What should I create?",
            options=["HTML presentation", "PowerPoint deck"],
            option_dispatch_values=[
                "/create-presentation about X",
                "/create-deck about X",
            ],
        )
        assert inp.option_dispatch_values == [
            "/create-presentation about X",
            "/create-deck about X",
        ]

    def test_dispatch_values_can_be_partially_null(self):
        # Mixed: some labels dispatch slashes, some dispatch the label
        # verbatim (null entry).
        inp = ClarificationInput(
            question="Pick one",
            options=["Run /create-deck", "Just summarise"],
            option_dispatch_values=["/create-deck about X", None],
        )
        assert inp.option_dispatch_values == ["/create-deck about X", None]

    def test_dispatch_values_length_mismatch_rejected(self):
        # Misaligned arrays would silently dispatch wrong values on click —
        # the validator must reject loudly.
        with pytest.raises(ValidationError):
            ClarificationInput(
                question="q?",
                options=["a", "b", "c"],
                option_dispatch_values=["x", "y"],  # too short
            )


# =============================================================================
# Tool execution
# =============================================================================


class TestRequestClarificationTool:
    """Tests for the tool instance and its execution."""

    def test_tool_name(self):
        assert request_clarification_tool.name == "request_clarification"

    def test_tool_has_args_schema(self):
        assert request_clarification_tool.args_schema is ClarificationInput

    def test_sync_run_returns_json(self):
        result = request_clarification_tool._run(
            question="Which product?",
            options=["Product A", "Product B"],
            allow_free_text=True,
        )
        parsed = json.loads(result)
        assert parsed["type"] == "clarification_request"
        assert parsed["question"] == "Which product?"
        assert parsed["options"] == ["Product A", "Product B"]
        assert parsed["allow_free_text"] is True

    @pytest.mark.asyncio
    async def test_async_run_returns_json(self):
        result = await request_clarification_tool._arun(
            question="Choose topic",
            options=["Topic X", "Topic Y", "Topic Z"],
            allow_free_text=False,
        )
        parsed = json.loads(result)
        assert parsed["type"] == "clarification_request"
        assert parsed["question"] == "Choose topic"
        assert len(parsed["options"]) == 3
        assert parsed["allow_free_text"] is False

    def test_options_preserved_in_order(self):
        opts = ["First", "Second", "Third", "Fourth"]
        result = request_clarification_tool._run(
            question="Order test",
            options=opts,
        )
        parsed = json.loads(result)
        assert parsed["options"] == opts

    def test_dispatch_values_omitted_from_payload_when_none(self):
        # Legacy shape preserved — old FE clients see no new key.
        result = request_clarification_tool._run(
            question="Pick one",
            options=["A", "B"],
        )
        parsed = json.loads(result)
        assert "option_dispatch_values" not in parsed

    def test_dispatch_values_emitted_on_payload_when_provided(self):
        # New FE clients pick up the override and dispatch the slash
        # command (or other override) on click instead of the label.
        result = request_clarification_tool._run(
            question="What should I create?",
            options=["HTML presentation", "PowerPoint deck"],
            option_dispatch_values=[
                "/create-presentation about X",
                "/create-deck about X",
            ],
        )
        parsed = json.loads(result)
        assert parsed["options"] == ["HTML presentation", "PowerPoint deck"]
        assert parsed["option_dispatch_values"] == [
            "/create-presentation about X",
            "/create-deck about X",
        ]

    def test_new_instance_has_correct_defaults(self):
        tool = RequestClarificationTool()
        assert tool.name == "request_clarification"
        assert "ambiguous" in tool.description.lower()

    def test_description_mentions_options(self):
        assert "2-6" in request_clarification_tool.description


# =============================================================================
# Tool registration / metadata
# =============================================================================


class TestClarificationToolRegistration:
    """Tests that the tool integrates with the ToolRegistry correctly."""

    def test_tool_is_importable_from_package(self):
        from retrieval_agent.tools.definitions.utility import (
            request_clarification_tool as imported,
        )

        assert imported.name == "request_clarification"

    def test_schema_has_expected_fields(self):
        schema = ClarificationInput.model_json_schema()
        props = schema["properties"]
        assert "question" in props
        assert "options" in props
        assert "allow_free_text" in props

    def test_options_schema_constraints(self):
        schema = ClarificationInput.model_json_schema()
        options_prop = schema["properties"]["options"]
        assert options_prop.get("minItems") == 2
        assert options_prop.get("maxItems") == 6


class TestOptionsCoercion:
    """Defensive coercion on the ``options`` field — production caught
    (correlation ea6a577b) the agent passing ``options`` as a single
    comma-joined string instead of a list, which made the FE render no
    clickable buttons and stranded the user.

    The ``field_validator`` (mode=before) silently coerces obvious LLM
    mis-formats so the tool stays callable. Strict-list emission is
    still preferred (the validator logs a warning when coercion fires)
    so we can observe the rate in production."""

    def test_comma_separated_string_split_into_list(self):
        # The exact production failure shape — comma-joined string.
        result = ClarificationInput(
            question="pick one",
            options="Option A, Option B, Option C",  # type: ignore[arg-type]
        )
        assert result.options == ["Option A", "Option B", "Option C"]

    def test_comma_separated_string_strips_whitespace(self):
        result = ClarificationInput(
            question="pick one",
            options="  A , B  ,   C ",  # type: ignore[arg-type]
        )
        assert result.options == ["A", "B", "C"]

    def test_json_array_string_parsed_as_list(self):
        # Some LLMs emit arrays wrapped in a string — accept the
        # JSON-array form via json.loads.
        result = ClarificationInput(
            question="pick one",
            options='["A", "B"]',  # type: ignore[arg-type]
        )
        assert result.options == ["A", "B"]

    def test_list_input_preserved_as_is(self):
        # Clean path — explicit list, no coercion fires.
        result = ClarificationInput(
            question="pick one",
            options=["A", "B"],
        )
        assert result.options == ["A", "B"]

    def test_empty_string_yields_empty_list_then_min_length_rejects(self):
        # Empty string coerces to empty list; min_length=2 rejects.
        with pytest.raises(ValidationError):
            ClarificationInput(
                question="pick one",
                options="",  # type: ignore[arg-type]
            )

    def test_one_item_string_rejected_by_min_length(self):
        # Coercion produces a single-item list; min_length=2 rejects
        # so the LLM sees a clear schema error rather than a silent
        # one-option clarification (which is degenerate UX).
        with pytest.raises(ValidationError):
            ClarificationInput(
                question="pick one",
                options="OnlyOne",  # type: ignore[arg-type]
            )
