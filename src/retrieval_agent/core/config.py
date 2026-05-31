"""Configuration management using Pydantic Settings.

Config is loaded from multiple YAML files in the ``configs/`` directory
via ``YamlConfigSettingsSource``, then validated by Pydantic.

**Priority order (highest wins):**

1. Real environment variables (``__`` nested delimiter)
2. ``.env`` file (``dotenv``)
3. YAML files (sorted alphabetically, later files win on overlap)
4. Pydantic field defaults

This is enforced via ``settings_customise_sources`` — the Pydantic-native
mechanism for controlling config source priority.

File layout::

    configs/
      settings.yaml    -- core: knowledge_base, retrieval, fusion
      tools.yaml       -- tools: domains, web_search, utility
      generation.yaml  -- LLM: model, temperature, context limits
      infra.yaml       -- infra: checkpointer, observability, rate_limit, ...
"""

from functools import lru_cache
from pathlib import Path
from typing import Literal

import structlog
from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    YamlConfigSettingsSource,
)

logger = structlog.get_logger()

# Load .env into os.environ so third-party env vars (TAVILY_API_KEY,
# GOOGLE_CLOUD_PROJECT, etc.) are available to libraries that read
# them directly.  Docker Compose does this automatically.
load_dotenv()


class KnowledgeBaseConfig(BaseModel):
    """Knowledge base API configuration (connection defaults for all KBs)."""

    timeout_seconds: int = 30
    connect_timeout_seconds: float = 5.0  # TCP connection timeout (separate from request timeout)
    max_retries: int = 3
    # Tighter retry budget for upstream 5xx. AKB blips usually mean the
    # upstream is genuinely struggling; retrying 3× with exponential
    # backoff burns ~3.5 s per failed call and amplifies a 2 s blip into
    # a 30 s+ user-visible outage.  RequestError (TCP/network) retries
    # still use ``max_retries`` since those are typically transient.
    max_5xx_retries: int = 1
    proxy_secret: str = ""  # X-Proxy-Secret for thinky-proxy auth (empty = no auth)
    # Connection pool settings
    max_connections: int = 20
    max_keepalive_connections: int = 10
    keepalive_expiry: float = 30.0


class DataSourceConfig(BaseModel):
    """Configuration for a single knowledge base data source.

    Each data source becomes a domain tool that runs weaviate + neo4j
    in parallel against the KB instance at base_url.
    """

    model_config = ConfigDict(extra="allow")

    enabled: bool = True
    description: str = ""
    prompt_description: str = ""
    base_url: str = ""
    display_name: str = ""
    icon: str = ""
    system_prompt: str = ""
    usage_guidance_for_llm: str = ""
    max_result_chars: int = 0  # 0 = no limit (retrieval results should not be truncated)
    max_chars_per_chunk: int = 0  # 0 = no limit; caps each result/chunk individually
    fallback_tools: list[str] = Field(default_factory=list)
    capabilities: dict[str, "DomainCapabilityConfig"] = Field(default_factory=dict)
    # Optional internal capabilities (e.g. sql/graph) attached to this domain.
    # These are hidden from frontend tool lists and auto-injected when the
    # parent domain is enabled.


class DomainCapabilityConfig(BaseModel):
    """Configuration for a domain-scoped internal capability tool."""

    model_config = ConfigDict(extra="allow")

    enabled: bool = True
    type: str = ""  # e.g. "nl_to_sql" or "nl_to_cypher"
    description: str = ""
    prompt_description: str = ""
    description_template: str = ""
    usage_guidance_for_llm: str = ""
    knowledge_bases: list[str] = Field(default_factory=list)
    strategy_name: str = ""
    timeout_seconds: float = 30.0
    max_result_chars: int = 0
    max_chars_per_chunk: int = 0
    fallback_tools: list[str] = Field(default_factory=list)
    sufficiency_threshold: float = Field(default=0.65, ge=0.0, le=1.0)
    max_candidates: int = Field(default=2, ge=1, le=2)


class RetrievalConfig(BaseModel):
    """Retrieval defaults applied to all domain tools."""

    default_limit: int = 10
    default_alpha: float = 0.5


class FusionConfig(BaseModel):
    """Result fusion configuration."""

    strategy: Literal["rrf"] = "rrf"
    rrf_k: int = 60
    top_k: int = 10


class GoogleConfig(BaseModel):
    """Vertex AI settings."""

    project: str = ""
    location: str = "us-central1"


class JudgeConfig(BaseModel):
    """Parallel adaptive confidence/grounding judge configuration.

    The judge fires concurrently with ``finalize`` after the agent emits its
    final no-tool-call response. It uses LangChain's native
    ``with_structured_output`` for type-safe extraction of confidence,
    grounding, and reasoning into a Pydantic ``JudgeVerdict`` -- replacing
    the fragile ``<agent_metadata>`` regex tag that used to live in the main
    agent prompt.

    When ``enabled=False`` or the judge call times out / errors, finalize
    falls back to the deterministic ``_compute_confidence_fields`` heuristic
    so the request never fails on judge failure.

    Recommended: pick a model from a *different provider* than ``agent_model``
    so a single provider outage cannot kill scoring.
    """

    enabled: bool = True
    #: LiteLLM model identifier. Flash-class default trades a small amount
    #: of calibration precision for ~3-5× lower latency and far fewer
    #: ``judge_timeout`` events on heavy turns (10+ tool results). Pro-class
    #: models remain available by overriding ``GENERATION__JUDGE__MODEL``.
    model: str = "vertex_ai/gemini-2.5-flash"
    temperature: float = 0.0
    #: Hard timeout — finalize will not block longer than this awaiting the
    #: judge task. Falls back to deterministic computation on timeout.
    #: Flash-class models typically finish grounding verdicts in 2-4s even
    #: with 8 tool results at the full prompt budget; 15s default leaves
    #: headroom for slow cold-start paths. Ceiling of 30s matches the worst
    #: Pro-on-overflow latency we have observed in eval replays.
    timeout_ms: int = Field(default=15000, ge=200, le=30000)
    #: Per-tool-result content cap given to the judge. Larger means more
    #: accurate grounding judgment at the cost of input tokens.
    max_chars_per_tool_result: int = Field(default=4000, ge=200, le=20000)
    #: Cap on number of tool results sent to the judge. Beyond this the
    #: chronologically first N are kept (most relevant for follow-ups).
    max_tool_results: int = Field(default=8, ge=1, le=50)
    #: Hard prompt-size ceiling (in characters) for the judge user message.
    #: When ``_build_judge_prompt`` returns a longer string, the judge
    #: shrinks ``max_chars_per_tool_result`` iteratively (by halves) down to
    #: :attr:`overflow_min_chars_per_tool_result` until it fits. If the
    #: trimmed prompt is still over budget and ``fallback_model`` is set,
    #: the judge retries against the fallback model (which can accept the
    #: oversized prompt). Prevents the heavy-turn judge timeout that gave
    #: ``replay-01-news`` / ``replay-06-emp-names`` a bogus ``medium /
    #: partial`` verdict.
    max_prompt_chars: int = Field(default=60_000, ge=2_000, le=200_000)
    #: Lower bound on per-tool-result chars when shrinking to fit
    #: :attr:`max_prompt_chars`. Results that would fall below this cap
    #: don't shrink any further — we'd rather swap to the fallback model
    #: than emit a judge prompt where every tool result is a 200-char stub.
    overflow_min_chars_per_tool_result: int = Field(default=800, ge=100, le=10_000)
    #: Optional LiteLLM model used when the primary model's trimmed prompt
    #: is *still* over budget (e.g. Flash-class model with a 1M context).
    #: Empty string disables the fallback and forces the deterministic
    #: path on overflow — the pre-Tier-2 behaviour.
    fallback_model: str = ""
    #: When the agent resolved the turn in a single productive tool round
    #: AND the tool's own metadata already shows a strong signal (non-empty
    #: result set, relevance score above :attr:`simple_turn_relevance_floor`),
    #: route the judge call through :attr:`fallback_model` instead of
    #: :attr:`model`. The grounding decision on these turns is binary-ish
    #: (one source, one clear match), so a Flash-class model handles it as
    #: accurately as Pro at a fraction of the token spend. Requires
    #: :attr:`fallback_model` to be set; the flag is a no-op otherwise.
    #: Disable to force Pro on every substantive turn.
    downgrade_on_simple_turns: bool = True
    #: Minimum ``max_relevance_score`` required across the single tool
    #: call on a one-round turn for
    #: :attr:`downgrade_on_simple_turns` to activate. 0.6 is the empirical
    #: floor where simple count / lookup turns land. Below this we keep
    #: Pro since the result may still need real reasoning.
    simple_turn_relevance_floor: float = Field(default=0.6, ge=0.0, le=1.0)


class FollowupsConfig(BaseModel):
    """Parallel follow-up-suggestions generator configuration.

    Fires concurrently with :class:`JudgeConfig` from inside ``finalize``
    on substantive tool-using turns. A cheap LLM call reads the user's
    question, the final answer, and a capped tool trace, and returns
    2-3 short follow-up questions for the FE to render as clickable chips.

    Output lands on :class:`PublicState` as ``suggested_followups`` (a
    plain ``list[str]``) — the frontend reads it from the final
    ``STATE_SNAPSHOT`` event, not from a tool-call stream. This replaces
    the earlier ``suggest_followups`` tool-based approach, which was
    removed to avoid ToolMessage pollution of the finalize / judge /
    distillation paths and to eliminate the per-turn extra tool-call
    round-trip on the main agent model.

    Like the judge, the generator is skipped on conversational turns,
    clarification turns, zero-tool-round turns, empty answers, and
    turns with errors. On timeout / exception the state field is left
    empty and finalize continues normally.
    """

    enabled: bool = True
    #: LiteLLM model identifier. Flash/Haiku-class default — follow-up
    #: generation is a cheap summarisation task, not a reasoning one.
    model: str = "vertex_ai/gemini-2.5-flash"
    temperature: float = Field(default=0.4, ge=0.0, le=1.0)
    #: Hard timeout — finalize will not block longer than this awaiting
    #: the follow-ups task. Empty suggestions on timeout.
    timeout_ms: int = Field(default=6000, ge=200, le=30000)
    #: Per-tool-result content cap fed into the follow-ups prompt.
    max_chars_per_tool_result: int = Field(default=1500, ge=200, le=20000)
    #: Cap on number of tool results sent to the generator. Most-recent N.
    max_tool_results: int = Field(default=6, ge=1, le=50)
    #: Hard prompt-size ceiling for the follow-ups user message. On
    #: overflow we halve ``max_chars_per_tool_result`` until it fits or
    #: hits ``overflow_min_chars_per_tool_result``.
    max_prompt_chars: int = Field(default=20_000, ge=1_000, le=200_000)
    overflow_min_chars_per_tool_result: int = Field(default=400, ge=100, le=10_000)
    #: Optional cheaper/larger-context fallback model on prompt overflow.
    #: Empty string disables the fallback — on overflow we just emit
    #: empty suggestions.
    fallback_model: str = ""
    # Suggestion shape is a FIXED FE contract (2-3 items, <=200 chars each) —
    # enforced by the ``FollowupSuggestions`` Pydantic schema fed to
    # Instructor. Not surfaced as config because widening the bounds
    # here without editing the schema produces silent ValidationError +
    # empty suggestions. See docs/contracts/agent-ui-suggested-followups.md.


class GenerationConfig(BaseModel):
    """LLM config using LiteLLM.

    Model format:
    - vertex_ai/gemini-2.5-flash (Vertex AI - default)
    - gemini/gemini-2.5-flash (Gemini API)
    - gpt-4o (OpenAI)
    - claude-3-5-sonnet-20241022 (Anthropic)
    """

    model: str = "vertex_ai/gemini-2.5-flash"
    temperature: float = 0.7
    max_tokens: int = 16384  # Explicit to avoid low provider defaults
    # Reasoning effort for thinking-capable models (Gemini 2.5 Flash/Pro).
    # Values: "disable", "low", "medium", "high", or "" (provider default).
    reasoning_effort: str = ""
    # Per-task model overrides — each falls back to primary `model` when empty.
    # Three LLM entry points: ``gate`` (cheap structured intent classifier),
    # ``agent`` (reasoning + tool calls + final answer + self-review), and
    # ``direct_response`` (conversational path when the gate classifies the
    # turn as a greeting/ack). A separate parallel judge (see JudgeConfig)
    # runs adaptive confidence scoring concurrently with ``finalize``.
    gate_model: str = ""
    gate_reasoning_effort: str = ""
    agent_model: str = ""
    agent_reasoning_effort: str = ""
    direct_response_model: str = ""
    direct_response_reasoning_effort: str = ""
    # Per-turn override when a document attachment is present. Anthropic-on-
    # Vertex rejects ``application/pdf`` inside image_url blocks with a
    # media_type 400; LangChain's content-block normaliser rewrites the
    # OpenAI ``file`` block so LiteLLM's Anthropic handler KeyErrors on
    # ``c["file"]``. Gemini-on-Vertex accepts PDFs natively via image_url.
    # When non-empty, the agent/direct_response nodes swap in this model for
    # any turn carrying ``state.documents`` — regardless of the user-selected
    # agent model. Leave blank to preserve the primary model (attachments may
    # then fail on Anthropic routes).
    document_fallback_model: str = ""
    # Reasoning effort override that pairs with ``document_fallback_model``.
    # Applied only when the fallback model is active. Blank → inherit the
    # per-task reasoning effort that would otherwise be used (e.g.
    # ``agent_reasoning_effort``).
    document_fallback_reasoning_effort: str = ""
    prompt_caching_enabled: bool = False
    google: GoogleConfig = Field(default_factory=GoogleConfig)
    # Parallel adaptive judge — see JudgeConfig for full docs
    judge: JudgeConfig = Field(default_factory=JudgeConfig)
    # Parallel follow-up-suggestions generator — see FollowupsConfig for full docs
    followups: FollowupsConfig = Field(default_factory=FollowupsConfig)

    # ==========================================================================
    # Context Management (SoC: Separate limits for history vs results)
    # ==========================================================================
    # Tool HISTORY (cheap - just tool names, keep more turns)
    max_tool_history_turns: int = 10

    # Tool RESULTS (expensive - full content, keep fewer turns)
    max_tool_results_turns: int = 1  # Only current turn by default

    # Message history (Q+A pairs for prompts)
    orchestrator_max_turns: int = 10  # Max history turns for orchestrator
    generate_max_turns: int = 5  # Max history turns for answer generation

    # Content truncation limits
    max_chars_per_result: int = 1000  # Truncate individual results
    max_total_context: int = 15000  # Total context chars (~3750 tokens)


class CheckpointerConfig(BaseModel):
    """Conversation storage configuration."""

    backend: Literal["memory", "sqlite", "postgres"] = "memory"
    sqlite_path: str = "conversations.db"
    postgres_url: str = ""


class RoutingConfig(BaseModel):
    """Intent-based routing configuration."""

    enabled: bool = True
    confidence_threshold: float = 0.3
    max_sources: int = 3


class LoggingConfig(BaseModel):
    """Logging configuration."""

    level: str = "INFO"
    format: Literal["json", "console"] = "console"
    suppress_litellm_shutdown_noise: bool = True
    """When True, drop the cosmetic LiteLLM LoggingWorker shutdown ERROR line so
    real ERRORs stay greppable.

    As of the callback-disable fix the primary defence is zeroing LiteLLM's
    success/failure callback lists at init (see
    ``disable_litellm_telemetry_callbacks``) so the LoggingWorker never
    starts. This filter remains as belt-and-braces for paths we don't own —
    third-party plugins that re-register success hooks, future LiteLLM
    versions that instantiate the worker for internal reasons, etc. Set to
    False only when actively debugging LiteLLM's own logging behaviour."""


class AttachmentsConfig(BaseModel):
    """Per-MIME representation pipeline for multimodal user attachments.

    Default (False): PDFs are emitted as OpenAI-standard ``file`` content
    blocks; LiteLLM translates them to the Anthropic ``document`` block and
    the Gemini ``inline_data`` blob — preserving layout, tables, and images.
    Flipping to True routes PDFs through pypdf text extraction instead,
    useful as a fallback if a provider regresses on native PDFs or when a
    token-lean text-only representation is preferable.
    """

    pdf_text_extraction_enabled: bool = False
    """When True, PDFs become a text content block via pypdf. When False
    (default), PDFs emit as ``file`` blocks that LiteLLM translates to each
    provider's native PDF representation."""

    pdf_max_extracted_chars: int = 50_000
    """Upper bound on extracted text length. Truncation is signalled inline so
    the model knows the document was cut."""

    pdf_extraction_timeout_seconds: float = 8.0
    """Soft per-PDF extraction timeout. Exceeding produces a clear rejection
    instead of a stalled turn."""


class RateLimitConfig(BaseModel):
    """Rate limiting configuration.

    Backends:
    - "simple": In-memory, single-node only (no dependencies)
    - "slowapi": Redis-backed, distributed (requires slowapi package)

    For production with horizontal scaling, use "slowapi" with Redis.
    For infrastructure-level rate limiting, use API Gateway or nginx.
    """

    enabled: bool = False  # Disabled by default
    backend: Literal["simple", "slowapi"] = "simple"
    requests_per_minute: int = 60
    burst_size: int = 10  # Max concurrent requests allowed
    # SlowAPI settings (only used when backend="slowapi")
    storage_uri: str = "memory://"  # e.g., "redis://localhost:6379"


class ConfidenceConfig(BaseModel):
    """Configurable thresholds for confidence scoring heuristic.

    Used by the finalize node to classify answer confidence as
    high / medium / low / unknown based on observable signals.
    """

    high_min_sources: int = 3
    high_min_tool_rounds: int = 1
    medium_min_sources: int = 1


class ObservabilityConfig(BaseModel):
    """Phoenix observability configuration.

    Override via ``__``-delimited env vars::

        OBSERVABILITY__ENDPOINT=http://localhost:6006/v1/traces
        OBSERVABILITY__PROJECT_NAME=retrieval-agent
        OBSERVABILITY__TRACE_CONTENT=true
    """

    enabled: bool = True  # Enable by default when endpoint is set
    endpoint: str = "http://localhost:6006/v1/traces"
    project_name: str = "retrieval-agent"
    grpc_enabled: bool = False  # Use HTTP by default for simplicity
    batch: bool = True  # Batch spans for production
    trace_content: bool = True  # True=log everything (dev), False=metadata only (prod)
    confidence: ConfidenceConfig = Field(default_factory=ConfidenceConfig)

    def is_configured(self) -> bool:
        """Check if Phoenix is properly configured."""
        return self.enabled and bool(self.endpoint)


# =============================================================================
# Tool Registry Configuration
# =============================================================================


class ToolRegistryConfig(BaseModel):
    """Tool registry behavior settings."""

    strict_mode: bool = True  # Reject unknown tool IDs
    data_trust_hierarchy: str = ""  # Conflict-resolution guidance (SQL > Graph > Vector > Web)


class SingleToolConfig(BaseModel):
    """Configuration for a single non-domain tool."""

    model_config = ConfigDict(extra="allow")

    enabled: bool = True
    display_name: str = ""
    description: str = ""
    prompt_description: str = ""
    icon: str = ""
    api_key: str = ""  # For tools requiring API keys
    usage_guidance_for_llm: str = ""  # LLM-facing guidance for when/how to use
    internal: bool = False  # If True, hidden from frontend tool listings
    max_result_chars: int = 0  # 0 = no limit; overall safety cap on entire tool output
    max_chars_per_chunk: int = 0  # 0 = no limit; caps each result/chunk individually
    fallback_tools: list[str] = Field(default_factory=list)


class WebSearchToolsConfig(BaseModel):
    """Web search tools configuration.

    ``web_search`` is the unified replacement for the legacy ``tavily_search``
    and ``tavily_deep`` tools.  The legacy fields are kept for backward compat
    with existing YAML until migration is complete.
    """

    # Perplexity Sonar tools
    perplexity_search: SingleToolConfig = Field(default_factory=SingleToolConfig)
    perplexity_ask: SingleToolConfig = Field(default_factory=SingleToolConfig)
    perplexity_research: SingleToolConfig = Field(default_factory=SingleToolConfig)
    perplexity_reason: SingleToolConfig = Field(default_factory=SingleToolConfig)
    # Tavily tools
    web_search: SingleToolConfig = Field(default_factory=SingleToolConfig)
    tavily_search: SingleToolConfig = Field(default_factory=SingleToolConfig)
    tavily_deep: SingleToolConfig = Field(default_factory=SingleToolConfig)
    tavily_extract: SingleToolConfig = Field(default_factory=SingleToolConfig)
    tavily_crawl: SingleToolConfig = Field(default_factory=SingleToolConfig)
    web_map: SingleToolConfig = Field(default_factory=SingleToolConfig)
    web_research: SingleToolConfig = Field(default_factory=SingleToolConfig)


class UtilityToolsConfig(BaseModel):
    """Utility tools for RAG/Chat enhancement (no external dependencies).

    These tools are used ONLY when explicitly needed based on user intent.
    """

    date_time: SingleToolConfig = Field(default_factory=SingleToolConfig)
    summarize: SingleToolConfig = Field(default_factory=SingleToolConfig)
    currency_converter: SingleToolConfig = Field(default_factory=SingleToolConfig)
    mermaid_chart: SingleToolConfig = Field(default_factory=SingleToolConfig)
    data_chart: SingleToolConfig | None = None
    analyze_and_plan: SingleToolConfig = Field(default_factory=SingleToolConfig)
    request_clarification: SingleToolConfig = Field(default_factory=SingleToolConfig)


class InputValidationConfig(BaseModel):
    """Input validation limits for defense-in-depth protection.

    These limits prevent DoS attacks via unbounded arrays and oversized strings.
    For true authorization (e.g., department-based access), the auth layer
    (JWT claims, API Gateway) should validate against authenticated user.
    """

    # Array size limits
    max_tools_per_request: int = 50  # Max tools in a single request
    max_context_items: int = 100  # Max context items per request

    # String length limits
    max_thread_id_length: int = 256  # UUID is 36 chars; allow prefixes
    max_user_id_length: int = 128  # User identifier
    max_department_length: int = 64  # Department name
    max_role_length: int = 32  # Role name
    max_template_id_length: int = 128  # Prompt template UUID
    max_template_name_length: int = 200  # Persona display name
    max_template_prompt_length: int = 20_000  # Prompt template body (matches FE/BE limit)


class CopilotKitConfig(BaseModel):
    """CopilotKit/AG-UI Protocol integration configuration.

    When enabled, exposes an AG-UI compatible endpoint for integration
    with CopilotKit frontends via NestJS runtime.
    """

    enabled: bool = False  # Disabled by default
    endpoint_path: str = "/copilot"  # Mount path for AG-UI endpoint
    validation: InputValidationConfig = Field(default_factory=InputValidationConfig)


class PersonalRagConfig(BaseModel):
    """Personal RAG service configuration (personal-mini-rag).

    When enabled, provides a tool to search the user's uploaded
    personal documents via the personal-mini-rag service.
    """

    model_config = ConfigDict(extra="allow")

    enabled: bool = False
    display_name: str = "Personal Chat"
    description: str = "Chat with your uploaded personal documents using hybrid retrieval."
    prompt_description: str = ""
    icon: str = ""
    base_url: str = "http://localhost:8000"
    default_search_strategy: str = "hybrid"
    default_top_k: int = 20
    default_alpha: float = 0.5
    timeout_seconds: float = 30.0  # HTTP timeout for personal-mini-rag requests
    usage_guidance_for_llm: str = ""
    max_result_chars: int = 0  # 0 = no limit (personal retrieval should not be truncated)
    max_chars_per_chunk: int = 0  # 0 = no limit; caps each result/chunk individually
    fallback_tools: list[str] = Field(default_factory=list)


class SQLRetrievalConfig(BaseModel):
    """SQL retrieval configuration for structured data queries.

    When enabled, provides a tool that sends natural-language questions
    to AKB's SQL retrieval pipeline (template matching + builder + LLM
    generation) and returns structured results from PostgreSQL.
    """

    model_config = ConfigDict(extra="allow")

    enabled: bool = False
    display_name: str = "Rates Data"
    description: str = "Query structured rate data, country intelligence, talent pools."
    prompt_description: str = ""
    icon: str = ""
    base_url: str = "http://localhost:8000"
    knowledge_base: str = "emagine_rates"
    strategy_name: str = "emagine_default"
    timeout_seconds: float = 30.0
    usage_guidance_for_llm: str = ""
    max_result_chars: int = 0
    max_chars_per_chunk: int = 0
    fallback_tools: list[str] = Field(default_factory=list)


class ToolsConfig(BaseModel):
    """Unified tool configuration: domains, web search, utilities, personal RAG.

    All tool categories live here so settings.yaml has a single `tools:`
    section as the master switch for everything.
    """

    registry: ToolRegistryConfig = Field(default_factory=ToolRegistryConfig)
    domains: dict[str, DataSourceConfig] = Field(default_factory=dict)
    web_search: WebSearchToolsConfig = Field(default_factory=WebSearchToolsConfig)
    utility: UtilityToolsConfig = Field(default_factory=UtilityToolsConfig)
    personal_rag: PersonalRagConfig = Field(default_factory=PersonalRagConfig)
    sql_retrieval: SQLRetrievalConfig = Field(default_factory=SQLRetrievalConfig)


# =============================================================================
# Infrastructure Config Models (infra.yaml)
# =============================================================================


class StateDistillationConfig(BaseModel):
    """Context compression settings for LLM invocations.

    Controls the three-zone sliding compression that reduces token count
    sent to the LLM while the checkpointer retains the full history.
    """

    enabled: bool = True
    max_context_tokens: int = Field(
        default=50_000,
        ge=1_000,
        description="Approximate token budget for distilled message view.",
    )
    warm_turns: int = Field(
        default=2,
        ge=0,
        le=12,
        description="Recent turns kept with selective compression.",
    )
    warm_tool_result_chars: int = Field(
        default=500,
        ge=100,
        le=20_000,
        description="Max characters to keep per ToolMessage in warm zone.",
    )
    cold_summary_max_chars: int = Field(
        default=2000,
        ge=200,
        le=20_000,
        description="Max characters for deterministic cold-zone digest.",
    )
    include_distillation_notice: bool = True


class CrossSessionMemoryConfig(BaseModel):
    """Cross-session user memory settings.

    Controls LangGraph Store-backed preference/profile reads and writes.
    """

    enabled: bool = True
    store_backend: str = Field(
        default="",
        description=(
            "Store backend override (memory/postgres). Empty means follow checkpointer backend."
        ),
    )
    max_preferences_in_prompt: int = Field(
        default=10,
        ge=1,
        le=20,
        description="Maximum preference/profile lines injected into the system prompt.",
    )
    auto_extract_preferences: bool = True
    forget_hint_enabled: bool = True


class TurnIntentConfig(BaseModel):
    """Tool-lane selection and verification settings (spec 020).

    Four-state rollout flag gates the entire feature: the classifier
    extension to ``conversational_gate`` and the deterministic verifier
    at ``tool_node``. See ``specs/020-tool-lane-selection/``.
    """

    flag_state: Literal["disabled", "shadow", "guided", "enforced"] = Field(
        default="disabled",
        description=(
            "Rollout state. disabled=today's behaviour; shadow=classify and "
            "log only; guided=inject <turn_intent> block, verifier advisory; "
            "enforced=HYBRID short-circuit active."
        ),
    )
    vocabulary_token_cap: int = Field(
        default=80,
        ge=16,
        le=400,
        description=(
            "Cap on the AKB vocabulary section injected into the classifier "
            "prompt. Counted in tokens; selection policy: dedupe, rank by "
            "usage frequency, cluster near-duplicates, truncate."
        ),
    )
    short_circuit_confidence_floor: float = Field(
        default=0.7,
        ge=0.0,
        le=1.0,
        description=(
            "Minimum classifier lane_confidence required for HYBRID "
            "short-circuit. Below this threshold, mismatches are advisory."
        ),
    )


class StrictEnforcementConfig(BaseModel):
    """Server-side post-stream clamping for strict-output personas.

    Deterministic complement to the AI-595 prompt-engineering layer in
    ``graph/nodes/agent.py`` ``_build_user_persona_instruction``. When
    the user-authored persona text matches a canonical YES/NO restrictive
    pattern (``"ANSWER ONLY YES OR NO"``, ``"Y/N"``, etc.), the API
    surface clamps the visible final-answer text to one of: ``"YES"`` /
    ``"NO"`` / the documented escape sentence. See
    ``src/retrieval_agent/persona/strict_enforcement.py``.
    """

    enabled: bool = Field(
        default=True,
        description=(
            "Master switch. When false, clamping is a no-op pass-through "
            "regardless of persona text. Override via "
            "PERSONA__STRICT_ENFORCEMENT__ENABLED=false for fast rollback."
        ),
    )
    llm_classifier_fallback_enabled: bool = Field(
        default=True,
        description=(
            "When the deterministic regex classifier returns AMBIGUOUS "
            "(e.g. model answered a WH-question with a one-word location "
            "like 'Copenhagen.'), fall back to a single Haiku "
            "structured-output call. Disable to avoid the per-turn extra "
            "latency / cost (~200ms / ~$0.0001); ambiguous answers then "
            "default to the escape sentence with a generic reason."
        ),
    )


class PersonaConfig(BaseModel):
    """Persona-handling configuration namespace.

    Currently only hosts strict-enforcement. Future persona-related
    knobs (e.g. cross-thread persona memory, per-persona model override)
    would land here.
    """

    strict_enforcement: StrictEnforcementConfig = Field(
        default_factory=StrictEnforcementConfig,
    )


class GraphConfig(BaseModel):
    """LangGraph execution limits."""

    recursion_limit: int = 25  # Max graph steps before aborting
    max_tool_iterations: int = 3  # Max productive tool rounds per query
    max_parallel_tool_calls: int = 25  # Safety cap on fanout per agent turn
    agent_llm_timeout_seconds: float = 90.0  # Per-step LLM timeout (thinking + generation)
    zero_cost_tools: list[str] = Field(
        default=["analyze_and_plan"],
        description="Tools that don't count toward the iteration limit.",
    )
    non_retrieval_tools: list[str] = Field(
        default=["analyze_and_plan", "request_clarification"],
        description=(
            "Tools whose ToolMessage payload is internal reasoning or UI data, "
            "not external evidence. Filtered out of finalize.source_count, the "
            "judge's tool trace, and warm-zone distillation so they don't pose "
            "as retrieval sources."
        ),
    )
    cross_session_memory: CrossSessionMemoryConfig = Field(
        default_factory=CrossSessionMemoryConfig,
    )
    state_distillation: StateDistillationConfig = Field(
        default_factory=StateDistillationConfig,
    )
    turn_intent: TurnIntentConfig = Field(
        default_factory=TurnIntentConfig,
    )


class RetryPolicyConfig(BaseModel):
    """Single retry policy configuration."""

    max_attempts: int = 3
    initial_interval: float = 1.0  # seconds
    backoff_factor: float = 2.0
    max_interval: float = 30.0  # seconds


class RetryPoliciesConfig(BaseModel):
    """Retry policies for LLM and retrieval operations."""

    llm: RetryPolicyConfig = Field(default_factory=RetryPolicyConfig)
    retrieval: RetryPolicyConfig = Field(
        default_factory=lambda: RetryPolicyConfig(initial_interval=0.5, max_interval=10.0)
    )


class RoleBudgetConfig(BaseModel):
    """Budget limit for a single role."""

    monthly_limit_usd: float | None = None  # None = unlimited


class BudgetsConfig(BaseModel):
    """Per-user cost tracking and role-based budget configuration."""

    enabled: bool = True
    default_monthly_limit_usd: float = 25.00
    roles: dict[str, RoleBudgetConfig] = Field(default_factory=dict)


class MetadataPoolConfig(BaseModel):
    """PostgreSQL connection pool for conversation_metadata table."""

    min_size: int = 1
    max_size: int = 5
    max_concurrent: int = 10  # Semaphore limit for concurrent queries
    timeout_seconds: float = 10.0


class HealthCheckConfig(BaseModel):
    """Health endpoint configuration."""

    kb_cache_ttl_seconds: int = 60  # Cache KB health to avoid retry storms
    llm_cache_ttl_seconds: int = 3600  # Cache LLM health for 1 hour
    llm_test_max_tokens: int = 1  # Minimal tokens for health probe


class ThinkyActionsConfig(BaseModel):
    """Thinky Actions (content-generation skills service) integration settings.

    LRA binds every ``visibility: public`` skill from the Thinky Actions
    catalog as a native LangChain tool, so the agent can call skills like
    ``powerpoint-deck`` / ``html-presentation`` exactly like any AKB domain
    tool. Artifacts never flow through LRA — ``ActionResult`` carries
    metadata + a relative URL and GBBE proxies the bytes.

    Override via ``__``-delimited env vars::

        THINKY_ACTIONS_ENABLED=true
        THINKY_ACTIONS__BASE_URL=http://thinky-actions.internal:8001
        THINKY_ACTIONS__PROXY_SECRET=<from GSM deepbe-thinky-actions-secret>
        THINKY_ACTIONS__TIMEOUT_SECONDS=130
        THINKY_ACTIONS__CONNECT_TIMEOUT_SECONDS=5
        THINKY_ACTIONS__CATALOG_TTL_SECONDS=300
        THINKY_ACTIONS__ARTIFACT_URL_PREFIX=/api/thinky-artifacts

    Note:
        Unlike ``KnowledgeBaseConfig``, the master on/off switch lives at
        ``THINKY_ACTIONS_ENABLED`` (flat) so it matches the FE-side flag
        and can be flipped without touching nested config.
    """

    #: Base URL of the Thinky Actions service (typically cluster-internal).
    base_url: str = ""
    #: Shared service-to-service secret sent as ``X-Thinky-Secret``. Sourced
    #: from GSM ``deepbe-thinky-actions-secret``. Empty disables auth (local
    #: dev only).
    proxy_secret: str = ""
    #: Server cap (240 s, ``BUDGET_MS_MAX``) + 20 s network slack so we
    #: surface the upstream 504 rather than a local ReadTimeout. Must move
    #: in lockstep with ``_BUDGET_HARD_CAP_MS``.
    timeout_seconds: int = Field(default=260, ge=10, le=600)
    #: TCP connect timeout. Pre-flight ``ConnectError`` / ``ConnectTimeout``
    #: is the only retry case (see L11 in the scope doc).
    connect_timeout_seconds: float = Field(default=5.0, ge=0.1, le=30.0)
    #: Catalog refresh cadence. 5 min matches the ``instance_metadata``
    #: pattern and is plenty — skill additions are rare.
    catalog_ttl_seconds: int = Field(default=300, ge=30, le=3600)
    #: Prefix for rewritten artifact URLs. ``ActionResult.artifact.path``
    #: arrives as ``/artifacts/{cid}/{file}`` (Thinky-relative); the tool
    #: wrapper rewrites it to ``{prefix}/{cid}/{file}`` before emitting the
    #: ToolMessage, so the FE only ever sees a GBBE-relative URL.
    artifact_url_prefix: str = "/api/thinky-artifacts"
    #: Connection-pool limits (mirror ``KnowledgeBaseConfig``). HTTP/2 is
    #: enabled to multiplex the catalog poll + any in-flight execute call.
    max_connections: int = 20
    max_keepalive_connections: int = 10
    keepalive_expiry: float = 30.0
    #: When True, the agent only sees thinky-actions skill tools when
    #: either (a) the user typed an explicit slash command this turn
    #: (``slash_dispatch_node`` flips ``was_skill_dispatch=True``), OR
    #: (b) the user is iterating on a skill they previously dispatched
    #: in this thread (cross-session memory has a prior plan_id for
    #: that skill). Without this gate the LLM was semantically picking
    #: skills from free text — users got artifacts on requests they
    #: never explicitly invoked. Flip to False for fast rollback.
    skills_require_slash: bool = True


class InstanceMetadataConfig(BaseModel):
    """AKB instance metadata caching configuration.

    Controls how the agent fetches and caches metadata (categories, KG
    schemas, relational schemas) from AKB instances at startup and
    periodically refreshes the dynamic subset.

    Static data (categories, ontology configs, relational schemas) is
    fetched once at startup and never refreshed until restart.

    Dynamic data (live Neo4j KG metadata) is refreshed on a timer.
    """

    enabled: bool = True
    dynamic_refresh_interval_seconds: int = 900  # 15 minutes
    fetch_timeout_seconds: float = 15.0  # per-instance fetch timeout
    fail_on_init_error: bool = False  # True = fail startup if fetch fails


class CorsConfig(BaseModel):
    """CORS middleware configuration."""

    allow_origins: list[str] = ["*"]
    allow_credentials: bool = True
    allow_methods: list[str] = ["*"]
    allow_headers: list[str] = ["*"]


# =============================================================================
# Helpers
# =============================================================================


def _find_yaml_files() -> list[str]:
    """Discover YAML config files in the ``configs/`` directory.

    Searches relative to the source tree first, then ``cwd()/configs/``.
    Returns sorted paths so later files (e.g. ``tools.yaml``) overlay
    earlier ones (e.g. ``settings.yaml``) on key overlap.
    """
    candidates = [
        Path(__file__).parent.parent.parent.parent / "configs",
        Path.cwd() / "configs",
    ]
    for config_dir in candidates:
        if config_dir.is_dir() and any(config_dir.glob("*.yaml")):
            files = sorted(str(f) for f in config_dir.glob("*.yaml"))
            logger.debug("yaml_files_discovered", dir=str(config_dir), count=len(files))
            return files
    return []


# =============================================================================
# Settings
# =============================================================================


class Settings(BaseSettings):
    """Main settings class — single source of truth for all config.

    **Priority order (highest wins):**
    1. Environment variables (``__`` nested delimiter)
    2. ``.env`` file (via ``dotenv``)
    3. YAML files in ``configs/`` (sorted, later files overlay earlier)
    4. Pydantic field defaults

    Priority is enforced via ``settings_customise_sources`` — the
    Pydantic-native mechanism.  No manual env-scanning is needed.

    Use ``__``-delimited env vars (e.g. ``GENERATION__MODEL``) to override
    nested config values.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_nested_delimiter="__",
        extra="ignore",
    )

    knowledge_base: KnowledgeBaseConfig = Field(default_factory=KnowledgeBaseConfig)
    retrieval: RetrievalConfig = Field(default_factory=RetrievalConfig)
    fusion: FusionConfig = Field(default_factory=FusionConfig)
    generation: GenerationConfig = Field(default_factory=GenerationConfig)
    checkpointer: CheckpointerConfig = Field(default_factory=CheckpointerConfig)
    routing: RoutingConfig = Field(default_factory=RoutingConfig)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)
    observability: ObservabilityConfig = Field(default_factory=ObservabilityConfig)
    rate_limit: RateLimitConfig = Field(default_factory=RateLimitConfig)
    tools: ToolsConfig = Field(default_factory=ToolsConfig)
    copilotkit: CopilotKitConfig = Field(default_factory=CopilotKitConfig)
    graph: GraphConfig = Field(default_factory=GraphConfig)
    retry_policies: RetryPoliciesConfig = Field(default_factory=RetryPoliciesConfig)
    metadata_pool: MetadataPoolConfig = Field(default_factory=MetadataPoolConfig)
    health_check: HealthCheckConfig = Field(default_factory=HealthCheckConfig)
    cors: CorsConfig = Field(default_factory=CorsConfig)
    instance_metadata: InstanceMetadataConfig = Field(default_factory=InstanceMetadataConfig)
    attachments: AttachmentsConfig = Field(default_factory=AttachmentsConfig)
    thinky_actions: ThinkyActionsConfig = Field(default_factory=ThinkyActionsConfig)
    budgets: BudgetsConfig = Field(default_factory=BudgetsConfig)
    persona: PersonaConfig = Field(default_factory=PersonaConfig)

    # Flat master switch for the Thinky Actions integration. Matches the
    # FE-side env var ``THINKY_ACTIONS_ENABLED`` (pydantic-settings maps
    # the field's upper-cased name to the env var since it carries no
    # ``__`` delimiter). Defaults to False so the surface is opt-in per
    # environment; YAML cannot override it (top-level scalar, not under a
    # nested key the YAML source sets).
    thinky_actions_enabled: bool = False

    # ------------------------------------------------------------------
    # Config source wiring (Pydantic-native priority control)
    # ------------------------------------------------------------------

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Env vars > .env > YAML files > field defaults."""
        yaml_files = _find_yaml_files()
        sources: list[PydanticBaseSettingsSource] = [env_settings, dotenv_settings]
        if yaml_files:
            sources.append(
                YamlConfigSettingsSource(
                    settings_cls, yaml_file=yaml_files, yaml_file_encoding="utf-8"
                )
            )
        sources.append(init_settings)
        sources.append(file_secret_settings)
        return tuple(sources)


@lru_cache
def get_settings() -> Settings:
    """Return the cached, fully-resolved Settings singleton."""
    return Settings()


def clear_settings_cache() -> None:
    """Clear the settings cache. Useful for testing."""
    get_settings.cache_clear()


# Typed accessor functions to avoid Pylint false positives with Pydantic
def get_retrieval_config() -> RetrievalConfig:
    """Get retrieval configuration."""
    return get_settings().retrieval


def get_fusion_config() -> FusionConfig:
    """Get fusion configuration."""
    return get_settings().fusion


def get_generation_config() -> GenerationConfig:
    """Get generation configuration."""
    return get_settings().generation


def get_judge_config() -> JudgeConfig:
    """Get the parallel adaptive judge configuration."""
    return get_settings().generation.judge


def get_followups_config() -> FollowupsConfig:
    """Get the parallel follow-up-suggestions generator configuration."""
    return get_settings().generation.followups


def get_kb_config() -> KnowledgeBaseConfig:
    """Get knowledge base connection defaults."""
    return get_settings().knowledge_base


def get_domain_tools_config() -> dict[str, DataSourceConfig]:
    """Get all domain tool configurations."""
    return get_settings().tools.domains


def get_enabled_domain_tools() -> dict[str, DataSourceConfig]:
    """Get only enabled domain tool configurations."""
    return {k: v for k, v in get_settings().tools.domains.items() if v.enabled}


def get_routing_config() -> RoutingConfig:
    """Get routing configuration."""
    return get_settings().routing


def get_observability_config() -> ObservabilityConfig:
    """Get observability configuration."""
    return get_settings().observability


def get_confidence_config() -> ConfidenceConfig:
    """Get confidence scoring thresholds."""
    return get_settings().observability.confidence


def get_tools_config() -> ToolsConfig:
    """Get tools configuration."""
    return get_settings().tools


def get_copilotkit_config() -> CopilotKitConfig:
    """Get CopilotKit/AG-UI configuration."""
    return get_settings().copilotkit


def get_graph_config() -> GraphConfig:
    """Get graph execution configuration."""
    return get_settings().graph


def get_retry_policies_config() -> RetryPoliciesConfig:
    """Get retry policies configuration."""
    return get_settings().retry_policies


def get_metadata_pool_config() -> MetadataPoolConfig:
    """Get metadata pool configuration."""
    return get_settings().metadata_pool


def get_health_check_config() -> HealthCheckConfig:
    """Get health check configuration."""
    return get_settings().health_check


def get_cors_config() -> CorsConfig:
    """Get CORS configuration."""
    return get_settings().cors


def get_instance_metadata_config() -> InstanceMetadataConfig:
    """Get instance metadata caching configuration."""
    return get_settings().instance_metadata


def get_thinky_actions_config() -> ThinkyActionsConfig:
    """Get Thinky Actions integration configuration."""
    return get_settings().thinky_actions


def get_persona_config() -> PersonaConfig:
    """Get persona-handling configuration (incl. strict enforcement)."""
    return get_settings().persona


def get_budgets_config() -> BudgetsConfig:
    """Get budget / cost-tracking configuration."""
    return get_settings().budgets


def is_thinky_actions_enabled() -> bool:
    """Return True when the Thinky Actions surface is turned on AND wired.

    The master flag ``THINKY_ACTIONS_ENABLED`` is the user-facing kill
    switch. We additionally require a ``base_url`` so the flag cannot
    half-enable the surface on a misconfigured deployment (empty URL ⇒
    every httpx request raises, which would break the graph and leak
    noisy 5xx retries). Callers should gate all bootstrap/tool-binding
    on this helper rather than reading the raw flag.
    """
    settings = get_settings()
    if not settings.thinky_actions_enabled:
        return False
    return bool(settings.thinky_actions.base_url)
