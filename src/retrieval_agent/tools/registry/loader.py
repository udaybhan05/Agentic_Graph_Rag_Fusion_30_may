"""Tool Loader - Loads and registers tools from configuration.

Reads tool configuration from settings.yaml and registers
only enabled tools with the registry. No default tools are registered.

All tools live under the unified `tools:` section in settings.yaml:
- tools.domains: KB domain tools (weaviate + neo4j per domain)
- tools.web_search: Tavily web search tools
- tools.utility: Self-contained utility tools
Only tools with enabled=true in config are registered.
"""

from collections.abc import Callable
from typing import TYPE_CHECKING

import structlog

from .models import ToolCategory, ToolMetadata
from .registry import ToolRegistry

if TYPE_CHECKING:
    from langchain_core.tools import BaseTool

type WebToolFactory = Callable[[str | None], "BaseTool | None"]

logger = structlog.get_logger()


def _get_max_result_chars(cfg: object) -> int:
    """Extract max_result_chars from a tool config object.

    Returns 0 (no limit) if the field is absent or not set.
    """
    return int(getattr(cfg, "max_result_chars", 0))


def _get_max_chars_per_chunk(cfg: object) -> int:
    """Extract max_chars_per_chunk from a tool config object.

    Returns 0 (no per-chunk limit) if the field is absent or not set.
    """
    return int(getattr(cfg, "max_chars_per_chunk", 0))


def _csv(values: list[str], limit: int = 8) -> str:
    """Render a bounded comma-separated preview for prompt-safe descriptions."""
    cleaned = [v.strip() for v in values if isinstance(v, str) and v.strip()]
    if not cleaned:
        return "none"
    truncated = cleaned[:limit]
    suffix = " ..." if len(cleaned) > limit else ""
    return ", ".join(truncated) + suffix


def _resolve_description(source_cfg: object, base_url: str, fallback: str) -> str:
    """Resolve dynamic description from template + live AKB metadata."""
    template = str(getattr(source_cfg, "description_template", "") or "").strip()
    static_desc = str(getattr(source_cfg, "description", "") or "").strip()
    if not template:
        return static_desc or fallback

    try:
        from ...core.instance_metadata import get_metadata_store

        store = get_metadata_store()
        if not store.is_initialized:
            return static_desc or fallback

        values = {
            "categories": _csv(store.get_categories(base_url)),
            "vector_categories": _csv(store.get_vector_categories(base_url)),
            "sql_categories": _csv(store.get_sql_categories(base_url)),
            "tables": _csv(store.get_sql_table_names(base_url)),
            "node_labels": _csv(store.get_graph_labels(base_url)),
            "rel_types": _csv(store.get_graph_rel_types(base_url)),
        }
        return template.format(**values)
    except Exception:
        logger.debug("tool_description_template_fallback", base_url=base_url[:60])
        return static_desc or fallback


def _resolve_prompt_description(
    source_cfg: object,
    *,
    base_url: str,
    fallback: str,
    frontend_description: str,
) -> str:
    """Resolve model-facing description.

    Priority:
    1. Explicit ``prompt_description`` from config
    2. Dynamic ``description_template`` resolution
    3. Frontend description
    """
    explicit = str(getattr(source_cfg, "prompt_description", "") or "").strip()
    if explicit:
        return explicit

    resolved = _resolve_description(source_cfg, base_url=base_url, fallback=fallback).strip()
    if resolved:
        return resolved
    return frontend_description


def load_tools(registry: ToolRegistry) -> None:
    """Load and register all enabled tools from configuration.

    Only tools with enabled=true in their config section are registered.
    No default tools are registered -- the registry starts empty.

    Args:
        registry: The ToolRegistry to populate
    """
    from ...core.config import get_settings

    settings = get_settings()

    # All tools live under settings.tools
    tools_config = getattr(settings, "tools", None)
    if tools_config is None:
        logger.info("no_tools_config")
        return

    _load_domain_tools(registry, tools_config)
    _load_web_search_tools(registry, tools_config)
    _load_utility_tools(registry, tools_config)
    _load_personal_rag_tools(registry, tools_config)

    logger.info(
        "tools_loaded",
        total_count=registry.count(),
        tool_ids=registry.list_ids(),
    )


def _load_domain_tools(registry: ToolRegistry, tools_config: object) -> None:
    """Load domain tools from tools.domains configuration.

    Each enabled domain becomes a tool that internally runs
    weaviate + neo4j in parallel against its KB instance.

    Args:
        registry: The ToolRegistry to populate
        tools_config: Tools configuration with domains dict
    """
    from ..definitions.graph import create_graph_search_tool
    from ..definitions.retrieval import (
        create_document_inventory_tool,
        create_domain_search_tool,
    )
    from ..definitions.sql import create_sql_retrieval_tool

    domains = getattr(tools_config, "domains", None)
    if not domains:
        logger.info("no_domains_configured")
        return

    for source_id, source_cfg in domains.items():
        if not getattr(source_cfg, "enabled", False):
            logger.debug("domain_tool_disabled", domain=source_id)
            continue

        base_url = getattr(source_cfg, "base_url", "")
        if not base_url:
            logger.warning("domain_tool_no_url", domain=source_id)
            continue

        frontend_description = str(getattr(source_cfg, "description", "") or "").strip() or (
            f"Search {source_id} knowledge base"
        )
        prompt_description = _resolve_prompt_description(
            source_cfg,
            base_url=base_url,
            fallback=f"Search {source_id} knowledge base",
            frontend_description=frontend_description,
        )
        display_name: str = getattr(source_cfg, "display_name", None) or source_id.title()
        icon = getattr(source_cfg, "icon", "")

        try:
            from ...core.instance_metadata import get_metadata_store

            categories = get_metadata_store().get_vector_categories(base_url)
        except Exception:
            categories = []
        category_hint = _csv(categories, limit=12) if categories else ""
        if category_hint and "Available categories:" not in prompt_description:
            prompt_description = (
                f"{prompt_description} Available categories: {category_hint}. "
                "Use the optional category argument to narrow scope when needed."
            )

        tool = create_domain_search_tool(
            domain_id=source_id,
            description=prompt_description,
            base_url=base_url,
            available_categories=categories,
        )

        usage_guidance_for_llm = getattr(source_cfg, "usage_guidance_for_llm", "")

        vector_tool_id = f"{source_id}_vector_search"
        registry.register(
            tool,
            ToolMetadata(
                id=vector_tool_id,
                display_name=display_name,
                category=ToolCategory.RETRIEVAL,
                description=frontend_description,
                long_description=getattr(source_cfg, "long_description", ""),
                prompt_description=prompt_description,
                icon=icon,
                usage_guidance_for_llm=usage_guidance_for_llm,
                max_result_chars=_get_max_result_chars(source_cfg),
                max_chars_per_chunk=_get_max_chars_per_chunk(source_cfg),
                fallback_tools=list(getattr(source_cfg, "fallback_tools", []) or []),
                domain=source_id,
            ),
        )
        logger.debug(
            "domain_tool_registered", domain=source_id, tool_id=vector_tool_id, base_url=base_url
        )

        capabilities = getattr(source_cfg, "capabilities", {})
        if isinstance(capabilities, dict):
            for capability_id, capability_cfg in capabilities.items():
                if not getattr(capability_cfg, "enabled", False):
                    continue

                capability_type = str(getattr(capability_cfg, "type", "")).strip().lower()
                tool_id = f"{source_id}_{capability_id}_search"
                fallback_desc = f"{display_name} {capability_id} capability"
                cap_description = _resolve_description(
                    source_cfg=capability_cfg,
                    base_url=base_url,
                    fallback=fallback_desc,
                )
                cap_prompt_description = _resolve_prompt_description(
                    capability_cfg,
                    base_url=base_url,
                    fallback=fallback_desc,
                    frontend_description=cap_description,
                )
                cap_usage = getattr(capability_cfg, "usage_guidance_for_llm", "")
                cap_icon = getattr(capability_cfg, "icon", "")

                if capability_type == "nl_to_sql":
                    strategy_name = str(
                        getattr(capability_cfg, "strategy_name", "")
                        or getattr(source_cfg, "strategy_name", "")
                        or "emagine_default"
                    )
                    knowledge_bases = getattr(capability_cfg, "knowledge_bases", None) or []
                    knowledge_base = str(knowledge_bases[0]) if knowledge_bases else "emagine_rates"
                    cap_tool = create_sql_retrieval_tool(
                        base_url=base_url,
                        knowledge_base=knowledge_base,
                        strategy_name=strategy_name,
                        description=cap_prompt_description,
                        tool_name=tool_id,
                    )
                elif capability_type == "nl_to_cypher":
                    cap_tool = create_graph_search_tool(
                        base_url=base_url,
                        description=cap_prompt_description,
                        tool_name=tool_id,
                        sufficiency_threshold=float(
                            getattr(capability_cfg, "sufficiency_threshold", 0.65)
                        ),
                        max_candidates=int(getattr(capability_cfg, "max_candidates", 2)),
                    )
                elif capability_type == "inventory":
                    # Deterministic document-inventory primitive for
                    # "latest / most recent X" questions about a
                    # document category. The tool validates ``category``
                    # against the cached AKB metadata at call time, so
                    # this branch does not depend on any compile-time
                    # category list.
                    cap_tool = create_document_inventory_tool(
                        domain_id=source_id,
                        description=cap_prompt_description,
                        base_url=base_url,
                        timeout_seconds=float(
                            getattr(capability_cfg, "timeout_seconds", 10.0)
                        ),
                        tool_name=tool_id,
                    )
                else:
                    logger.warning(
                        "domain_capability_type_unsupported",
                        domain=source_id,
                        capability=capability_id,
                        type=capability_type or "(empty)",
                    )
                    continue

                registry.register(
                    cap_tool,
                    ToolMetadata(
                        id=tool_id,
                        display_name=f"{display_name} {capability_id.title()} Search",
                        category=ToolCategory.RETRIEVAL,
                        description=cap_description,
                        prompt_description=cap_prompt_description,
                        icon=cap_icon,
                        usage_guidance_for_llm=cap_usage,
                        internal=True,
                        domain=source_id,
                        max_result_chars=_get_max_result_chars(capability_cfg),
                        max_chars_per_chunk=_get_max_chars_per_chunk(capability_cfg),
                        fallback_tools=list(getattr(capability_cfg, "fallback_tools", []) or []),
                    ),
                )
                logger.debug(
                    "domain_capability_tool_registered",
                    domain=source_id,
                    capability=capability_id,
                    tool_id=tool_id,
                    type=capability_type,
                )


def _extract_guidance_for_fe(cfg: object) -> dict[str, str]:
    """Extract structured FE guidance dict from a tool config.

    Accepts either a mapping-like object or a Pydantic model with
    ``usage_guidance_for_fe`` as a dict/namespace.
    """
    raw = getattr(cfg, "usage_guidance_for_fe", None)
    if raw is None:
        return {}
    if isinstance(raw, dict):
        return {k: str(v) for k, v in raw.items() if v}
    return {
        k: str(v)
        for k, v in (vars(raw) if hasattr(raw, "__dict__") else {}).items()
        if v and not k.startswith("_")
    }


def _build_web_tool_metadata(
    tool_id: str,
    cfg: object,
    default_display_name: str,
    default_description: str,
    default_icon: str,
) -> ToolMetadata:
    """Build a ``ToolMetadata`` for a web-search family tool, reading all
    fields (legacy + new) from the config object."""
    return ToolMetadata(
        id=tool_id,
        display_name=getattr(cfg, "display_name", default_display_name),
        category=ToolCategory.WEB_SEARCH,
        description=getattr(cfg, "description", default_description),
        long_description=getattr(cfg, "long_description", ""),
        prompt_description=getattr(cfg, "prompt_description", ""),
        icon=getattr(cfg, "icon", default_icon),
        requires_api_key=True,
        enabled_by_default=getattr(cfg, "enabled_by_default", False),
        usage_guidance_for_llm=getattr(cfg, "usage_guidance_for_llm", ""),
        usage_guidance_for_fe=_extract_guidance_for_fe(cfg),
        example_query=getattr(cfg, "example_query", ""),
        status=getattr(cfg, "status", "active"),
        max_result_chars=_get_max_result_chars(cfg),
        max_chars_per_chunk=_get_max_chars_per_chunk(cfg),
        fallback_tools=list(getattr(cfg, "fallback_tools", []) or []),
    )


def _load_single_web_tool(
    registry: ToolRegistry,
    web_search_config: object,
    config_key: str,
    factory: WebToolFactory,
    default_display_name: str,
    default_description: str,
    default_icon: str,
) -> None:
    """Load a single web search tool from its config section."""
    cfg = getattr(web_search_config, config_key, None)
    if not cfg or not getattr(cfg, "enabled", False):
        return

    api_key = getattr(cfg, "api_key", None)
    tool_instance = factory(api_key if api_key else None)
    metadata = _build_web_tool_metadata(
        config_key,
        cfg,
        default_display_name,
        default_description,
        default_icon,
    )
    if tool_instance:
        registry.register(tool_instance, metadata)
    else:
        registry.register_metadata_only(metadata)
    logger.debug("tool_registered", tool_id=config_key, has_api_key=tool_instance is not None)


def _load_web_search_tools(registry: ToolRegistry, tools_config: object) -> None:
    """Load web search tools (Tavily). Only registers enabled tools.

    Supports both the unified ``web_search`` tool (preferred) and legacy
    ``tavily_search`` / ``tavily_deep`` (backward compat).  If ``web_search``
    is enabled, the legacy tools are skipped.
    """
    from ..definitions.web_search import (
        create_perplexity_ask_tool,
        create_perplexity_reason_tool,
        create_perplexity_research_tool,
        create_perplexity_search_tool,
        create_tavily_crawl_tool,
        create_tavily_deep_tool,
        create_tavily_extract_tool,
        create_tavily_search_tool,
        create_web_map_tool,
        create_web_research_tool,
        create_web_search_tool,
    )

    web_search_config = getattr(tools_config, "web_search", None)
    if web_search_config is None:
        return

    # Perplexity Sonar tools
    _load_single_web_tool(
        registry,
        web_search_config,
        "perplexity_search",
        create_perplexity_search_tool,
        "Perplexity Search",
        "Fast web search with cited sources via Perplexity AI",
        "🔍",
    )
    _load_single_web_tool(
        registry,
        web_search_config,
        "perplexity_ask",
        create_perplexity_ask_tool,
        "Perplexity Ask",
        "Comprehensive Q&A with detailed, cited answers via Perplexity AI",
        "💬",
    )
    _load_single_web_tool(
        registry,
        web_search_config,
        "perplexity_research",
        create_perplexity_research_tool,
        "Perplexity Research",
        "Deep multi-source research producing comprehensive reports via Perplexity AI",
        "🔬",
    )
    _load_single_web_tool(
        registry,
        web_search_config,
        "perplexity_reason",
        create_perplexity_reason_tool,
        "Perplexity Reason",
        "Reasoning-enhanced search combining web evidence with logical analysis via Perplexity AI",
        "🧠",
    )

    # Unified web_search replaces tavily_search + tavily_deep
    ws_cfg = getattr(web_search_config, "web_search", None)
    if ws_cfg and getattr(ws_cfg, "enabled", False):
        _load_single_web_tool(
            registry,
            web_search_config,
            "web_search",
            create_web_search_tool,
            "Web Search",
            "Search the web for current information with adaptive depth",
            "🌐",
        )
    elif ws_cfg and not getattr(ws_cfg, "enabled", False):
        # web_search explicitly disabled — skip legacy fallback too
        logger.debug("web_search_disabled_skip_legacy")
    else:
        # Legacy mode — register separate tavily_search and tavily_deep
        _load_single_web_tool(
            registry,
            web_search_config,
            "tavily_search",
            create_tavily_search_tool,
            "Web Search",
            "Search the internet for current information",
            "🌐",
        )
        _load_single_web_tool(
            registry,
            web_search_config,
            "tavily_deep",
            create_tavily_deep_tool,
            "Deep Search",
            "Thorough web search with more results and full content",
            "📚",
        )

    _load_single_web_tool(
        registry,
        web_search_config,
        "tavily_extract",
        create_tavily_extract_tool,
        "URL Extract",
        "Extract content from specific URLs",
        "📄",
    )
    _load_single_web_tool(
        registry,
        web_search_config,
        "tavily_crawl",
        create_tavily_crawl_tool,
        "Web Crawl",
        "Crawl a website from a root URL to discover and extract content",
        "🕷️",
    )
    _load_single_web_tool(
        registry,
        web_search_config,
        "web_map",
        create_web_map_tool,
        "Web Map",
        "Map out a website's URL structure and available pages",
        "🗺️",
    )
    _load_single_web_tool(
        registry,
        web_search_config,
        "web_research",
        create_web_research_tool,
        "Web Research",
        "Autonomous deep web research producing comprehensive reports",
        "🔬",
    )


def _load_utility_tools(registry: ToolRegistry, tools_config: object) -> None:
    """Load utility tools. Only registers enabled tools."""
    from ..definitions.utility import (
        currency_converter_tool,
        data_chart_tool,
        get_current_datetime_tool,
        mermaid_chart_tool,
        request_clarification_tool,
        summarize_text_tool,
        think_tool,
    )

    utility_config = getattr(tools_config, "utility", None)
    if utility_config is None:
        return

    # Date/Time
    datetime_cfg = getattr(utility_config, "date_time", None)
    if datetime_cfg and getattr(datetime_cfg, "enabled", False):
        registry.register(
            get_current_datetime_tool,
            ToolMetadata(
                id="date_time",
                display_name=getattr(datetime_cfg, "display_name", "Date & Time"),
                category=ToolCategory.UTILITY,
                description=getattr(
                    datetime_cfg, "description", "Get current date, time, and timezone information"
                ),
                long_description=getattr(datetime_cfg, "long_description", ""),
                prompt_description=getattr(datetime_cfg, "prompt_description", ""),
                icon=getattr(datetime_cfg, "icon", "🕐"),
                usage_guidance_for_llm=getattr(datetime_cfg, "usage_guidance_for_llm", ""),
                max_result_chars=_get_max_result_chars(datetime_cfg),
                max_chars_per_chunk=_get_max_chars_per_chunk(datetime_cfg),
                fallback_tools=list(getattr(datetime_cfg, "fallback_tools", []) or []),
            ),
        )
        logger.debug("tool_registered", tool_id="date_time")

    # Summarize
    summarize_cfg = getattr(utility_config, "summarize", None)
    if summarize_cfg and getattr(summarize_cfg, "enabled", False):
        registry.register(
            summarize_text_tool,
            ToolMetadata(
                id="summarize",
                display_name=getattr(summarize_cfg, "display_name", "Summarize"),
                category=ToolCategory.UTILITY,
                description=getattr(
                    summarize_cfg, "description", "Create a concise summary of text content"
                ),
                long_description=getattr(summarize_cfg, "long_description", ""),
                prompt_description=getattr(summarize_cfg, "prompt_description", ""),
                icon=getattr(summarize_cfg, "icon", "📝"),
                usage_guidance_for_llm=getattr(summarize_cfg, "usage_guidance_for_llm", ""),
                max_result_chars=_get_max_result_chars(summarize_cfg),
                max_chars_per_chunk=_get_max_chars_per_chunk(summarize_cfg),
                fallback_tools=list(getattr(summarize_cfg, "fallback_tools", []) or []),
            ),
        )
        logger.debug("tool_registered", tool_id="summarize")

    # Currency Converter
    currency_cfg = getattr(utility_config, "currency_converter", None)
    if currency_cfg and getattr(currency_cfg, "enabled", False):
        registry.register(
            currency_converter_tool,
            ToolMetadata(
                id="currency_converter",
                display_name=getattr(currency_cfg, "display_name", "Currency Converter"),
                category=ToolCategory.UTILITY,
                description=getattr(
                    currency_cfg,
                    "description",
                    "Convert amounts between currencies",
                ),
                long_description=getattr(currency_cfg, "long_description", ""),
                prompt_description=getattr(currency_cfg, "prompt_description", ""),
                icon=getattr(currency_cfg, "icon", "💱"),
                usage_guidance_for_llm=getattr(currency_cfg, "usage_guidance_for_llm", ""),
                max_result_chars=_get_max_result_chars(currency_cfg),
                max_chars_per_chunk=_get_max_chars_per_chunk(currency_cfg),
                fallback_tools=list(getattr(currency_cfg, "fallback_tools", []) or []),
            ),
        )
        logger.debug("tool_registered", tool_id="currency_converter")

    # Mermaid Chart
    mermaid_cfg = getattr(utility_config, "mermaid_chart", None)
    if mermaid_cfg and getattr(mermaid_cfg, "enabled", False):
        registry.register(
            mermaid_chart_tool,
            ToolMetadata(
                id="mermaid_chart",
                display_name=getattr(mermaid_cfg, "display_name", "Mermaid Chart"),
                category=ToolCategory.UTILITY,
                description=getattr(
                    mermaid_cfg,
                    "description",
                    "Generate Mermaid diagrams from natural language descriptions",
                ),
                long_description=getattr(mermaid_cfg, "long_description", ""),
                prompt_description=getattr(mermaid_cfg, "prompt_description", ""),
                icon=getattr(mermaid_cfg, "icon", "📊"),
                usage_guidance_for_llm=getattr(mermaid_cfg, "usage_guidance_for_llm", ""),
                max_result_chars=_get_max_result_chars(mermaid_cfg),
                max_chars_per_chunk=_get_max_chars_per_chunk(mermaid_cfg),
                fallback_tools=list(getattr(mermaid_cfg, "fallback_tools", []) or []),
            ),
        )
        logger.debug("tool_registered", tool_id="mermaid_chart")

    # Data Chart
    data_chart_cfg = getattr(utility_config, "data_chart", None)
    if data_chart_cfg and getattr(data_chart_cfg, "enabled", False):
        registry.register(
            data_chart_tool,
            ToolMetadata(
                id="data_chart",
                display_name=getattr(data_chart_cfg, "display_name", "Data Chart"),
                category=ToolCategory.UTILITY,
                description=getattr(
                    data_chart_cfg,
                    "description",
                    "Generate structured data charts from natural language descriptions",
                ),
                long_description=getattr(data_chart_cfg, "long_description", ""),
                prompt_description=getattr(data_chart_cfg, "prompt_description", ""),
                icon=getattr(data_chart_cfg, "icon", "📈"),
                usage_guidance_for_llm=getattr(data_chart_cfg, "usage_guidance_for_llm", ""),
                max_result_chars=_get_max_result_chars(data_chart_cfg),
                max_chars_per_chunk=_get_max_chars_per_chunk(data_chart_cfg),
                fallback_tools=list(getattr(data_chart_cfg, "fallback_tools", []) or []),
            ),
        )
        logger.debug("tool_registered", tool_id="data_chart")

    # Analyze & Plan (structured reasoning tool — no I/O, always available when tools exist)
    # Named "analyze_and_plan" instead of "think" because Gemini models
    # skip tools named "think" but reliably call action-sounding names.
    analyze_cfg = getattr(utility_config, "analyze_and_plan", None)
    if analyze_cfg and getattr(analyze_cfg, "enabled", False):
        registry.register(
            think_tool,
            ToolMetadata(
                id="analyze_and_plan",
                display_name=getattr(analyze_cfg, "display_name", "Analyze & Plan"),
                category=ToolCategory.UTILITY,
                description=getattr(
                    analyze_cfg,
                    "description",
                    "Analyze tool results and plan next steps",
                ),
                long_description=getattr(analyze_cfg, "long_description", ""),
                prompt_description=getattr(analyze_cfg, "prompt_description", ""),
                icon=getattr(analyze_cfg, "icon", "🧠"),
                internal=True,
                usage_guidance_for_llm=getattr(analyze_cfg, "usage_guidance_for_llm", ""),
                max_result_chars=_get_max_result_chars(analyze_cfg),
                max_chars_per_chunk=_get_max_chars_per_chunk(analyze_cfg),
                fallback_tools=list(getattr(analyze_cfg, "fallback_tools", []) or []),
            ),
        )
        logger.debug("tool_registered", tool_id="analyze_and_plan")

    # Request Clarification (structured disambiguation — internal, always-on)
    clarify_cfg = getattr(utility_config, "request_clarification", None)
    if clarify_cfg and getattr(clarify_cfg, "enabled", False):
        registry.register(
            request_clarification_tool,
            ToolMetadata(
                id="request_clarification",
                display_name=getattr(clarify_cfg, "display_name", "Request clarification"),
                category=ToolCategory.UTILITY,
                description=getattr(
                    clarify_cfg,
                    "description",
                    "Ask the user a clarification question with pre-defined options",
                ),
                long_description=getattr(clarify_cfg, "long_description", ""),
                prompt_description=getattr(clarify_cfg, "prompt_description", ""),
                icon=getattr(clarify_cfg, "icon", "❓"),
                internal=True,
                domain="internal",
                enabled_by_default=True,
                usage_guidance_for_llm=getattr(clarify_cfg, "usage_guidance_for_llm", ""),
                status=getattr(clarify_cfg, "status", "active"),
                usage_guidance_for_fe=getattr(clarify_cfg, "usage_guidance_for_fe", {}),
                example_query=getattr(clarify_cfg, "example_query", ""),
                max_result_chars=_get_max_result_chars(clarify_cfg),
                max_chars_per_chunk=_get_max_chars_per_chunk(clarify_cfg),
                fallback_tools=list(getattr(clarify_cfg, "fallback_tools", []) or []),
            ),
        )
        logger.debug("tool_registered", tool_id="request_clarification")


def _load_personal_rag_tools(registry: ToolRegistry, tools_config: object) -> None:
    """Load personal RAG tool from tools.personal_rag configuration.

    Connects to the personal-mini-rag service for searching user-uploaded
    documents.  Requires ``enabled: true`` and a valid ``base_url``.

    Args:
        registry: The ToolRegistry to populate
        tools_config: Tools configuration with personal_rag section
    """
    from ..definitions.personal import create_personal_rag_search_tool

    personal_cfg = getattr(tools_config, "personal_rag", None)
    if personal_cfg is None:
        return

    if not getattr(personal_cfg, "enabled", False):
        logger.debug("personal_rag_disabled")
        return

    base_url = getattr(personal_cfg, "base_url", "")
    if not base_url:
        logger.warning("personal_rag_no_url")
        return

    tool = create_personal_rag_search_tool(
        base_url=base_url,
        default_strategy=getattr(personal_cfg, "default_search_strategy", "hybrid"),
        top_k=getattr(personal_cfg, "default_top_k", 20),
        alpha=getattr(personal_cfg, "default_alpha", 0.5),
    )

    description = getattr(
        personal_cfg,
        "description",
        "Chat with your uploaded personal documents using hybrid retrieval.",
    )
    prompt_description = getattr(personal_cfg, "prompt_description", "") or description
    display_name = getattr(personal_cfg, "display_name", "Personal Chat")
    icon = getattr(personal_cfg, "icon", "")

    usage_guidance_for_llm = getattr(
        personal_cfg,
        "usage_guidance_for_llm",
        "",
    )

    registry.register(
        tool,
        ToolMetadata(
            id="personal_rag",
            display_name=display_name,
            category=ToolCategory.PERSONAL,
            description=description,
            long_description=getattr(personal_cfg, "long_description", ""),
            prompt_description=prompt_description,
            icon=icon,
            usage_guidance_for_llm=usage_guidance_for_llm,
            max_result_chars=_get_max_result_chars(personal_cfg),
            max_chars_per_chunk=_get_max_chars_per_chunk(personal_cfg),
            fallback_tools=list(getattr(personal_cfg, "fallback_tools", []) or []),
        ),
    )
    logger.debug("tool_registered", tool_id="personal_rag", base_url=base_url)
