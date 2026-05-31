"""Pydantic models for API request/response schemas."""

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class UserContext(BaseModel):
    """User context passed from GlassBox Backend."""

    user_id: str | None = Field(
        default=None,
        description="User ID for tracing/monitoring",
    )
    department: str | None = Field(
        default=None,
        description="User's department (maps to allowed data sources)",
        examples=["legal_dept", "sales_dept"],
    )
    role: str | None = Field(
        default=None,
        description="User's role (affects tool access)",
        examples=["user", "admin"],
    )
    template_prompt: str | None = Field(
        default=None,
        max_length=20_000,
        description=(
            "Optional persona / predefined-prompt text appended to the agent "
            "system prompt. When the text contains canonical strict-output "
            "patterns (e.g. 'ANSWER ONLY YES OR NO'), server-side strict "
            "enforcement clamps the visible final answer. Mirrors the "
            "`template_prompt` field on the AG-UI `forwardedProps` payload "
            "consumed by /copilot."
        ),
        examples=["Answer only YES or NO. Never explain."],
    )


class QueryRequest(BaseModel):
    """Request model for retrieval queries."""

    query: str = Field(
        ...,
        min_length=1,
        max_length=10000,
        description="The question to answer",
        examples=["What billing plans are available for consulting services?"],
    )

    # Conversation tracking
    conversation_id: str | None = Field(
        default=None,
        description="Unique conversation ID for multi-turn context. If not provided, generates a new one.",
        examples=["conv-abc123", "user-456-session-789"],
    )

    # User context (from GlassBox Backend headers, or can be passed in body)
    user_context: UserContext | None = Field(
        default=None,
        description="User context (user_id, department, role). Usually passed in headers on thread init.",
    )

    # Retrieval configuration
    limit: int = Field(
        default=10,
        ge=1,
        le=100,
        description="Maximum results to retrieve per source",
    )

    # Response options
    include_sources: bool = Field(
        default=True,
        description="Include source details in response",
    )

    # Tool selection (AG-UI format for CopilotKit compatibility)
    tools: list[dict[str, Any]] | None = Field(
        default=None,
        description=(
            "AG-UI format tools array. Each tool should have 'name', 'description', and 'parameters'. "
            "If None, the API auto-enables a grounded default profile "
            "(retrieval + personal tools, plus lightweight date_time utility). "
            "If empty list ([]), bypasses tools for direct LLM completion. "
            "Get available tools from GET /api/glass-box/tools."
        ),
        examples=[
            [
                {
                    "name": "legal",
                    "description": "Legal documents KB",
                    "parameters": {"type": "object", "properties": {}},
                },
                {
                    "name": "date_time",
                    "description": "Current time",
                    "parameters": {"type": "object", "properties": {}},
                },
            ]
        ],
    )

    # Model override for evaluation/testing
    model_override: str | None = Field(
        default=None,
        description=(
            "Override the default LLM model for this request. "
            "Useful for A/B testing and model comparison evaluations. "
            "Must be a valid LiteLLM model string."
        ),
        examples=["vertex_ai/gemini-2.5-flash", "gpt-4o", "claude-3-5-sonnet-20241022"],
    )


class SourceInfo(BaseModel):
    """Information about a source used in the answer."""

    ref: int = Field(description="Reference number used in the answer text (e.g., [1], [2])")
    id: str = Field(description="Unique identifier for this source")
    content: str = Field(description="Content snippet from this source")
    source: str = Field(
        description="Tool/source that provided this result (e.g., legal, bids, tavily_search)"
    )
    score: float = Field(description="Relevance score (RRF fused)")
    metadata: dict[str, Any] = Field(
        default_factory=dict,
        description="Additional metadata (document_id, label, etc.)",
    )


class QueryMetadata(BaseModel):
    """Metadata about query execution.

    Mirrors ``ExecutionMeta`` from the graph state so the REST client
    sees the same observability signals that Phoenix records.  All new
    fields are optional / default-safe so existing consumers that only
    read ``total_latency_ms`` + ``tokens_used`` keep working.
    """

    total_latency_ms: float = Field(description="Total request latency in milliseconds")
    retrieval_latency_ms: float = Field(
        default=0.0, description="Parallel retrieval latency in milliseconds"
    )
    generation_latency_ms: float = Field(description="LLM generation latency in milliseconds")
    tokens_used: int = Field(description="Total LLM tokens consumed (input + output)")
    input_tokens: int = Field(default=0, description="Prompt tokens consumed by the LLM")
    output_tokens: int = Field(default=0, description="Completion tokens produced by the LLM")
    reasoning_tokens: int = Field(
        default=0,
        description=(
            "Extended-thinking / o-series reasoning tokens summed across LRA agent calls + "
            "every Thinky skill call. Billed as part of ``output_tokens``; surfaced separately "
            "so dashboards can show 'N output, M of which reasoning'."
        ),
    )
    total_cost_usd: float = Field(
        default=0.0,
        description=(
            "Total USD cost for the turn. Covers LRA's own LLM calls "
            "(gate / agent / direct_response / judge), tool calls "
            "(Perplexity, AKB-reported sub-operations), and every Thinky "
            "skill call. Mirror of the cost_records sum for this request."
        ),
    )
    lra_cost_usd: float = Field(
        default=0.0,
        description=(
            "USD cost attributable to LRA's own agent LLM calls, cache-discount aware "
            "via ``langchain-litellm`` ≥ 0.6.4's ``input_token_details`` breakdown."
        ),
    )
    thinky_cost_usd: float = Field(
        default=0.0,
        description="Sum of ``ActionResult.usage.total_cost_usd`` for every Thinky skill call on this turn.",
    )
    thinky_iterations: int = Field(
        default=0,
        description="Total executor iterations across every Thinky skill call on this turn.",
    )
    retrieval_counts: dict[str, int] = Field(
        description="Number of results from each source",
        examples=[{"fused": 10}],
    )
    source_count: int = Field(
        default=0, description="Number of tool results considered when answering"
    )
    tool_rounds: int = Field(default=0, description="ReAct tool-calling rounds executed")
    max_tool_rounds: int = Field(default=0, description="Tool-calling round budget")
    intent_type: str = Field(
        default="general",
        description="Derived intent type: domain_search | general | conversational",
    )
    intent_label: str = Field(
        default="General Query",
        description="Human-friendly intent label for dashboards",
    )
    grounding: str = Field(
        default="not_applicable",
        description="Grounding label: fully_grounded | partial | not_applicable",
    )
    grounding_score: float | None = Field(
        default=None,
        description="Numeric grounding score from 0.0 to 1.0 when available.",
    )
    model_id: str = Field(
        default="",
        description="LiteLLM model identifier used for the agent call",
    )
    model_display_name: str = Field(
        default="",
        description="Human-friendly model name for UI display",
    )
    confidence: str = Field(
        default="unavailable",
        description="LLM-judged confidence label.",
    )
    confidence_score: float | None = Field(
        default=None,
        description="Numeric confidence score from 0.0 to 1.0 when available.",
    )
    confidence_reason: str = Field(
        default="",
        description="Reasoning behind confidence label.",
    )
    cost_breakdown: list[dict[str, Any]] = Field(
        default_factory=list,
        description=(
            "Per-invocation cost line items captured during the request: "
            "{provider, model, node_name, cost_usd, origin, [tool_name], "
            "[operation]}. Mirrors the Phoenix span attribute "
            "execution.cost_breakdown."
        ),
    )


class ModelCostBreakdown(BaseModel):
    """Per-provider-model cost breakdown for budget status."""

    provider: str = Field(description="LLM provider (anthropic, vertex_ai, perplexity, etc.)")
    model: str = Field(description="Model identifier")
    cost_usd: float = Field(description="Total cost for this model in the queried month")
    input_tokens: int = Field(default=0, description="Total input tokens")
    output_tokens: int = Field(default=0, description="Total output tokens")
    invocation_count: int = Field(default=0, description="Number of invocations")


class BudgetStatusResponse(BaseModel):
    """Budget status for a user in a given month."""

    user_id: str
    role: str
    month: str = Field(description="Queried month (YYYY-MM)")
    spent_usd: float = Field(description="Total USD spent in the queried month")
    budget_usd: float | None = Field(description="Monthly budget limit. null = unlimited.")
    remaining_usd: float | None = Field(
        description="Budget minus spent. null = unlimited. Can be negative."
    )
    budget_utilization_pct: float | None = Field(
        description="Percentage of budget used. null = unlimited."
    )
    breakdown: list[ModelCostBreakdown] = Field(default_factory=list)


class QueryResponse(BaseModel):
    """Response model for retrieval queries."""

    answer: str = Field(description="Generated answer to the query")
    conversation_id: str = Field(
        description="Conversation ID for this session (use in subsequent requests for context)"
    )
    sources: list[SourceInfo] = Field(
        default_factory=list,
        description="Source chunks used to generate the answer",
    )
    metadata: QueryMetadata = Field(description="Execution metadata")
    errors: list[str] = Field(
        default_factory=list,
        description="Non-fatal errors encountered during processing",
    )


class HealthStatus(BaseModel):
    """Health check response model."""

    status: Literal["healthy", "degraded", "unhealthy"] = Field(description="Overall health status")
    agent: dict[str, Any] = Field(description="Agent component status")
    knowledge_base: dict[str, Any] = Field(description="Knowledge base connectivity status")
    postgres: dict[str, Any] = Field(
        default_factory=dict, description="PostgreSQL connectivity status"
    )
    llm: dict[str, Any] = Field(default_factory=dict, description="LLM connectivity status")
    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        description="Timestamp of health check",
    )


class ConfigResponse(BaseModel):
    """Configuration response model (non-sensitive only)."""

    generation_provider: str = Field(description="LLM provider name")
    generation_model: str = Field(description="LLM model name")
    fusion_strategy: str = Field(description="Result fusion strategy")
    fusion_top_k: int = Field(description="Number of results after fusion")
    enabled_domains: list[str] = Field(description="Enabled data source domains")


class ErrorResponse(BaseModel):
    """Standard error response model."""

    detail: str = Field(description="Human-readable error message")
    error_code: str = Field(description="Machine-readable error code")
    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(UTC),
        description="Timestamp of error",
    )


class DebugStep(BaseModel):
    """A single step in the debug trace."""

    step: int = Field(description="Step number in execution")
    timestamp: str = Field(description="ISO timestamp of step")
    type: Literal["task", "task_result"] = Field(description="Step type")
    node_name: str = Field(description="Name of the node")
    input: dict[str, Any] | None = Field(default=None, description="Node input (for task)")
    result: dict[str, Any] | None = Field(default=None, description="Node output (for task_result)")
    error: str | None = Field(default=None, description="Error if any")


class DebugResponse(BaseModel):
    """Debug trace response with full execution details."""

    conversation_id: str = Field(description="Conversation ID for this execution")
    query: str = Field(description="Original query")
    steps: list[DebugStep] = Field(description="Step-by-step execution trace")
    final_answer: str | None = Field(default=None, description="Final generated answer")
    total_steps: int = Field(description="Total number of steps")
    total_latency_ms: float = Field(description="Total execution time in milliseconds")
    errors: list[str] = Field(default_factory=list, description="Errors encountered")
