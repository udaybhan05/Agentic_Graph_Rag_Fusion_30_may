"""Request-clarification tool — structured disambiguation for ambiguous queries.

An internal (non-toggleable) tool that lets the agent ask the user a
structured question with 2-6 pre-defined options.  The tool itself does
no I/O — it serialises the question payload so the AG-UI frontend can
render an interactive clarification card.  The user's choice flows back
as a standard AG-UI ``TOOL_RESULT``, and the agent continues with the
disambiguated intent.

AG-UI protocol flow::

    Agent → TOOL_CALL_START  { tool_name: "request_clarification", ... }
    Agent → TOOL_CALL_ARGS   { question, options, allow_free_text }
    Agent → TOOL_CALL_END

    FE renders clarification UI → user clicks option

    FE → POST /copilot  (next turn with tool result)
    Agent receives TOOL_RESULT  { selected_option: "..." }
"""

from __future__ import annotations

import json
from typing import Any

import structlog
from langchain_core.tools import BaseTool
from pydantic import BaseModel, Field, field_validator, model_validator

logger = structlog.get_logger()

_MIN_OPTIONS = 2
_MAX_OPTIONS = 6


def _coerce_options(value: Any) -> list[str]:
    """Coerce ``options`` into ``list[str]``, accepting LLM mis-formats.

    Production caught (correlation ea6a577b — patcher refused, agent
    tried to ask clarification, but emitted ``options`` as a single
    comma-joined string instead of a list, ToolInvocationError, FE
    rendered no buttons). LLM tool-arg formatting on array fields is
    a known unreliable surface.

    Coercion rules:
      * ``list[str]`` → returned as-is (clean path).
      * ``str`` → split on commas. Each piece stripped; empty pieces
        dropped.
      * ``None`` → empty list (then min_length validation rejects it,
        with a clear schema error).
      * Anything else → returned untouched, lets Pydantic's normal
        type validation produce a typed error.
    """
    if isinstance(value, list):
        return [str(v) for v in value]
    if isinstance(value, str):
        # Split on commas — the dominant LLM mis-format. Some LLMs
        # also emit JSON-ish ``["a", "b"]`` wrapped in a string; try
        # JSON first, fall back to comma split.
        stripped = value.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            try:
                parsed = json.loads(stripped)
                if isinstance(parsed, list):
                    return [str(v) for v in parsed]
            except (ValueError, TypeError):
                pass
        return [piece.strip() for piece in stripped.split(",") if piece.strip()]
    if value is None:
        return []
    return value  # type: ignore[return-value]


class ClarificationInput(BaseModel):
    """Input schema exposed to the LLM via ``args_schema``.

    ``options`` are the human-readable labels rendered as buttons.
    ``option_dispatch_values`` is an OPTIONAL parallel array (same length
    and order as ``options``) that overrides what gets dispatched to the
    agent when the user clicks the button. When omitted (or an entry is
    null), the click sends the matching label verbatim — the legacy
    behaviour. When set, the click sends the dispatch value instead.

    The dispatch_value override exists for skill-routing clarifications:
    when the agent asks "what should I create?" the labels are
    human-readable ("Create an HTML presentation") but the click should
    send the canonical slash command (``/create-presentation``) so
    ``slash_dispatch_node`` fires immediately. Without this, the user
    clicks a button, the label flows as free text, the agent has no
    slash to dispatch, and we land in a multi-turn dead loop telling
    the user to type the slash they just clicked.

    The patcher's ``ClarificationOption`` (label + restated_request) has
    used this pattern since spec 024 — this generalises it to
    agent-side clarifications.
    """

    question: str = Field(description="The clarification question to ask the user")
    options: list[str] = Field(
        min_length=_MIN_OPTIONS,
        max_length=_MAX_OPTIONS,
        description=(
            "2-6 button labels for the user to choose from. MUST be a JSON array "
            'of strings (e.g. ``["Option A", "Option B"]``), NOT a single '
            "comma-separated string. The validator silently coerces obvious "
            "mistakes but logs a warning."
        ),
    )
    option_dispatch_values: list[str | None] | None = Field(
        default=None,
        description=(
            "OPTIONAL parallel array (same length/order as ``options``). When "
            "set, an entry overrides what gets dispatched to the agent on "
            "click — typically a slash command for skill-routing "
            "clarifications. Null entries fall back to the matching label. "
            "Omit entirely when every option dispatches its own label."
        ),
    )
    allow_free_text: bool = Field(
        default=True,
        description="Whether to show a free-text input alongside options",
    )

    @field_validator("options", mode="before")
    @classmethod
    def _coerce_options_field(cls, value: Any) -> list[str]:
        coerced = _coerce_options(value)
        if isinstance(value, str) and isinstance(coerced, list) and coerced:
            # Log the coercion so we can observe how often the LLM
            # mis-formats this arg in production.
            logger.warning(
                "clarification_options_string_coerced",
                raw_chars=len(value),
                option_count=len(coerced),
            )
        return coerced

    @model_validator(mode="after")
    def _validate_dispatch_values_align(self) -> ClarificationInput:
        # Length must match ``options`` exactly when provided —
        # parallel-array indexing depends on it. A misaligned LLM call
        # would silently dispatch the wrong value on click.
        if self.option_dispatch_values is None:
            return self
        if len(self.option_dispatch_values) != len(self.options):
            raise ValueError(
                f"option_dispatch_values length ({len(self.option_dispatch_values)}) "
                f"must equal options length ({len(self.options)})"
            )
        return self


class RequestClarificationTool(BaseTool):
    """Structured disambiguation tool for the AG-UI agent.

    The tool performs no computation — it serialises the question so the
    frontend can present it as an interactive card.

    XSS Safety:
        The ``question`` and ``options`` fields contain LLM-generated
        strings that are **untrusted content**.  The frontend MUST render
        them as plain text, never as raw HTML.  No server-side escaping
        is applied here because the transport is JSON (not HTML).
    """

    name: str = "request_clarification"
    description: str = (
        "Ask the user a clarification question when their query is ambiguous. "
        "Provide 2-6 specific options. Use this BEFORE searching when the query "
        "could mean multiple different things. The user will select an option or "
        "provide free text, and you will receive their choice as the tool result."
    )
    args_schema: type[BaseModel] = ClarificationInput

    def _run(
        self,
        question: str,
        options: list[str],
        allow_free_text: bool = True,
        option_dispatch_values: list[str | None] | None = None,
    ) -> str:
        # ``option_dispatch_values`` is omitted from the wire payload when
        # null — keeps the legacy shape unchanged so old FE clients that
        # don't understand the field continue to render correctly. New FE
        # clients prefer the dispatch value when present, fall back to
        # the matching label when absent or null.
        payload: dict[str, Any] = {
            "type": "clarification_request",
            "question": question,
            "options": options,
            "allow_free_text": allow_free_text,
        }
        if option_dispatch_values is not None:
            payload["option_dispatch_values"] = option_dispatch_values
        logger.info(
            "clarification_requested",
            question=question[:120],
            option_count=len(options),
            has_dispatch_overrides=option_dispatch_values is not None,
        )
        return json.dumps(payload)

    async def _arun(
        self,
        question: str,
        options: list[str],
        allow_free_text: bool = True,
        option_dispatch_values: list[str | None] | None = None,
    ) -> str:
        return self._run(question, options, allow_free_text, option_dispatch_values)


request_clarification_tool = RequestClarificationTool()
