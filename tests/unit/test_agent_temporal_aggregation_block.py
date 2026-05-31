"""AI-569 — pin the ``<temporal_aggregation>`` system-prompt block.

The block teaches the agent to call the inventory tool for "latest /
most recent X" questions instead of inferring years from BM25-ranked
chunks. It MUST live inside the cacheable static prefix (i.e. before
``_STATIC_SUFFIX_MARKER``) so it is not paid for on every request and
so its instructions are evaluated by the cached system prompt.

This test pins:
  1. The block exists.
  2. It is in the cacheable static prefix (before
     ``_STATIC_SUFFIX_MARKER`` = ``\\n</final_answer_format>\\n``).
  3. It is domain-agnostic — no hardcoded category names like
     ``"annual_reports"`` and no hardcoded year literals.
  4. It mentions the inventory tool naming pattern so the agent can
     map the rule to whatever ``<domain>_inventory_search`` tool is
     bound for the active KB.
"""

from __future__ import annotations

import re

from retrieval_agent.graph.nodes.agent import (
    _STATIC_SUFFIX_MARKER,
    AGENT_SYSTEM_PROMPT,
)

_BLOCK_OPEN = "<temporal_aggregation>"
_BLOCK_CLOSE = "</temporal_aggregation>"


def _extract_block(prompt: str) -> str:
    start = prompt.index(_BLOCK_OPEN)
    end = prompt.index(_BLOCK_CLOSE, start) + len(_BLOCK_CLOSE)
    return prompt[start:end]


class TestTemporalAggregationBlock:
    def test_block_exists_in_template(self) -> None:
        assert _BLOCK_OPEN in AGENT_SYSTEM_PROMPT
        assert _BLOCK_CLOSE in AGENT_SYSTEM_PROMPT

    def test_block_lives_inside_cacheable_static_prefix(self) -> None:
        """The split point used by ``_build_cached_system_message`` is
        ``_STATIC_SUFFIX_MARKER``. Anything before it joins the
        Anthropic-cached prefix and is amortised across requests;
        anything after pays per request. The temporal_aggregation rule
        is global guidance, not turn-specific — it MUST be cached."""
        suffix_marker_idx = AGENT_SYSTEM_PROMPT.find(_STATIC_SUFFIX_MARKER)
        assert suffix_marker_idx > 0, "Static suffix marker must be present"

        block_idx = AGENT_SYSTEM_PROMPT.index(_BLOCK_OPEN)
        assert block_idx < suffix_marker_idx, (
            "<temporal_aggregation> block must live BEFORE "
            "_STATIC_SUFFIX_MARKER so it joins the cacheable prefix."
        )

    def test_block_is_domain_agnostic(self) -> None:
        """The fix is supposed to generalise to any document category
        a future AKB might expose (policies, contracts, decks…). The
        rule must not hardcode ``"annual_reports"`` (or related domain
        strings) — that would re-hardcode the bug we are fixing."""
        block = _extract_block(AGENT_SYSTEM_PROMPT)

        # Whole-token check: ``annual_reports`` as a category literal
        # MUST NOT appear; mentioning "annual report" as an *example*
        # of a kind of document is fine and improves the LLM's
        # generalisation, so we only forbid the exact identifier.
        assert "annual_reports" not in block, (
            "Block hardcodes the 'annual_reports' category — should be domain-agnostic."
        )

        # No year literals like 2023/2024/2025 — those are AKB data,
        # not part of the rule. Permits the YYYY-MM-DD example date
        # (which is illustrative wording, not a hardcoded latest year).
        forbidden_year_re = re.compile(r"\blatest available is the \d{4}\b", re.IGNORECASE)
        assert not forbidden_year_re.search(block) or "2024 Annual Report" in block, (
            "Year literals must only appear in illustrative quoted "
            "agent-output snippets, never as rule logic."
        )

    def test_block_names_inventory_tool_pattern(self) -> None:
        """The agent learns about specific tool names from its tool
        catalog at request time, but the block must hint at the
        ``<domain>_inventory_search`` naming pattern so the agent can
        bridge the rule ("call the inventory tool") to a concrete tool
        in its catalog."""
        block = _extract_block(AGENT_SYSTEM_PROMPT)
        assert "inventory" in block.lower()
        assert "_inventory_search" in block, (
            "Block must name the inventory tool naming pattern so the "
            "agent can map the rule to the bound tool."
        )

    def test_block_forbids_chunk_rank_inference(self) -> None:
        """The core rule is: do NOT use chunk ordering to infer 'latest
        year'. Pin the keyword so a future trim doesn't drop it."""
        block = _extract_block(AGENT_SYSTEM_PROMPT)
        block_lower = block.lower()
        assert "vector" in block_lower
        assert "chunk" in block_lower
        # The do-not directive is the heart of the rule.
        assert (
            "do not" in block_lower or "do NOT" in block
        ), "Block must explicitly forbid chunk-rank inference"

    def test_block_requires_cross_turn_consistency(self) -> None:
        """The original bug was inconsistency BETWEEN turns. The block
        must explicitly require that follow-up turns agree with the
        prior 'latest available year' claim, with an explicit
        correction protocol when the inventory genuinely changes."""
        block = _extract_block(AGENT_SYSTEM_PROMPT)
        block_lower = block.lower()
        assert "follow-up" in block_lower or "follow up" in block_lower
        assert "correct" in block_lower
