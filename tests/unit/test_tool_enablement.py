"""Unit tests for domain-scoped tool enablement behavior."""

from langchain_core.tools import StructuredTool

import retrieval_agent.tools as tools_module
from retrieval_agent.tools.registry.models import RegisteredTool, ToolCategory, ToolMetadata


def _make_registered_tool(tool_id: str, *, internal: bool = False, domain: str = "") -> RegisteredTool:
    """Create a minimal RegisteredTool for tests."""

    def _fn() -> str:
        return "ok"

    tool = StructuredTool.from_function(
        func=_fn,
        name=tool_id,
        description=f"{tool_id} tool",
    )
    return RegisteredTool(
        tool=tool,
        metadata=ToolMetadata(
            id=tool_id,
            display_name=tool_id,
            category=ToolCategory.RETRIEVAL,
            description=f"{tool_id} tool",
            internal=internal,
            domain=domain,
        ),
    )


class _FakeRegistry:
    """Small registry stub used to isolate enablement logic."""

    def __init__(self) -> None:
        self._tools = {
            "emagine_vector_search": _make_registered_tool("emagine_vector_search", domain="emagine"),
            "emagine_sql_search": _make_registered_tool("emagine_sql_search", internal=True, domain="emagine"),
            "emagine_graph_search": _make_registered_tool(
                "emagine_graph_search", internal=True, domain="emagine"
            ),
            "date_time": _make_registered_tool("date_time"),
        }

    def list_ids(self) -> list[str]:
        return list(self._tools.keys())

    def get(self, tool_id: str) -> RegisteredTool | None:
        return self._tools.get(tool_id)

    def list_all(self) -> list[ToolMetadata]:
        return [t.metadata for t in self._tools.values()]

    def is_executable(self, tool_id: str) -> bool:
        entry = self._tools.get(tool_id)
        return entry is not None and entry.tool is not None


def test_extract_enabled_tools_respects_enabled_flag_and_auto_inject(monkeypatch) -> None:
    """Domain enablement should auto-inject internal capabilities."""
    from retrieval_agent.graph.nodes import agent as agent_module

    monkeypatch.setattr(agent_module, "get_tool_registry", lambda: _FakeRegistry())

    state = {
        "tools": [
            {"name": "emagine_vector_search", "enabled": True},
            {"name": "date_time", "enabled": False},
        ],
        "ag_ui": {"tools": []},
    }

    enabled = set(agent_module._extract_enabled_tools(state))  # noqa: SLF001

    assert "emagine_vector_search" in enabled
    assert "emagine_sql_search" in enabled
    assert "emagine_graph_search" in enabled
    assert "date_time" not in enabled


def test_copilot_tool_definitions_hide_internal_tools(monkeypatch) -> None:
    """Copilot tools endpoint helper should exclude internal tools."""
    from retrieval_agent.api.routes import copilot as copilot_module

    monkeypatch.setattr(tools_module, "get_tool_registry", lambda: _FakeRegistry())

    exported = copilot_module._get_all_tool_definitions()  # noqa: SLF001
    names = {item["name"] for item in exported}

    assert "emagine_vector_search" in names
    assert "date_time" in names
    assert "emagine_sql_search" not in names
    assert "emagine_graph_search" not in names
