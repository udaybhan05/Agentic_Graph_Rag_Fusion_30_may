"""Spec 020 — paradigm mapping CI enforcement.

Every registered tool must resolve to exactly one paradigm. An
unmapped category would silently break the spec-020 verifier at
runtime, so we enforce the mapping at CI time against both the
live registry (real categories in use) and the full enum (future
categories).
"""

from __future__ import annotations

import pytest

from retrieval_agent.tools.registry.models import (
    _CATEGORY_TO_PARADIGM,
    ToolCategory,
    ToolMetadata,
)


class TestParadigmMapping:
    """Paradigm mapping integrity — spec 020 FR-014."""

    def test_every_enum_value_has_a_paradigm(self) -> None:
        """Adding a ToolCategory without a paradigm entry must fail loudly."""
        missing = [c for c in ToolCategory if c not in _CATEGORY_TO_PARADIGM]
        assert not missing, (
            f"ToolCategory values without a paradigm mapping: {missing}. "
            "Update _CATEGORY_TO_PARADIGM in tools/registry/models.py."
        )

    def test_paradigm_values_are_the_three_canonical_ones(self) -> None:
        """The mapping target is INTERNAL_KB | WEB | UTILITY — no drift."""
        allowed = {"INTERNAL_KB", "WEB", "UTILITY"}
        actual = set(_CATEGORY_TO_PARADIGM.values())
        assert actual.issubset(allowed), (
            f"Unexpected paradigm(s) in _CATEGORY_TO_PARADIGM: {actual - allowed}. "
            "Paradigm set is spec-locked; updating it requires a spec amendment."
        )

    def test_tool_metadata_paradigm_property_resolves_for_every_category(self) -> None:
        """Construct a minimal ToolMetadata for each category and read .paradigm."""
        for category in ToolCategory:
            meta = ToolMetadata(
                id=f"test_{category.value}",
                display_name=category.value,
                category=category,
                description="paradigm CI probe",
            )
            paradigm = meta.paradigm
            assert paradigm in ("INTERNAL_KB", "WEB", "UTILITY"), (
                f"ToolMetadata.paradigm returned {paradigm!r} for category {category}; "
                "expected one of INTERNAL_KB / WEB / UTILITY."
            )

    def test_retrieval_category_maps_to_internal_kb(self) -> None:
        """Sanity: the dominant internal-KB bucket is RETRIEVAL."""
        assert _CATEGORY_TO_PARADIGM[ToolCategory.RETRIEVAL] == "INTERNAL_KB"

    def test_personal_category_maps_to_internal_kb(self) -> None:
        """Personal RAG is an internal KB as far as the lane model is concerned."""
        assert _CATEGORY_TO_PARADIGM[ToolCategory.PERSONAL] == "INTERNAL_KB"

    def test_web_search_category_maps_to_web(self) -> None:
        assert _CATEGORY_TO_PARADIGM[ToolCategory.WEB_SEARCH] == "WEB"

    def test_utility_category_maps_to_utility(self) -> None:
        assert _CATEGORY_TO_PARADIGM[ToolCategory.UTILITY] == "UTILITY"


class TestLiveRegistryParadigms:
    """Assert every tool currently loaded by the registry has a paradigm.

    This is the runtime-anchored version of the static enum check above —
    it catches the case where a category exists in the enum but never
    reaches a real ToolMetadata, or where a new tool is registered with
    a category that the mapping covers in theory but the integration
    forgets to resolve.
    """

    def test_every_registered_tool_resolves_to_a_paradigm(self) -> None:
        """Load the shared registry and read .paradigm on every tool.

        ``get_tool_registry`` is cached via ``_get_or_create_registry``;
        we only read metadata, so a fresh-registry fixture is not required.
        """
        from retrieval_agent.tools.registry.registry import get_tool_registry

        registry = get_tool_registry()
        metas = registry.list_all()
        if not metas:
            pytest.skip("Tool registry is empty (no API keys / disabled tools).")

        for meta in metas:
            # Should not raise
            paradigm = meta.paradigm
            assert paradigm in ("INTERNAL_KB", "WEB", "UTILITY"), (
                f"Tool {meta.id} (category={meta.category}) resolved to "
                f"unexpected paradigm {paradigm!r}."
            )
