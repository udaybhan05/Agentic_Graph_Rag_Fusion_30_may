"""Health and configuration API endpoints.

Handles:
- /api/internal/health - Health check with optional LLM verification
- /api/internal/config - Current configuration (non-sensitive)
"""

import asyncio
import time
from datetime import UTC, datetime
from typing import Any

import structlog
from fastapi import APIRouter

from ... import __version__
from ...core.config import get_fusion_config, get_generation_config, get_health_check_config
from ...core.types import is_failure, is_success
from ..dependencies import (
    get_kb_client,
    get_kb_health_cache,
    get_llm_health_cache,
    set_kb_health_cache,
    set_llm_health_cache,
)
from ..models import ConfigResponse, HealthStatus

logger = structlog.get_logger()
LLM_HEALTH_PROBE_TIMEOUT_SECONDS = 20.0

router = APIRouter(prefix="/internal", tags=["health"])


@router.get(
    "/health",
    response_model=HealthStatus,
    summary="Health check",
    description="Check health of the retrieval agent and its dependencies.",
)
async def health(check_llm: bool = False) -> HealthStatus:
    """
    Check health of the retrieval agent, knowledge base, and optionally LLM.

    Args:
        check_llm: If True, includes LLM connectivity check (cached for 1 hour).
    """
    from ...core.config import get_enabled_domain_tools

    issues: list[str] = []

    # Check knowledge base -- only if at least one domain is enabled (cached)
    enabled_domains = get_enabled_domain_tools()
    if enabled_domains:
        current_time = time.time()
        cached_kb, kb_expires_at = get_kb_health_cache()

        if cached_kb and current_time < kb_expires_at:
            kb_status = {**cached_kb, "cached": True}
            if not kb_status.get("connected"):
                issues.append("knowledge_base")
        else:
            client = get_kb_client()
            kb_result = await client.health_check()

            if is_success(kb_result):
                kb_status = {
                    "connected": True,
                    "status": kb_result.value.get("status", "unknown"),
                    "details": kb_result.value,
                }
            elif is_failure(kb_result):
                kb_status = {
                    "connected": False,
                    "error": kb_result.error,
                }
                issues.append("knowledge_base")
            else:
                kb_status = {"connected": False, "error": "Unknown result"}
                issues.append("knowledge_base")

            cache_data = {k: v for k, v in kb_status.items() if k != "cached"}
            set_kb_health_cache(
                cache_data,
                current_time + get_health_check_config().kb_cache_ttl_seconds,
            )
    else:
        kb_status = {
            "skipped": True,
            "reason": "No domain tools enabled",
        }

    # Check LLM connectivity (optional, cached)
    llm_status: dict[str, Any] = {}
    if check_llm:
        current_time = time.time()
        cached_result, expires_at = get_llm_health_cache()

        if cached_result and current_time < expires_at:
            llm_status = cached_result.copy()
            llm_status["cached"] = True
            if not llm_status.get("connected"):
                issues.append("llm")
        else:
            gen_cfg = get_generation_config()
            model = gen_cfg.model

            try:
                import litellm

                litellm_module: Any = litellm

                completion_kwargs: dict[str, Any] = {}
                if model.startswith("vertex_ai/"):
                    # Keep health probe provider settings aligned with runtime LLM config.
                    project = gen_cfg.google.project
                    location = gen_cfg.google.location
                    if project:
                        completion_kwargs["vertex_project"] = project
                    if location:
                        completion_kwargs["vertex_location"] = location

                start = time.perf_counter()
                await asyncio.wait_for(
                    litellm_module.acompletion(
                        model=model,
                        messages=[{"role": "user", "content": "hi"}],
                        max_tokens=get_health_check_config().llm_test_max_tokens,
                        temperature=0,
                        **completion_kwargs,
                    ),
                    timeout=LLM_HEALTH_PROBE_TIMEOUT_SECONDS,
                )

                latency_ms = (time.perf_counter() - start) * 1000
                llm_status = {
                    "connected": True,
                    "model": model,
                    "latency_ms": round(latency_ms, 2),
                    "cached": False,
                }
            except Exception as e:
                llm_status = {
                    "connected": False,
                    "model": model,
                    "error": str(e)[:200],
                    "cached": False,
                }
                issues.append("llm")

            cache_data = {k: v for k, v in llm_status.items() if k != "cached"}
            set_llm_health_cache(
                cache_data,
                current_time + get_health_check_config().llm_cache_ttl_seconds,
            )
    else:
        llm_status = {"skipped": True, "hint": "Use ?check_llm=true to include LLM check"}

    # Check PostgreSQL (metadata pool)
    from ..metadata_pool import check_metadata_health, is_pool_available

    if is_pool_available():
        pg_status = await check_metadata_health()
        if not pg_status.get("connected"):
            issues.append("postgres")
    else:
        pg_status = {"skipped": True, "reason": "Pool not initialized (non-postgres backend)"}

    # Determine overall status
    if not issues:
        overall_status = "healthy"
    elif len(issues) == 1:
        overall_status = "degraded"
    else:
        overall_status = "unhealthy"

    return HealthStatus(
        status=overall_status,  # type: ignore[arg-type]
        agent={"status": "running", "version": __version__},
        knowledge_base=kb_status,
        postgres=pg_status,
        llm=llm_status,
        timestamp=datetime.now(UTC),
    )


@router.get(
    "/config",
    response_model=ConfigResponse,
    summary="Get current configuration",
    description="Get current non-sensitive configuration settings.",
)
async def config() -> ConfigResponse:
    """Get current configuration (non-sensitive values only)."""
    from ...core.config import get_enabled_domain_tools

    gen_cfg = get_generation_config()
    fusion_cfg = get_fusion_config()

    model = gen_cfg.model
    provider = model.split("/")[0] if "/" in model else "unknown"

    enabled_domains = list(get_enabled_domain_tools().keys())

    return ConfigResponse(
        generation_provider=provider,
        generation_model=model,
        fusion_strategy=fusion_cfg.strategy,
        fusion_top_k=fusion_cfg.top_k,
        enabled_domains=enabled_domains,
    )
