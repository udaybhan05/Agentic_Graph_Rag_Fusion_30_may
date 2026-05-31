"""Tests for the /glass-box/tools endpoint."""

import pytest
from fastapi.testclient import TestClient
from langchain_core.tools import tool

from retrieval_agent.api.routes.tools import router
from retrieval_agent.tools.registry import (
    ToolCategory,
    ToolMetadata,
    ToolRegistry,
    reset_tool_registry,
)


@pytest.fixture(autouse=True)
def reset_registry():
    """Reset the global registry before and after each test."""
    reset_tool_registry()
    yield
    reset_tool_registry()


@pytest.fixture
def mock_registry():
    """Create a registry with test tools."""
    registry = ToolRegistry()

    @tool
    def test_retrieval(query: str) -> str:
        """Test retrieval tool."""
        return query

    @tool
    def test_utility(query: str) -> str:
        """Test utility tool."""
        return query

    registry.register(
        test_retrieval,
        ToolMetadata(
            id="test_retrieval",
            display_name="Test Retrieval",
            category=ToolCategory.RETRIEVAL,
            description="A test retrieval tool",
            icon="🔍",
        ),
    )

    registry.register(
        test_utility,
        ToolMetadata(
            id="test_utility",
            display_name="Test Utility",
            category=ToolCategory.UTILITY,
            description="A test utility tool",
            icon="🔧",
        ),
    )

    registry.mark_initialized()
    return registry


@pytest.fixture
def client(mock_registry, monkeypatch):
    """Create a test client with mocked registry."""
    from fastapi import FastAPI

    monkeypatch.setattr(
        "retrieval_agent.api.routes.tools.get_tool_registry",
        lambda: mock_registry,
    )

    app = FastAPI()
    app.include_router(router, prefix="/api")

    return TestClient(app)


# The router has prefix="/glass-box/tools", mounted at /api → /api/glass-box/tools
_BASE = "/api/glass-box/tools"


class TestListTools:
    """Tests for GET /api/glass-box/tools."""

    def test_returns_all_tools(self, client):
        """Should return all registered tools."""
        response = client.get(_BASE)
        assert response.status_code == 200

        data = response.json()
        assert "tools" in data
        assert "count" in data
        assert "categories" in data

    def test_tools_have_required_fields(self, client):
        """Each tool should have required fields including status."""
        response = client.get(_BASE)
        data = response.json()

        for tool_info in data["tools"]:
            assert "id" in tool_info
            assert "display_name" in tool_info
            assert "category" in tool_info
            assert "description" in tool_info
            assert "status" in tool_info

    def test_top_level_categories_array(self, client):
        """Response includes a sorted top-level categories array."""
        response = client.get(_BASE)
        data = response.json()

        assert isinstance(data["categories"], list)
        assert sorted(data["categories"]) == data["categories"]
        assert "retrieval" in data["categories"]
        assert "utility" in data["categories"]

    def test_categories_match_tools(self, client):
        """Top-level categories array matches categories found in tools."""
        response = client.get(_BASE)
        data = response.json()

        categories_from_tools = sorted({t["category"] for t in data["tools"]})
        assert data["categories"] == categories_from_tools

    def test_count_matches_tools_length(self, client):
        """Count should match tools array length."""
        response = client.get(_BASE)
        data = response.json()

        assert data["count"] == len(data["tools"])


class TestListToolsByCategory:
    """Tests for GET /api/glass-box/tools/by-category/{category}."""

    def test_filter_by_retrieval(self, client):
        """Should filter tools by retrieval category."""
        response = client.get(f"{_BASE}/by-category/retrieval")
        assert response.status_code == 200

        data = response.json()
        assert data["category"] == "retrieval"
        assert len(data["tools"]) == 1
        assert data["tools"][0]["id"] == "test_retrieval"

    def test_filter_by_utility(self, client):
        """Should filter tools by utility category."""
        response = client.get(f"{_BASE}/by-category/utility")
        assert response.status_code == 200

        data = response.json()
        assert data["category"] == "utility"
        assert len(data["tools"]) == 1
        assert data["tools"][0]["id"] == "test_utility"

    def test_unknown_category_returns_404(self, client):
        """Unknown category should return 404."""
        response = client.get(f"{_BASE}/by-category/unknown")
        assert response.status_code == 404


class TestGetToolDetails:
    """Tests for GET /api/glass-box/tools/{tool_id}."""

    def test_get_existing_tool(self, client):
        """Should return tool details for existing tool."""
        response = client.get(f"{_BASE}/test_retrieval")
        assert response.status_code == 200

        data = response.json()
        assert "tool" in data
        assert data["tool"]["id"] == "test_retrieval"
        assert data["tool"]["display_name"] == "Test Retrieval"

    def test_get_nonexistent_tool(self, client):
        """Should return 404 for non-existent tool."""
        response = client.get(f"{_BASE}/nonexistent")
        assert response.status_code == 404
