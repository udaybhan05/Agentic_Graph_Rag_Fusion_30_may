"""Pin: ``<artifact_skills>`` block is rendered from the live registry.

Background: the agent prompt previously hardcoded slash command names
(``/create-html-presentation``, ``/create-html-landing-page``) that did
NOT exist in any catalog — pure prompt hallucinations. Multi-turn dead
loops resulted: user asks for a presentation, agent quotes a fake
slash, user types it, slash_dispatch fails, agent quotes the same fake
slash again.

The fix sources slashes from ``ToolMetadata.slash_command`` (which is
itself sourced from each skill's ``SKILL.md`` frontmatter via the
Thinky-Actions catalog importer). These tests pin that the block:
  * lists every Thinky-Actions skill that has a slash;
  * does NOT contain the hallucinated variants;
  * is empty when no Thinky skills are registered (unit-test default).
"""

from __future__ import annotations

from langchain_core.tools import BaseTool
from pydantic import BaseModel

from retrieval_agent.graph.nodes.agent import _build_artifact_skills_block
from retrieval_agent.tools.registry.models import (
    RegisteredTool,
    ToolCategory,
    ToolMetadata,
)
from retrieval_agent.tools.registry.registry import ToolRegistry


class _NoopTool(BaseTool):
    name: str = "x"
    description: str = "x"
    args_schema: type[BaseModel] | None = None

    def _run(self, *args, **kwargs):  # noqa: D401 — test stub
        return ""


def _registry_with(metas: list[ToolMetadata]) -> ToolRegistry:
    """Construct a registry pre-populated with the given metadata."""
    reg = ToolRegistry()
    for meta in metas:
        # Use the internal store directly so we don't need real BaseTool
        # instances — the block-builder only reads metadata.
        reg._tools[meta.id] = RegisteredTool(tool=_NoopTool(name=meta.id), metadata=meta)
    return reg


def _meta(
    *,
    tool_id: str,
    slash: str,
    description: str,
    source: str = "thinky_actions",
) -> ToolMetadata:
    return ToolMetadata(
        id=tool_id,
        display_name=tool_id.replace("_", " ").title(),
        description=description,
        category=ToolCategory.UTILITY,
        slash_command=slash,
        source=source,
    )


class TestArtifactSkillsBlock:
    def test_empty_when_no_thinky_skills(self) -> None:
        # Unit-test default: only native LRA tools (source="" or other).
        reg = _registry_with(
            [
                _meta(
                    tool_id="domain_search",
                    slash="",
                    description="Search the KB.",
                    source="",
                ),
            ]
        )
        assert _build_artifact_skills_block(reg) == ""

    def test_lists_canonical_slashes_sorted(self) -> None:
        reg = _registry_with(
            [
                _meta(
                    tool_id="powerpoint_deck",
                    slash="/create-deck",
                    description="Create an on-brand emagine PowerPoint deck.",
                ),
                _meta(
                    tool_id="html_presentation",
                    slash="/create-presentation",
                    description="Create a single-file HTML slide deck on brand.",
                ),
                _meta(
                    tool_id="html_landing_pages",
                    slash="/create-landing-page",
                    description="Create an on-brand HTML landing page or dashboard.",
                ),
            ]
        )
        block = _build_artifact_skills_block(reg)
        assert "<artifact_skills>" in block
        # All three canonical slashes present.
        assert "`/create-deck`" in block
        assert "`/create-presentation`" in block
        assert "`/create-landing-page`" in block
        # The hallucinated variants must NEVER appear.
        assert "/create-html-presentation" not in block
        assert "/create-html-landing-page" not in block
        # Sorted alphabetically — deterministic ordering for cache hits.
        idx_deck = block.index("`/create-deck`")
        idx_landing = block.index("`/create-landing-page`")
        idx_pres = block.index("`/create-presentation`")
        assert idx_deck < idx_landing < idx_pres

    def test_skips_thinky_skills_without_a_slash(self) -> None:
        # A Thinky-Actions skill with no slash (utility-style, e.g. a
        # background-only worker) shouldn't be advertised to the user.
        reg = _registry_with(
            [
                _meta(
                    tool_id="background_worker",
                    slash="",
                    description="Internal Thinky worker — no slash.",
                ),
                _meta(
                    tool_id="powerpoint_deck",
                    slash="/create-deck",
                    description="Create an on-brand emagine PowerPoint deck.",
                ),
            ]
        )
        block = _build_artifact_skills_block(reg)
        assert "/create-deck" in block
        assert "background_worker" not in block

    def test_excludes_native_lra_slashes(self) -> None:
        # Native LRA tools (source != "thinky_actions") may carry a
        # slash for display only — the block is specifically about
        # artifact-generating Thinky skills.
        reg = _registry_with(
            [
                _meta(
                    tool_id="some_native",
                    slash="/native-slash",
                    description="Native LRA helper.",
                    source="",
                ),
                _meta(
                    tool_id="powerpoint_deck",
                    slash="/create-deck",
                    description="Create an on-brand emagine PowerPoint deck.",
                ),
            ]
        )
        block = _build_artifact_skills_block(reg)
        assert "/create-deck" in block
        assert "/native-slash" not in block

    def test_block_warns_against_inventing_slash_variants(self) -> None:
        reg = _registry_with(
            [
                _meta(
                    tool_id="html_presentation",
                    slash="/create-presentation",
                    description="Create a single-file HTML slide deck on brand.",
                ),
            ]
        )
        block = _build_artifact_skills_block(reg)
        # The whole point of this block — anti-hallucination instruction
        # must be present so the model doesn't drift.
        assert "do not invent variants" in block.lower()
