"""Main API router combining all route modules.

Structure:

Internal (admin/debug) - /openapi.internal.json:
    /api/internal/query                 - Query endpoint
    /api/internal/query/debug           - Debug query with trace
    /api/internal/health                - Health check
    /api/internal/config                - Non-sensitive configuration
    /api/internal/conversations         - Conversation history management

Glass Box (frontend-facing) - /openapi.glass-box.json:
    /api/glass-box/tools                - Available tools list
    /api/glass-box/threads/{id}/state   - Thread state (LangGraph Platform format)

Copilot (AG-UI Protocol) - /openapi.copilot.json:
    /copilot                            - AG-UI streaming endpoint
    /copilot/tools                      - Tool definitions
    /copilot/health                     - Health check
    /copilot/info                       - Agent discovery
"""

from fastapi import APIRouter

from .routes import (
    analytics_router,
    budget_router,
    conversations_router,
    export_router,
    feedback_router,
    health_router,
    query_router,
    threads_router,
    tools_router,
)

# Main router with /api prefix (sub-routers add /internal or /glass-box)
router = APIRouter(prefix="/api")

# Include sub-routers
router.include_router(query_router)
router.include_router(health_router)
router.include_router(analytics_router)
router.include_router(export_router)
router.include_router(conversations_router)
router.include_router(threads_router)
router.include_router(tools_router)
router.include_router(feedback_router)
router.include_router(budget_router)
