"""Regression guards for the ``analyze_and_plan`` tool description.

These tests pin the behavioural contract established in spec-018 follow-up:
``analyze_and_plan`` is a **selective strategic-reasoning primitive**, not
a per-round ritual, and must never be used as the final action of a turn.

The three assertions mirror three concrete misalignments the prior
docstring had with the post-017 ``<tool_policy>`` / ``<response_synthesis>``
prompt blocks, so each test is a guard against regressing that specific
misalignment.
"""

from __future__ import annotations

import re


def _norm(s: str) -> str:
    """Collapse all whitespace so line-wrap in the docstring cannot break
    substring assertions (same helper pattern used in test_agent_attrs.py)."""
    return re.sub(r"\s+", " ", s).strip().lower()


def test_description_does_not_require_every_round() -> None:
    """Prior docstring said ``REQUIRED: call after every tool round``.

    That contradicts post-tool commitment in ``<tool_policy>`` (which now
    says the next turn after non-empty sources MUST be a synthesised
    answer) and wastes a round on simple turns where the first tool
    result is already sufficient. This test guards the opposite framing
    being re-introduced.
    """
    from retrieval_agent.tools.definitions.utility.think import think_tool

    desc = _norm(think_tool.description)
    # Forbid the imperative framings the old docstring used, while allowing
    # their negated corrective forms.  We reject "required after every …"
    # only when it is NOT preceded by a negation word (not / isn't / don't /
    # never), so the corrective phrase "it is not required after every tool
    # round" still passes.
    imperative_patterns = (
        # "REQUIRED: ..." at the head of a clause — never acceptable.
        r"(?<![a-z])required:\s*call",
        # "required after every …" without a nearby negation.
        r"(?<!not )(?<!isn't )(?<!don't )(?<!never )required after every",
        # "call this tool after every tool round" — no negation should save this.
        r"(?<!do not )(?<!don't )(?<!never )call this tool after every tool round",
    )
    for pattern in imperative_patterns:
        assert re.search(pattern, desc) is None, (
            f"Tool description contains imperative phrasing matching '{pattern}' — "
            "conflicts with <tool_policy> post-tool commitment."
        )
    assert "not required after every" in desc, (
        "Tool description must explicitly tell the LLM this is selective."
    )


def test_description_has_trigger_and_skip_guidance() -> None:
    """A useful strategic-reasoning primitive needs both trigger cases
    and skip cases. One without the other is either over- or under-used.

    Triggers must cover the four real strategic decisions
    (cross-source conflict, partial-success branching, last-round
    allocation, wide fan-out). Skip cases must cover the obvious
    anti-triggers (simple first round, checkpoint-already-decisive,
    answer-ready).
    """
    from retrieval_agent.tools.definitions.utility.think import think_tool

    desc = _norm(think_tool.description)
    assert "call it when" in desc, "Trigger section must be explicit."
    assert "skip it when" in desc, "Skip section must be explicit."
    # At least one of the four canonical triggers must be referenced.
    assert any(marker in desc for marker in ("conflict", "last round", "fan-out", "branching")), (
        "Trigger list should name at least one of the four canonical cases."
    )


def test_description_forbids_stall_use() -> None:
    """Same failure mode we fixed in ``c890227`` for request_clarification:
    a zero-cost tool becoming the terminal action of a turn. The
    description must tell the LLM that calling analyze_and_plan does
    not defer synthesis; a real answer or a real tool call must follow.
    """
    from retrieval_agent.tools.definitions.utility.think import think_tool

    desc = _norm(think_tool.description)
    assert "never use it as a stall" in desc, (
        "Description must explicitly forbid analyze_and_plan as a stall — "
        "this is the same regression class we fixed for request_clarification."
    )
    assert "not a substitute for the final answer" in desc, (
        "Description must state that analyze_and_plan does not defer the final answer."
    )
    assert "do not close a turn with" in desc, (
        "Description must tell the LLM not to end a turn on analyze_and_plan."
    )


def test_tool_remains_zero_cost_configured() -> None:
    """Belt-and-braces: the docstring changes are only safe because the
    tool is still in ``graph.zero_cost_tools``. If someone removes that
    entry, the trigger list's "last round" advice would burn real budget.
    """
    from retrieval_agent.core.config import get_settings

    settings = get_settings()
    assert "analyze_and_plan" in settings.graph.zero_cost_tools, (
        "analyze_and_plan must remain in graph.zero_cost_tools — the new "
        "docstring assumes calls do not count against max_tool_iterations."
    )


def test_tool_binding_name_unchanged() -> None:
    """The ``@tool("analyze_and_plan")`` name is what the LLM emits in
    ``tool_calls``. Renaming it would be a breaking change for every
    trace, every zero-cost entry, and every prompt rule that references
    the tool. This test pins the binding name."""
    from retrieval_agent.tools.definitions.utility.think import think_tool

    assert think_tool.name == "analyze_and_plan"
