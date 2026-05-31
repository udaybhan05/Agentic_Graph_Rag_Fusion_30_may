"""Tool Registry Models.

Defines the data structures for tool registration and metadata.
"""

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Literal

from langchain_core.tools import BaseTool


class ToolCategory(str, Enum):
    """Categories for organizing tools in the UI."""

    RETRIEVAL = "retrieval"  # Knowledge base search tools (Weaviate, Neo4j)
    WEB_SEARCH = "web_search"  # Internet search tools (Tavily)
    UTILITY = "utility"  # Utility tools (date/time, currency, calculator)
    PERSONAL = "personal"  # Personal RAG tools (personal-mini-rag)
    THINKY_ACTIONS = "thinky_actions"  # Content-generation skills (decks, HTML, …)


#: Coarse paradigm classification used by the spec-020 tool-lane
#: verifier. Every registered tool maps to exactly one paradigm via
#: ``_CATEGORY_TO_PARADIGM`` below.
#:
#: INTERNAL_KB — deployment-owned retrieval (KB vector / SQL / graph, personal RAG)
#: WEB         — outside-world retrieval (perplexity, tavily, web_research)
#: UTILITY     — non-evidence helpers (date, currency, mermaid, clarification, think)
ToolParadigm = Literal["INTERNAL_KB", "WEB", "UTILITY"]


_CATEGORY_TO_PARADIGM: dict[ToolCategory, ToolParadigm] = {
    ToolCategory.RETRIEVAL: "INTERNAL_KB",
    ToolCategory.PERSONAL: "INTERNAL_KB",
    ToolCategory.WEB_SEARCH: "WEB",
    ToolCategory.UTILITY: "UTILITY",
    # Thinky Actions are production / generation tools, NOT evidence
    # sources. They never add to grounding the way a retrieval tool does,
    # so they map to the UTILITY paradigm — matches how the spec-020
    # verifier treats ``analyze_and_plan`` and ``request_clarification``.
    ToolCategory.THINKY_ACTIONS: "UTILITY",
}


@dataclass(frozen=True, slots=True)
class ToolMetadata:
    """Metadata for frontend display and configuration.

    This is separate from the tool itself to allow UI customization
    without modifying the underlying LangChain tool.
    """

    id: str
    """Unique identifier for the tool (e.g., 'weaviate', 'tavily_search')."""

    display_name: str
    """Human-readable name for UI display (e.g., 'Vector Search')."""

    category: ToolCategory
    """Category for grouping in the UI."""

    description: str
    """Short one-line description for tooltips and config panels."""

    long_description: str = ""
    """Rich multi-paragraph description for the toolbox page.
    Supports markdown/plain text with usage guidance, example queries,
    and "turn it on when..." advice. Optional — omitted from API if empty."""

    prompt_description: str = ""
    """LLM-facing description for planning/prompt injection.

    If empty, callers should fall back to ``description``. This allows
    concise frontend copy while keeping richer model-facing guidance.
    """

    icon: str = ""
    """Optional emoji/icon for visual identification."""

    requires_api_key: bool = False
    """Whether this tool requires an external API key."""

    enabled_by_default: bool = False
    """Whether this tool should be enabled by default in new sessions."""

    usage_guidance_for_llm: str = ""
    """LLM-facing usage guidance injected into the system prompt when this
    tool is enabled.  Describes WHEN to use it, typical query patterns,
    and how it relates to other tools.  Kept in tools.yaml for easy editing."""

    usage_guidance_for_fe: dict[str, str] = field(default_factory=dict)
    """Structured frontend usage guidance with ``turn_on`` and ``leave_off``
    keys displayed in the tool toggle UI."""

    example_query: str = ""
    """Example query/prompt shown in the FE tool card."""

    status: str = "active"
    """Tool availability status: ``"active"`` or ``"coming_soon"``."""

    internal: bool = False
    """If True, this tool is not shown in frontend/API tool listings.
    Internal tools (like 'think') are auto-injected by the agent and
    not user-toggled."""

    domain: str = ""
    """Parent domain ID for internal capability tools (e.g. "emagine").
    When non-empty on an internal tool, the agent auto-injects the tool
    whenever that domain is enabled in the request.
    """

    max_result_chars: int = 0
    """Overall safety cap on the entire tool output (chars).
    0 means no limit.  Applied AFTER per-chunk capping as a final
    safety net.  Retrieval tools should use 0."""

    max_chars_per_chunk: int = 0
    """Per-result/chunk cap (chars).  When > 0, the tool node parses
    the output as JSON and truncates each individual result item's
    text fields (``content``, ``raw_content``) independently.
    This ensures no result is *fully* lost — each chunk keeps its
    beginning even if the total output is large.
    0 means no per-chunk capping (rely on max_result_chars only)."""

    fallback_tools: list[str] = field(default_factory=list)
    """Deterministic fallback tool IDs when this tool returns no data/errors."""

    source: str = ""
    """Origin of the tool definition. Empty for native LRA tools
    (retrieval, utility, web); set to ``"thinky_actions"`` for tools
    generated from the Thinky Actions catalog. Exposed in the
    ``/api/glass-box/tools`` listing so the FE / debug view can tell
    catalog-sourced bindings apart from hand-written ones."""

    slash_command: str = ""
    """FE-facing slash command associated with the tool (e.g.
    ``/create-deck`` for the ``powerpoint-deck`` skill). Used by the
    ``slash_dispatch`` graph node to map an inbound slash turn to a
    bound tool. Empty for tools that are never triggered by slash."""

    @property
    def paradigm(self) -> ToolParadigm:
        """Spec-020 coarse paradigm classification derived from ``category``.

        Every registered tool has exactly one paradigm. The mapping is
        declared in ``_CATEGORY_TO_PARADIGM``; a new ToolCategory without
        a mapping entry makes this property raise ``KeyError`` at first
        access, which surfaces at startup via the paradigm-registration
        CI test in ``tests/unit/test_paradigm_mapping.py``.
        """
        return _CATEGORY_TO_PARADIGM[self.category]

    @property
    def is_visible_to_frontend(self) -> bool:
        """Whether this tool should appear in frontend API listings.

        Internal domain sub-capabilities (e.g. emagine_sql_search) are hidden
        because they are auto-injected when their parent domain is enabled.
        Standalone internal tools (analyze_and_plan, request_clarification)
        remain visible so the FE can include them in the tools array.

        The sentinel domain ``"internal"`` marks always-on internal tools that
        are NOT tied to a specific KB domain and should stay visible.
        """
        return not (self.internal and self.domain and self.domain != "internal")

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary for API response."""
        result: dict[str, Any] = {
            "id": self.id,
            "display_name": self.display_name,
            "category": self.category.value,
            "description": self.description,
            "icon": self.icon,
            "requires_api_key": self.requires_api_key,
            "enabled_by_default": self.enabled_by_default,
            "status": self.status,
        }
        if self.long_description:
            result["long_description"] = self.long_description
        if self.usage_guidance_for_fe:
            result["usage_guidance"] = self.usage_guidance_for_fe
        if self.example_query:
            result["example_query"] = self.example_query
        if self.source:
            result["source"] = self.source
        if self.slash_command:
            result["slash_command"] = self.slash_command
        return result


@dataclass
class RegisteredTool:
    """A tool registered in the registry with its metadata.

    Bundles together the actual LangChain tool instance with
    our custom metadata for UI display and configuration.

    When ``tool`` is None the entry is metadata-only — visible in
    API listings but not executable (e.g. Tavily without an API key).
    """

    tool: BaseTool | None
    """The LangChain tool instance, or None for metadata-only entries."""

    metadata: ToolMetadata
    """Display/config metadata for the frontend."""

    config: dict[str, Any] = field(default_factory=dict)
    """Optional tool-specific configuration (e.g., API keys, limits)."""


@dataclass(frozen=True, slots=True)
class ToolResult:
    """Result from a tool execution.

    Normalizes results from different tool types into a common format
    for the fuse node to process.
    """

    tool_id: str
    """ID of the tool that produced this result."""

    success: bool
    """Whether the tool executed successfully."""

    data: list[dict[str, Any]] = field(default_factory=list)
    """Result data (list of documents/items)."""

    error: str | None = None
    """Error message if execution failed."""

    metadata: dict[str, Any] = field(default_factory=dict)
    """Additional metadata (latency, token count, etc.)."""

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary."""
        return {
            "tool_id": self.tool_id,
            "success": self.success,
            "data": self.data,
            "error": self.error,
            "metadata": self.metadata,
        }


@dataclass(frozen=True, slots=True)
class ToolOutputMeta:
    """Normalized quality metadata emitted per tool execution.

    Two fields carry analytics / reflection signals that are not otherwise
    recoverable after the agent mutates the message stream (e.g. via reflect
    or a tool-rerun):

    ``query``
        The tool-input query text (best-effort). Used by ``finalize`` to
        populate ``ExecutionMeta.search_queries`` / the ``tool_sequence``
        attribute even for graph / SQL / vector tools where the agent later
        re-writes or discards the associated ``AIMessage.tool_calls``.

    ``sources_digest``
        A short deterministic fingerprint (first 12 hex chars of a SHA-1) of
        the result set. Identical queries returning the same sources will
        share a digest, which ``reflect`` uses to detect "agent just re-ran
        the same tool with the same result" and hint the agent to finalize.
        Empty string when no sources are returned.
    """

    tool_id: str
    status: str  # success | empty | error
    result_count: int
    is_empty: bool
    has_errors: bool
    latency_ms: int
    max_relevance_score: float = 0.0
    error_detail: str = ""
    fallback_tools: list[str] = field(default_factory=list)
    query: str = ""
    sources_digest: str = ""
    # Spec 024 — plan-as-canonical-artifact handles populated by Thinky
    # Actions skills running on the planner+renderer path. ``None``/empty
    # for legacy LLM-loop runs and for non-skill tools (graph search,
    # vector search, etc.). FE reads these via the AG-UI tool-call meta
    # to render the inline plan summary + Edit affordances.
    plan_id: str = ""
    plan_summary: dict[str, Any] | None = None
    plan_url: str = ""
    # Patcher-refusal-with-suggestions surfaces here when the upstream
    # skill returned ``status: needs_clarification``. The FE reads
    # this via the AG-UI tool-call meta and renders a clarification
    # card (rationale + clickable suggestion buttons) directly —
    # replacing the legacy "agent calls request_clarification as a
    # follow-up" round-trip. ``None`` for every other status.
    clarification: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary form for state serialization."""
        return {
            "tool_id": self.tool_id,
            "status": self.status,
            "result_count": self.result_count,
            "is_empty": self.is_empty,
            "has_errors": self.has_errors,
            "latency_ms": self.latency_ms,
            "max_relevance_score": self.max_relevance_score,
            "error_detail": self.error_detail,
            "fallback_tools": self.fallback_tools,
            "query": self.query,
            "sources_digest": self.sources_digest,
            "plan_id": self.plan_id,
            "plan_summary": self.plan_summary,
            "plan_url": self.plan_url,
            "clarification": self.clarification,
        }
