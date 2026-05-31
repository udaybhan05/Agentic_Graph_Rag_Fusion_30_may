"""Shared text extraction from tool/retrieval outputs for evaluation.

Used by both ``TraceFetcher`` (batch evaluation) and ``run_online_evaluation``
(online evaluation) to ensure both paths extract identical context strings,
keeping faithfulness scores comparable.
"""

from __future__ import annotations

import json


def extract_contexts(tool_output: str | None) -> list[str]:
    """Extract plain-text document contents from a tool output string.

    Handles the three formats produced by domain-search tools:

    - **Flat list**: ``[{"content": "...", "score": ...}, ...]``
      (LangChain StructuredTool serialization from domain_search)
    - **Wrapped dict**: ``{"results": [{"content": "..."}, ...]}``
    - **Nested JSON string**: ``{"content": "{\"results\": [...]}"}``
      (double-encoded output)

    Unparseable or empty inputs return an empty list — never raise.

    Args:
        tool_output: Raw string output from a ToolMessage or span attribute.

    Returns:
        List of non-empty content strings extracted from the output.
    """
    if not tool_output:
        return []

    try:
        data = json.loads(tool_output) if isinstance(tool_output, str) else tool_output

        # Unwrap double-encoded "content" envelope
        if isinstance(data, dict) and "content" in data and len(data) == 1:
            inner = data["content"]
            if isinstance(inner, str):
                try:
                    data = json.loads(inner)
                except (json.JSONDecodeError, ValueError):
                    # If inner is not JSON, it's a plain string content
                    return [inner] if inner.strip() else []

        # Normalize to a list of result dicts
        if isinstance(data, dict):
            results = data.get("results", [])
        elif isinstance(data, list):
            results = data
        else:
            return []

        contents: list[str] = []
        for item in results:
            if isinstance(item, dict):
                content = item.get("content", "")
                if content and isinstance(content, str) and content.strip():
                    contents.append(content)

        return contents

    except (json.JSONDecodeError, TypeError, AttributeError, ValueError):
        return []
