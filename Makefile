# ============================================================================
# Makefile for LangGraph Retrieval Agent
# ============================================================================
# A Graph-Enhanced Modular RAG system using LangGraph, Weaviate, and Neo4j
#
# Two ways to run:
#   🐳 Docker (Containerized) - Production-like, isolated, recommended
#   💻 Native (Direct)        - Faster iteration, runs on your machine
#
# Quick Start:
#   make docker-dev     # Containerized: Agent + PostgreSQL
#   make install agent  # Native: Run directly on your machine
# ============================================================================

.PHONY: help menu install agent-pg agent-real agent-prod test test-int test-all query stream health health-full benchmark golden-suite acceptance clean clean-deep lint \
        chat check-llm \
        docker-build docker-dev docker-dev-obs docker-prod docker-down docker-logs docker-ps docker-shell docker-pg \
        docker-clean docker-restart status stop stop-agent preflight \
        phoenix-up phoenix-down phoenix-logs phoenix-status frontend frontend-nextjs frontend-nextjs-install

# Configuration
KB_PORT ?= 8000
AGENT_PORT ?= 8005
DOCKER_AGENT_PORT ?= 8005
LRA_RESOLVE_CMD ?= uv run python scripts/resolve_lra_base_url.py

# Colors for terminal output - Enterprise muted palette
# Using 256-color codes for more professional, muted tones
SLATE := \033[38;5;103m
TEAL := \033[38;5;73m
SAGE := \033[38;5;108m
AMBER := \033[38;5;179m
CORAL := \033[38;5;174m
GRAY := \033[38;5;245m
WHITE := \033[38;5;255m
DIM := \033[2m
BOLD := \033[1m
NC := \033[0m

# Semantic aliases
PRIMARY := $(SLATE)
SUCCESS := $(SAGE)
WARNING := $(AMBER)
ERROR := $(CORAL)
INFO := $(TEAL)
MUTED := $(GRAY)

# Legacy aliases for compatibility
BLUE := $(SLATE)
GREEN := $(SAGE)
YELLOW := $(AMBER)
RED := $(CORAL)
CYAN := $(TEAL)

# ============================================================================
# Helper Functions
# ============================================================================

# Check if a port is in use and return the process info
define check_port
	@if lsof -i :$(1) -sTCP:LISTEN >/dev/null 2>&1; then \
		echo "$(RED)⚠️  Port $(1) is already in use:$(NC)"; \
		lsof -i :$(1) -sTCP:LISTEN | head -2; \
		echo ""; \
		echo "$(YELLOW)Options:$(NC)"; \
		echo "  1. Run '$(CYAN)make stop$(NC)' to stop all native servers"; \
		echo "  2. Run '$(CYAN)make stop-agent$(NC)' to stop the service"; \
		echo "  3. Run '$(CYAN)kill -9 <PID>$(NC)' to force kill the process"; \
		echo ""; \
		exit 1; \
	fi
endef

# Kill process on a specific port
define kill_port
	@if lsof -i :$(1) -sTCP:LISTEN >/dev/null 2>&1; then \
		echo "$(YELLOW)Stopping process on port $(1)...$(NC)"; \
		lsof -ti :$(1) -sTCP:LISTEN | xargs kill -9 2>/dev/null || true; \
		sleep 1; \
		echo "$(GREEN)✅ Port $(1) is now free$(NC)"; \
	fi
endef

# Check if Docker daemon is running
define check_docker
	@if ! docker info >/dev/null 2>&1; then \
		echo ""; \
		echo "  $(ERROR)✗$(NC) Docker daemon not running"; \
		echo ""; \
		echo "  $(MUTED)Start Docker first:$(NC)"; \
		echo "    $(WHITE)open -a Docker$(NC)      $(DIM)macOS$(NC)"; \
		echo "    $(WHITE)systemctl start docker$(NC) $(DIM)Linux$(NC)"; \
		echo ""; \
		exit 1; \
	fi
endef

# Clean Python cache files (silent, fast)
define clean_pycache
	@find . -type d -name "__pycache__" -not -path "./.venv/*" -exec rm -rf {} + 2>/dev/null || true
	@find . -type f -name "*.pyc" -not -path "./.venv/*" -delete 2>/dev/null || true
endef

# ============================================================================
# Help
# ============================================================================

help:
	@echo ""
	@echo "$(BOLD)$(PRIMARY)┌─────────────────────────────────────────────────────────────────────┐$(NC)"
	@echo "$(BOLD)$(PRIMARY)│$(NC)  $(BOLD)$(WHITE)LangGraph Retrieval Agent$(NC)                                         $(BOLD)$(PRIMARY)│$(NC)"
	@echo "$(BOLD)$(PRIMARY)│$(NC)  $(MUTED)Graph-Enhanced RAG with LangGraph, Weaviate & Neo4j$(NC)               $(BOLD)$(PRIMARY)│$(NC)"
	@echo "$(BOLD)$(PRIMARY)└─────────────────────────────────────────────────────────────────────┘$(NC)"
	@echo ""
	@echo "  $(BOLD)$(INFO)◆ DOCKER$(NC) $(MUTED)─ Containerized, production-like$(NC)"
	@echo "    $(WHITE)docker-dev$(NC)       $(MUTED)Start Agent + PostgreSQL$(NC)"
	@echo "    $(WHITE)docker-dev-obs$(NC)   $(MUTED)Same + Phoenix observability$(NC)"
	@echo "    $(WHITE)docker-prod$(NC)      $(MUTED)Start with real Knowledge Base$(NC)"
	@echo "    $(WHITE)docker-down$(NC)      $(MUTED)Stop all Docker services$(NC)"
	@echo "    $(WHITE)docker-logs$(NC)      $(MUTED)Tail logs from all services$(NC)"
	@echo "    $(WHITE)docker-ps$(NC)        $(MUTED)Show running containers$(NC)"
	@echo "    $(WHITE)docker-clean$(NC)     $(MUTED)Stop and remove volumes$(NC)"
	@echo ""
	@echo "  $(BOLD)$(INFO)◆ NATIVE$(NC) $(MUTED)─ Direct execution, faster iteration$(NC)"
	@echo "    $(WHITE)install$(NC)          $(MUTED)Install dependencies with UV$(NC)"
	@echo "    $(WHITE)agent-real$(NC)       $(MUTED)Start agent with AKB (:$(AGENT_PORT))$(NC)"
	@echo "    $(WHITE)agent-pg$(NC)         $(MUTED)Start agent with AKB + PostgreSQL$(NC)"
	@echo "    $(WHITE)agent-real$(NC)       $(MUTED)Start agent with real KB$(NC)"
	@echo "    $(WHITE)agent-prod$(NC)       $(MUTED)Production mode (gunicorn)$(NC)"
	@echo ""
	@echo "  $(BOLD)$(INFO)◆ TEST$(NC) $(MUTED)─ Validation & debugging$(NC)"
	@echo "    $(WHITE)chat$(NC)             $(MUTED)Interactive CLI chat$(NC)"
	@echo "    $(WHITE)frontend$(NC)         $(MUTED)Web UI for testing (:3000)$(NC)"
	@echo "    $(WHITE)query$(NC)            $(MUTED)Send test query$(NC)"
	@echo "    $(WHITE)stream$(NC)           $(MUTED)Test SSE streaming$(NC)"
	@echo "    $(WHITE)health$(NC)           $(MUTED)Quick health check$(NC)"
	@echo "    $(WHITE)health-full$(NC)      $(MUTED)Full check (KB + LLM)$(NC)"
	@echo "    $(WHITE)check-llm$(NC)        $(MUTED)Validate LLM connectivity$(NC)"
	@echo "    $(WHITE)golden-suite$(NC)     $(MUTED)Run 5 SQL + 5 graph + 5 LRA suite$(NC)"
	@echo "    $(WHITE)test$(NC)             $(MUTED)Run unit tests$(NC)"
	@echo ""
	@echo "  $(BOLD)$(INFO)◆ OBSERVE$(NC) $(MUTED)─ Tracing & debugging$(NC)"
	@echo "    $(WHITE)phoenix-up$(NC)       $(MUTED)Start Phoenix (self-hosted)$(NC)"
	@echo "    $(WHITE)phoenix-down$(NC)     $(MUTED)Stop Phoenix$(NC)"
	@echo "    $(WHITE)phoenix-status$(NC)   $(MUTED)Check Phoenix health$(NC)"
	@echo "    $(DIM)Debug: POST /api/internal/query/debug$(NC)"
	@echo ""
	@echo "  $(BOLD)$(INFO)◆ UTILS$(NC) $(MUTED)─ Management$(NC)"
	@echo "    $(WHITE)status$(NC)           $(MUTED)Show all service status$(NC)"
	@echo "    $(WHITE)stop$(NC)             $(MUTED)Stop all native servers$(NC)"
	@echo "    $(WHITE)clean$(NC)            $(MUTED)Clear __pycache__ (auto-runs)$(NC)"
	@echo "    $(WHITE)clean-deep$(NC)       $(MUTED)Full clean: caches, build, logs$(NC)"
	@echo "    $(WHITE)lint$(NC)             $(MUTED)Run linting (ruff + mypy)$(NC)"
	@echo ""
	@echo "  $(MUTED)────────────────────────────────────────────────────────────────$(NC)"
	@echo "  $(BOLD)Quick Start$(NC)"
	@echo "    $(SUCCESS)▸$(NC) Docker:  $(WHITE)make docker-dev$(NC) $(MUTED)&&$(NC) $(WHITE)make query$(NC)"
	@echo "    $(SUCCESS)▸$(NC) Native:  $(WHITE)make agent-real$(NC)"
	@echo ""
	@echo "  $(MUTED)Tip:$(NC) $(WHITE)make menu$(NC) $(MUTED)for interactive command picker$(NC)"
	@echo ""

# Interactive menu using fzf (fuzzy finder)
# Requires: brew install fzf (or apt install fzf)
MENU_ITEMS := \
	"docker-dev       │ Start Agent + PostgreSQL" \
	"docker-dev-obs   │ Same + Phoenix observability" \
	"docker-prod      │ Start with real Knowledge Base" \
	"docker-down      │ Stop all Docker services" \
	"docker-logs      │ Tail logs from all services" \
	"docker-ps        │ Show running containers" \
	"docker-clean     │ Stop and remove volumes" \
	"──────────────── │ ────────────────────────────────" \
	"install          │ Install dependencies with UV" \
	"agent-real       │ Start agent with AKB" \
	"agent-pg         │ Start agent with AKB + PostgreSQL" \
	"agent-real       │ Start agent with real KB" \
	"──────────────── │ ────────────────────────────────" \
	"chat             │ Interactive CLI chat" \
	"query            │ Send test query" \
	"stream           │ Test SSE streaming" \
	"health           │ Quick health check" \
	"health-full      │ Full check (KB + LLM)" \
	"check-llm        │ Validate LLM connectivity" \
	"golden-suite     │ Run 5 SQL + 5 graph + 5 LRA suite" \
	"test             │ Run unit tests" \
	"──────────────── │ ────────────────────────────────" \
	"phoenix-up       │ Start Phoenix tracing" \
	"phoenix-down     │ Stop Phoenix" \
	"phoenix-status   │ Check Phoenix health" \
	"──────────────── │ ────────────────────────────────" \
	"status           │ Show all service status" \
	"stop             │ Stop all native servers" \
	"clean            │ Clear __pycache__" \
	"clean-deep       │ Full clean: caches, build, logs" \
	"lint             │ Run linting (ruff + mypy)"

menu:
	@if command -v fzf >/dev/null 2>&1; then \
		SELECTED=$$(printf '%s\n' $(MENU_ITEMS) | fzf \
			--height=50% \
			--layout=reverse \
			--border=rounded \
			--prompt="make " \
			--header="Select a command (↑↓ navigate, type to filter, Enter to run)" \
			--header-first \
			--ansi \
			--color="bg+:#3c3836,bg:#1d2021,spinner:#fb4934,hl:#83a598,fg:#ebdbb2,header:#8ec07c,info:#fabd2f,pointer:#fb4934,marker:#fb4934,fg+:#ebdbb2,prompt:#fabd2f,hl+:#83a598,border:#504945" \
		) && \
		CMD=$$(echo "$$SELECTED" | cut -d'│' -f1 | tr -d ' ') && \
		if [ -n "$$CMD" ] && [ "$$CMD" != "────────────────" ]; then \
			echo ""; \
			echo "  $(INFO)▸$(NC) Running: $(WHITE)make $$CMD$(NC)"; \
			echo ""; \
			$(MAKE) $$CMD; \
		fi; \
	else \
		echo ""; \
		echo "  $(WARNING)⚠$(NC)  $(BOLD)fzf not installed$(NC) $(MUTED)- using simple menu$(NC)"; \
		echo ""; \
		echo "  $(MUTED)For better experience, install fzf:$(NC)"; \
		echo "    $(WHITE)brew install fzf$(NC)"; \
		echo ""; \
		echo "  $(BOLD)$(PRIMARY)Available Commands:$(NC)"; \
		echo ""; \
		echo "  $(INFO)Docker$(NC)"; \
		echo "    1) docker-dev       2) docker-dev-obs   3) docker-prod"; \
		echo "    4) docker-down      5) docker-logs      6) docker-ps"; \
		echo ""; \
		echo "  $(INFO)Native$(NC)"; \
		echo "    7) install          8) agent-real       9) agent-pg"; \
		echo ""; \
		echo "  $(INFO)Test$(NC)"; \
		echo "   10) chat            11) query           12) stream"; \
		echo "   13) health          14) check-llm       15) test"; \
		echo ""; \
		echo "  $(INFO)Observe$(NC)"; \
		echo "   16) phoenix-up      17) phoenix-down    18) phoenix-status"; \
		echo ""; \
		echo "  $(INFO)Utils$(NC)"; \
		echo "   19) status          20) stop            21) clean"; \
		echo ""; \
		printf "  $(WHITE)Enter number (or q to quit):$(NC) "; \
		read choice; \
		case $$choice in \
			1) $(MAKE) docker-dev ;; \
			2) $(MAKE) docker-dev-obs ;; \
			3) $(MAKE) docker-prod ;; \
			4) $(MAKE) docker-down ;; \
			5) $(MAKE) docker-logs ;; \
			6) $(MAKE) docker-ps ;; \
			7) $(MAKE) install ;; \
			8) $(MAKE) agent-real ;; \
			9) $(MAKE) agent-pg ;; \
			10) $(MAKE) chat ;; \
			11) $(MAKE) query ;; \
			12) $(MAKE) stream ;; \
			13) $(MAKE) health ;; \
			14) $(MAKE) check-llm ;; \
			15) $(MAKE) test ;; \
			16) $(MAKE) phoenix-up ;; \
			17) $(MAKE) phoenix-down ;; \
			18) $(MAKE) phoenix-status ;; \
			19) $(MAKE) status ;; \
			20) $(MAKE) stop ;; \
			21) $(MAKE) clean ;; \
			q|Q) echo "  $(MUTED)Cancelled$(NC)" ;; \
			*) echo "  $(ERROR)Invalid choice$(NC)" ;; \
		esac; \
	fi

# ============================================================================
# Native Development (runs directly on your machine, no containers)
# ============================================================================

install:
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ Installing Dependencies$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	@uv sync --all-extras
	@echo ""
	@echo "  $(SUCCESS)✓$(NC) Installation complete"
	@echo ""
	@echo "  $(MUTED)Next:$(NC)"
	@echo "    $(WHITE)make agent-real$(NC) $(MUTED)Start with AKB$(NC)"
	@echo "    $(WHITE)make query$(NC)      $(MUTED)Test it$(NC)"
	@echo ""

POSTGRES_LOCAL_URL ?= postgresql://retrieval:retrieval@localhost:5436/conversations

agent-pg:
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ Retrieval Agent$(NC) $(MUTED)AKB + PostgreSQL$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	$(call check_port,$(AGENT_PORT))
	@# Ensure PostgreSQL container is running
	@if ! docker ps --format '{{.Names}}' 2>/dev/null | grep -q retrieval-postgres; then \
		echo "  $(INFO)▸$(NC) Starting PostgreSQL container..."; \
		docker compose up -d postgres 2>/dev/null || docker-compose up -d postgres 2>/dev/null; \
		echo "  $(INFO)▸$(NC) Waiting for PostgreSQL to be healthy..."; \
		for i in 1 2 3 4 5 6 7 8 9 10; do \
			if docker exec retrieval-postgres pg_isready -U retrieval -d conversations >/dev/null 2>&1; then break; fi; \
			sleep 1; \
		done; \
	fi
	@if ! docker exec retrieval-postgres pg_isready -U retrieval -d conversations >/dev/null 2>&1; then \
		echo "  $(ERROR)✗$(NC) PostgreSQL not ready — check docker"; \
		exit 1; \
	fi
	@# Check if AKB is running
	@if ! curl -sf http://localhost:$(KB_PORT)/health >/dev/null 2>&1; then \
		echo "  $(WARNING)!$(NC) AKB not detected on :$(KB_PORT)"; \
		echo "    $(MUTED)Start AKB first or override$(NC) $(WHITE)KB_PORT$(NC)"; \
		echo ""; \
	fi
	@echo "    $(MUTED)Agent$(NC)    $(WHITE):$(AGENT_PORT)$(NC)"
	@echo "    $(MUTED)KB$(NC)       $(WHITE)http://localhost:$(KB_PORT)$(NC)"
	@echo "    $(MUTED)Storage$(NC)  $(WHITE)PostgreSQL$(NC) $(DIM)(:5436/conversations)$(NC)"
	@echo "    $(MUTED)Docs$(NC)     $(WHITE)http://localhost:$(AGENT_PORT)/docs$(NC)"
	@echo ""
	@echo "  $(MUTED)Ctrl+C to stop$(NC)"
	@echo ""
	TOOLS__DOMAINS__EMAGINE__BASE_URL=http://localhost:$(KB_PORT) \
	CHECKPOINTER__BACKEND=postgres \
	CHECKPOINTER__POSTGRES_URL=$(POSTGRES_LOCAL_URL) \
	uv run uvicorn retrieval_agent.server:app \
		--app-dir src \
		--port $(AGENT_PORT) \
		--reload \
		--reload-exclude '.venv' \
		--reload-exclude '__pycache__'

agent-debug:
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ Retrieval Agent$(NC) $(MUTED)DEBUG MODE$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	$(call check_port,$(AGENT_PORT))
	@if ! curl -sf http://localhost:$(KB_PORT)/health >/dev/null 2>&1; then \
		echo "  $(WARNING)!$(NC) AKB not detected on :$(KB_PORT)"; \
		echo "    $(MUTED)Start AKB first or override$(NC) $(WHITE)KB_PORT$(NC)"; \
		echo ""; \
	fi
	@echo "    $(MUTED)Agent$(NC)    $(WHITE):$(AGENT_PORT)$(NC)"
	@echo "    $(MUTED)KB$(NC)       $(WHITE)http://localhost:$(KB_PORT)$(NC)"
	@echo "    $(MUTED)Memory$(NC)   $(DIM)In-memory (no persistence)$(NC)"
	@echo "    $(MUTED)Log$(NC)      $(WHITE)DEBUG$(NC) $(DIM)(pretty prints enabled)$(NC)"
	@echo "    $(MUTED)Docs$(NC)     $(WHITE)http://localhost:$(AGENT_PORT)/docs$(NC)"
	@echo ""
	@echo "  $(MUTED)Ctrl+C to stop$(NC)"
	@echo ""
	LOG_LEVEL=DEBUG TOOLS__DOMAINS__EMAGINE__BASE_URL=http://localhost:$(KB_PORT) uv run uvicorn retrieval_agent.server:app \
		--app-dir src \
		--port $(AGENT_PORT) \
		--reload \
		--reload-exclude '.venv' \
		--reload-exclude '__pycache__'

agent-real:
	@echo ""
	@echo "$(BOLD)$(BLUE)🤖 Starting Retrieval Agent (Real KB + In-Memory DB)$(NC)"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	$(call check_port,$(AGENT_PORT))
	@# Check if AKB is running
	@if ! curl -sf http://localhost:$(KB_PORT)/health >/dev/null 2>&1; then \
		echo "$(RED)❌ AKB not detected on port $(KB_PORT)$(NC)"; \
		echo "$(YELLOW)   Start AKB first or override KB_PORT$(NC)"; \
		echo ""; \
		exit 1; \
	fi
	@echo "$(CYAN)Agent Port:$(NC)     $(AGENT_PORT)"
	@echo "$(CYAN)Knowledge Base:$(NC) http://localhost:$(KB_PORT)"
	@echo "$(CYAN)Checkpointer:$(NC)   In-memory (conversations lost on restart)"
	@echo "$(CYAN)API Docs:$(NC)       http://localhost:$(AGENT_PORT)/docs"
	@echo ""
	@echo "$(YELLOW)Press Ctrl+C to stop$(NC)"
	@echo ""
	TOOLS__DOMAINS__EMAGINE__BASE_URL=http://localhost:$(KB_PORT) uv run uvicorn retrieval_agent.server:app \
		--app-dir src \
		--port $(AGENT_PORT) \
		--reload \
		--reload-exclude '.venv' \
		--reload-exclude '__pycache__'

# Production server with gunicorn + uvicorn workers (no reload, optimized)
agent-prod:
	@echo ""
	@echo "$(BOLD)$(GREEN)🚀 Starting Retrieval Agent (Production Mode)$(NC)"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	$(call check_port,$(AGENT_PORT))
	@echo "$(CYAN)Agent Port:$(NC)     $(AGENT_PORT)"
	@echo "$(CYAN)Workers:$(NC)        4 (uvicorn)"
	@echo "$(CYAN)Mode:$(NC)           Production (no reload)"
	@echo ""
	@echo "$(YELLOW)Press Ctrl+C to stop$(NC)"
	@echo ""
	cd src && uv run gunicorn retrieval_agent.server:app \
		--worker-class uvicorn.workers.UvicornWorker \
		--workers 4 \
		--bind 0.0.0.0:$(AGENT_PORT) \
		--timeout 120 \
		--keep-alive 5 \
		--access-logfile - \
		--error-logfile -

# ============================================================================
# Stop Commands
# ============================================================================

stop: stop-agent  ## Stop native server
	@echo ""
	@echo "$(GREEN)✅ All native servers stopped$(NC)"
	@echo ""

stop-agent:  ## Stop the retrieval agent
	@echo ""
	@echo "$(BOLD)$(YELLOW)🛑 Stopping Retrieval Agent$(NC)"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@if lsof -i :$(AGENT_PORT) -sTCP:LISTEN >/dev/null 2>&1; then \
		lsof -ti :$(AGENT_PORT) -sTCP:LISTEN | xargs kill -9 2>/dev/null || true; \
		sleep 1; \
		echo "$(GREEN)✅ Agent stopped (port $(AGENT_PORT))$(NC)"; \
	else \
		echo "$(CYAN)ℹ️  No agent running on port $(AGENT_PORT)$(NC)"; \
	fi
	@echo ""

# ============================================================================
# Testing & Validation
# ============================================================================

test:
	$(call clean_pycache)
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ Unit Tests$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	uv run pytest tests/unit -v

test-int:
	$(call clean_pycache)
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ Integration Tests$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	uv run pytest tests/integration -v

test-all:
	$(call clean_pycache)
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ All Tests$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	uv run pytest -v

query:
	@echo ""
	@echo "$(BOLD)$(BLUE)📤 Sending Test Query$(NC)"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@LRA_BASE_URL=$$($(LRA_RESOLVE_CMD)); \
	echo "$(CYAN)Endpoint:$(NC) POST $${LRA_BASE_URL}/api/internal/query"; \
	echo "$(CYAN)Query:$(NC)    \"What billing plans are available?\""; \
	echo ""; \
	curl -s -X POST "$${LRA_BASE_URL}/api/internal/query" \
		-H "Content-Type: application/json" \
		-d '{"query": "What billing plans are available?"}' | python3 -m json.tool || \
		(echo "$(RED)❌ Failed to connect. Is the agent running?$(NC)" && exit 1)
	@echo ""

chat:  ## Interactive CLI chat with the agent
	@echo ""
	@echo "$(BOLD)$(BLUE)💬 Starting CLI Chat$(NC)"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@LRA_BASE_URL=$$($(LRA_RESOLVE_CMD)); \
	if ! curl -sf "$${LRA_BASE_URL}/api/internal/health" >/dev/null 2>&1; then \
		echo "$(RED)❌ Agent not detected at $${LRA_BASE_URL}$(NC)"; \
		echo "$(YELLOW)   Start the agent first with: make agent-real$(NC)"; \
		exit 1; \
	fi; \
	uv run python scripts/chat.py --url "$${LRA_BASE_URL}"

stream:  ## Test streaming via interactive chat (AG-UI /copilot)
	@echo ""
	@echo "$(BOLD)$(BLUE)📡 Testing Streaming (AG-UI Protocol)$(NC)"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@LRA_BASE_URL=$$($(LRA_RESOLVE_CMD)); \
	echo "$(CYAN)Endpoint:$(NC) POST $${LRA_BASE_URL}/copilot"; \
	echo "$(CYAN)Note:$(NC)     Streaming uses the AG-UI protocol. Use the chat CLI or AG-UI test script."; \
	echo ""; \
	uv run python scripts/test_agui_integration.py --base-url "$${LRA_BASE_URL}"

health:  ## Quick health check (KB only)
	@echo ""
	@echo "$(BOLD)$(BLUE)💓 Health Check$(NC)"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@LRA_BASE_URL=$$($(LRA_RESOLVE_CMD)); \
	echo "$(CYAN)Endpoint:$(NC) $${LRA_BASE_URL}/api/internal/health"; \
	curl -s "$${LRA_BASE_URL}/api/internal/health" | python3 -m json.tool && \
		echo "$(GREEN)✅ Agent is healthy$(NC)" || \
		echo "$(RED)❌ Agent is not responding$(NC)"
	@echo ""

health-full:  ## Full health check including LLM (slower, makes API call)
	@echo ""
	@echo "$(BOLD)$(BLUE)💓 Full Health Check (with LLM)$(NC)"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@LRA_BASE_URL=$$($(LRA_RESOLVE_CMD)); \
	echo "$(CYAN)Endpoint:$(NC) $${LRA_BASE_URL}/api/internal/health?check_llm=true"; \
	curl -s "$${LRA_BASE_URL}/api/internal/health?check_llm=true" | python3 -m json.tool && \
		echo "$(GREEN)✅ Agent + LLM healthy$(NC)" || \
		echo "$(RED)❌ Health check failed$(NC)"
	@echo ""

check-llm:  ## Check LLM connectivity (validates Vertex AI / Gemini API setup)
	@echo ""
	@echo "$(BOLD)$(BLUE)🧪 Testing LLM Connectivity$(NC)"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	uv run python scripts/check_llm.py
	@echo ""

benchmark:
	@echo ""
	@echo "$(BOLD)$(BLUE)⚡ Running Performance Benchmarks$(NC)"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@LRA_BASE_URL=$$($(LRA_RESOLVE_CMD)); \
	echo "$(CYAN)Target:$(NC)     $${LRA_BASE_URL}"; \
	echo "$(CYAN)Iterations:$(NC) 5"; \
	echo "$(CYAN)Warmup:$(NC)     2"; \
	echo ""; \
	uv run python scripts/benchmark.py --base-url "$${LRA_BASE_URL}" --iterations 5 --warmup 2

golden-suite:
	@echo ""
	@echo "$(BOLD)$(BLUE)🏅 Running Golden Query Suite$(NC)"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo "$(CYAN)Suite:$(NC)      5 SQL + 5 Graph + 5 LRA"
	@echo "$(CYAN)AKB Base URL:$(NC) http://localhost:$(KB_PORT)"
	@echo "$(CYAN)LRA Base URL:$(NC) auto (health-based detection)"
	@echo "$(CYAN)Report:$(NC)     golden_query_suite_latest.md"
	@echo ""
	@echo "$(CYAN)Waiting for AKB readiness...$(NC)"
	@for i in 1 2 3 4 5 6 7 8 9 10 11 12; do \
		if curl -sf http://localhost:$(KB_PORT)/health >/dev/null 2>&1; then \
			echo "$(GREEN)✅ AKB is healthy$(NC)"; \
			break; \
		fi; \
		echo "$(YELLOW)⏳ AKB not ready yet (attempt $$i/12)$(NC)"; \
		sleep 5; \
	done
	uv run --env-file .env python scripts/golden_query_suite.py --akb-base-url http://localhost:$(KB_PORT) --lra-base-url auto --output golden_query_suite_latest.md
	@echo ""

acceptance:  ## Run all deployment quality gates (golden suite + latency + confidence)
	@echo ""
	@echo "$(BOLD)$(BLUE)🚦 Running Acceptance Quality Gates$(NC)"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	uv run --env-file .env python scripts/run_agentic_acceptance.py --akb-base-url http://localhost:$(KB_PORT) --lra-base-url auto
	@echo ""

# ============================================================================
# Utilities
# ============================================================================

status:  ## Show comprehensive status of all services
	@echo ""
	@echo "$(BOLD)$(BLUE)📊 Service Status$(NC)"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo ""
	@echo "$(BOLD)🔌 Port Status:$(NC)"
	@if lsof -i :$(AGENT_PORT) -sTCP:LISTEN >/dev/null 2>&1; then \
		echo "  $(GREEN)●$(NC) Port $(AGENT_PORT) (Agent)   - $(GREEN)IN USE$(NC)"; \
		if curl -sf http://localhost:$(AGENT_PORT)/api/internal/health >/dev/null 2>&1; then \
			echo "    └─ Health: $(GREEN)✅ Healthy$(NC)"; \
		else \
			echo "    └─ Health: $(YELLOW)⚠️  Not responding$(NC)"; \
		fi; \
	else \
		echo "  $(YELLOW)○$(NC) Port $(AGENT_PORT) (Agent)   - Available"; \
	fi
	@echo ""
	@echo "$(BOLD)🐳 Docker Containers:$(NC)"
	@docker compose ps --format "table {{.Name}}\t{{.Status}}\t{{.Ports}}" 2>/dev/null | head -10 || echo "  No Docker containers running"
	@echo ""
	@echo "$(BOLD)💡 Quick Actions:$(NC)"
	@echo "   $(CYAN)make stop$(NC)        - Stop all native servers"
	@echo "   $(CYAN)make docker-down$(NC) - Stop Docker containers"
	@echo ""

clean:  ## Clean Python cache files (__pycache__, *.pyc)
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ Cleaning Caches$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	@PYCACHE_COUNT=$$(find . -type d -name "__pycache__" -not -path "./.venv/*" 2>/dev/null | wc -l | tr -d ' '); \
	PYC_COUNT=$$(find . -type f -name "*.pyc" -not -path "./.venv/*" 2>/dev/null | wc -l | tr -d ' '); \
	find . -type d -name "__pycache__" -not -path "./.venv/*" -exec rm -rf {} + 2>/dev/null || true; \
	find . -type f -name "*.pyc" -not -path "./.venv/*" -delete 2>/dev/null || true; \
	echo "    $(SUCCESS)✓$(NC) Removed $$PYCACHE_COUNT __pycache__ dirs, $$PYC_COUNT .pyc files"
	@echo ""

clean-deep:  ## Deep clean: all caches, build artifacts, test outputs
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ Deep Cleaning$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	@# Python caches (excluding .venv)
	@find . -type d -name "__pycache__" -not -path "./.venv/*" -exec rm -rf {} + 2>/dev/null || true
	@find . -type f -name "*.pyc" -not -path "./.venv/*" -delete 2>/dev/null || true
	@echo "    $(SUCCESS)✓$(NC) Python cache"
	@# Linter/test caches
	@find . -type d -name ".pytest_cache" -exec rm -rf {} + 2>/dev/null || true
	@find . -type d -name ".mypy_cache" -exec rm -rf {} + 2>/dev/null || true
	@find . -type d -name ".ruff_cache" -exec rm -rf {} + 2>/dev/null || true
	@echo "    $(SUCCESS)✓$(NC) Linter caches (.pytest, .mypy, .ruff)"
	@# Build artifacts
	@find . -type d -name "*.egg-info" -exec rm -rf {} + 2>/dev/null || true
	@rm -rf build/ dist/ 2>/dev/null || true
	@echo "    $(SUCCESS)✓$(NC) Build artifacts"
	@# Coverage
	@rm -rf .coverage htmlcov/ 2>/dev/null || true
	@echo "    $(SUCCESS)✓$(NC) Coverage reports"
	@# Logs
	@rm -f logs/*.log 2>/dev/null || true
	@echo "    $(SUCCESS)✓$(NC) Log files"
	@echo ""
	@echo "  $(MUTED)Tip:$(NC) $(WHITE)make stop$(NC) $(MUTED)to stop servers$(NC)"
	@echo ""

lint:
	$(call clean_pycache)
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ Linting$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	@echo ""
	@echo "  $(MUTED)ruff...$(NC)"
	@uv run ruff check src tests
	@echo "  $(SUCCESS)✓$(NC) ruff passed"
	@echo ""
	@echo "  $(MUTED)mypy...$(NC)"
	@uv run mypy src
	@echo "  $(SUCCESS)✓$(NC) mypy passed"
	@echo ""
	@echo "  $(SUCCESS)✓$(NC) All checks passed"
	@echo ""

# ============================================================================
# Docker Commands (Containerized - production-like environment)
# ============================================================================

docker-build:
	$(call check_docker)
	$(call clean_pycache)
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ Building Docker Images$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	@docker compose build
	@echo ""
	@echo "  $(SUCCESS)✓$(NC) Build complete"
	@echo ""

docker-dev:
	$(call check_docker)
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ Docker Development$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	@echo "    $(MUTED)Agent$(NC)      $(DIM)+ PostgreSQL checkpointer$(NC)"
	@echo "    $(MUTED)AKB$(NC)        $(DIM)Expected on host port 8000$(NC)"
	@echo "    $(MUTED)Database$(NC)   $(DIM)PostgreSQL$(NC)"
	@echo ""
	@docker compose --profile dev up -d
	@echo ""
	@echo "  $(SUCCESS)✓$(NC) Services started"
	@echo ""
	@echo "    $(MUTED)API$(NC)     $(WHITE)http://localhost:$(AGENT_PORT)/docs$(NC)"
	@echo "    $(MUTED)Health$(NC)  $(WHITE)http://localhost:$(AGENT_PORT)/api/internal/health$(NC)"
	@echo "    $(MUTED)PG$(NC)      $(WHITE)localhost:5436$(NC)"
	@echo ""
	@echo "  $(MUTED)Test:$(NC) $(WHITE)make query$(NC)  $(MUTED)Logs:$(NC) $(WHITE)make docker-logs$(NC)"
	@echo "  $(MUTED)Tip:$(NC)  $(WHITE)make docker-dev-obs$(NC) to include Phoenix tracing"
	@echo ""

docker-dev-obs:
	$(call check_docker)
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ Docker Dev + Observability$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	@echo "    $(MUTED)Agent$(NC)      $(DIM)+ PostgreSQL checkpointer$(NC)"
	@echo "    $(MUTED)AKB$(NC)        $(DIM)Expected on host port 8000$(NC)"
	@echo "    $(MUTED)Database$(NC)   $(DIM)PostgreSQL$(NC)"
	@echo "    $(MUTED)Phoenix$(NC)    $(DIM)LLM Observability$(NC)"
	@echo ""
	@OBSERVABILITY__ENDPOINT=http://phoenix:6006/v1/traces docker compose --profile dev --profile observability up -d
	@echo ""
	@echo "  $(SUCCESS)✓$(NC) Services started (with observability)"
	@echo ""
	@echo "    $(MUTED)API$(NC)      $(WHITE)http://localhost:$(AGENT_PORT)/docs$(NC)"
	@echo "    $(MUTED)Phoenix$(NC)  $(WHITE)http://localhost:6006$(NC)"
	@echo "    $(MUTED)PG$(NC)       $(WHITE)localhost:5436$(NC)"
	@echo ""
	@echo "  $(MUTED)Test:$(NC) $(WHITE)make query$(NC)  $(MUTED)Traces:$(NC) $(WHITE)http://localhost:6006$(NC)"
	@echo ""

docker-prod:
	$(call check_docker)
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ Docker Production$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	@echo "    $(MUTED)Agent$(NC)      $(DIM)+ PostgreSQL checkpointer$(NC)"
	@echo "    $(MUTED)Database$(NC)   $(DIM)PostgreSQL$(NC)"
	@echo ""
	@echo "  $(WARNING)!$(NC) $(MUTED)Requires in .env:$(NC)"
	@echo "    $(DIM)TOOLS__DOMAINS__EMAGINE__BASE_URL, GOOGLE_CLOUD_PROJECT$(NC)"
	@echo ""
	@docker compose --profile prod up -d
	@echo ""
	@echo "  $(SUCCESS)✓$(NC) Production started"
	@echo ""
	@echo "    $(MUTED)API$(NC)     $(WHITE)http://localhost:$(AGENT_PORT)/docs$(NC)"
	@echo "    $(MUTED)Health$(NC)  $(WHITE)http://localhost:$(AGENT_PORT)/api/internal/health$(NC)"
	@echo ""

docker-down:
	$(call check_docker)
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ Stopping Docker Services$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	@docker compose --profile dev --profile prod --profile tools --profile observability down
	@echo ""
	@echo "  $(SUCCESS)✓$(NC) All services stopped"
	@echo ""

docker-restart:
	$(call check_docker)
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ Restarting Docker Services$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	@docker compose --profile dev --profile prod --profile tools --profile observability restart
	@echo ""
	@echo "  $(SUCCESS)✓$(NC) Services restarted"
	@echo ""

docker-clean:
	$(call check_docker)
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ Cleaning Docker Resources$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	@echo "  $(WARNING)!$(NC) $(MUTED)This will remove containers AND volumes$(NC)"
	@echo "    $(DIM)PostgreSQL data, Phoenix traces will be deleted$(NC)"
	@echo ""
	@docker compose --profile dev --profile prod --profile tools --profile observability down -v
	@echo ""
	@echo "  $(SUCCESS)✓$(NC) Docker resources cleaned"
	@echo ""
	@echo "$(GREEN)✅ Cleanup complete$(NC)"
	@echo ""

docker-logs:
	$(call check_docker)
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ Docker Logs$(NC) $(MUTED)(Ctrl+C to exit)$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	@echo ""
	@docker compose --profile dev --profile prod --profile tools --profile observability logs -f

docker-ps:
	$(call check_docker)
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ Running Containers$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	@echo ""
	@docker compose --profile dev --profile prod --profile tools --profile observability ps
	@echo ""

docker-shell:
	$(call check_docker)
	@echo ""
	@echo "$(BOLD)$(BLUE)🐚 Opening Shell in Retrieval Agent Container$(NC)"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo "$(YELLOW)Type 'exit' to leave$(NC)"
	@echo ""
	docker compose exec retrieval-agent /bin/bash

docker-pg:
	$(call check_docker)
	@echo ""
	@echo "$(BOLD)$(BLUE)🐘 Connecting to PostgreSQL$(NC)"
	@echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
	@echo "$(CYAN)Database:$(NC) conversations"
	@echo "$(CYAN)User:$(NC)     retrieval"
	@echo ""
	@echo "$(YELLOW)Useful commands:$(NC)"
	@echo "  \\dt                    - List tables"
	@echo "  SELECT * FROM checkpoints LIMIT 5;"
	@echo "  \\q                     - Exit"
	@echo ""
	docker compose exec postgres psql -U retrieval -d conversations

# =============================================================================
#  Phoenix (Open Source LLM Observability by Arize)
# =============================================================================

phoenix-up:  ## Start Phoenix (self-hosted LLM observability)
	$(call check_docker)
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ Phoenix$(NC) $(MUTED)LLM Observability by Arize$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	@echo "    $(MUTED)UI$(NC)       $(WHITE)http://localhost:6006$(NC)"
	@echo "    $(MUTED)License$(NC)  $(DIM)Elastic License 2.0 (self-hosted, free)$(NC)"
	@echo ""
	@echo "  $(DIM)No API keys needed! Just start and view traces.$(NC)"
	@echo ""
	@echo "  $(DIM)Features:$(NC)"
	@echo "    $(MUTED)•$(NC) Auto-instruments LangChain/LangGraph"
	@echo "    $(MUTED)•$(NC) Single container (no external DBs)"
	@echo "    $(MUTED)•$(NC) Prompt playground & evaluations"
	@echo ""
	@docker compose --profile observability up -d
	@echo ""
	@echo "  $(SUCCESS)✓$(NC) Phoenix starting $(DIM)(~10s first time)$(NC)"
	@echo ""

phoenix-down:  ## Stop Phoenix
	$(call check_docker)
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ Stopping Phoenix$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	@docker compose --profile observability down
	@echo ""
	@echo "  $(SUCCESS)✓$(NC) Phoenix stopped"
	@echo ""

phoenix-logs:  ## View Phoenix logs
	$(call check_docker)
	docker compose --profile observability logs -f phoenix

phoenix-status:  ## Check Phoenix status
	$(call check_docker)
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ Phoenix Status$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	@docker compose --profile observability ps 2>/dev/null || echo "  $(WARNING)!$(NC) Not running. $(WHITE)make phoenix-up$(NC)"
	@echo ""
	@curl -s http://localhost:6006/healthz 2>/dev/null && echo "  $(SUCCESS)✓$(NC) Healthy" || echo "  $(WARNING)!$(NC) Not reachable $(DIM)(may be starting)$(NC)"
	@echo ""

# =============================================================================
#  Frontend (Test UI)
# =============================================================================

FRONTEND_PORT ?= 3000

frontend:  ## Serve the simple JS test frontend (http://localhost:3000)
	@if [ ! -d frontend ]; then \
		echo "$(RED)Error: frontend/ directory not found. This target requires a local frontend build.$(NC)"; \
		echo "$(YELLOW)Use 'make frontend-nextjs' for the Next.js + CopilotKit frontend instead.$(NC)"; \
		exit 1; \
	fi
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ Test Frontend (JS)$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	@echo "    $(MUTED)URL$(NC)      $(WHITE)http://localhost:$(FRONTEND_PORT)$(NC)"
	@echo "    $(MUTED)API$(NC)      $(DIM)Expects agent on :$(AGENT_PORT)$(NC)"
	@echo ""
	@echo "  $(MUTED)Ctrl+C to stop$(NC)"
	@echo ""
	@cd frontend && python3 -m http.server $(FRONTEND_PORT) --bind 0.0.0.0

frontend-nextjs-install:  ## Install Next.js + CopilotKit test frontend dependencies
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ Installing Next.js Frontend$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	@cd frontend-nextjs && npm install

frontend-nextjs:  ## Run Next.js + CopilotKit test frontend (http://localhost:3001)
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ Next.js + CopilotKit Frontend$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	@echo "    $(MUTED)URL$(NC)      $(WHITE)http://localhost:3001$(NC)"
	@echo "    $(MUTED)API$(NC)      $(DIM)CopilotKit Runtime -> :$(AGENT_PORT)/copilot$(NC)"
	@echo ""
	@echo "  $(MUTED)This tests the production integration path:$(NC)"
	@echo "  $(MUTED)React + CopilotKit UI -> Runtime -> AG-UI Endpoint$(NC)"
	@echo ""
	@echo "  $(MUTED)Ctrl+C to stop$(NC)"
	@echo ""
	@cd frontend-nextjs && PORT=3001 npm run dev

# =============================================================================
#  Evaluation Pipeline (RAG Evaluation Enhancements - 002)
# =============================================================================

.PHONY: eval-full eval-full-with-surfaces eval-download eval-compare eval-upload

eval-full:  ## Run complete evaluation workflow (FR-013)
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ Full Evaluation Workflow$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	@echo "    $(MUTED)Download$(NC)  GCS → data/documents/"
	@echo "    $(MUTED)Generate$(NC)  Synthetic dataset"
	@echo "    $(MUTED)Curate$(NC)    LLM-assisted curation"
	@echo "    $(MUTED)Phoenix$(NC)   Upload dataset"
	@echo "    $(MUTED)Compare$(NC)   Multi-model evaluation"
	@echo "    $(MUTED)Report$(NC)    Upload to GCS"
	@echo ""
	uv run python scripts/eval_full.py

eval-full-with-surfaces:  ## eval-full + post-017 per-surface rubric + Vertex grading
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ Full Evaluation Workflow (+ post-017 surfaces)$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	@echo "    $(MUTED)Download$(NC)  GCS → data/documents/"
	@echo "    $(MUTED)Generate$(NC)  Synthetic dataset"
	@echo "    $(MUTED)Curate$(NC)    LLM-assisted curation"
	@echo "    $(MUTED)Phoenix$(NC)   Upload dataset"
	@echo "    $(MUTED)Compare$(NC)   Multi-model evaluation"
	@echo "    $(MUTED)Report$(NC)    Upload to GCS"
	@echo "    $(MUTED)Surfaces$(NC)  Per-surface rubric (post-017)"
	@echo "    $(MUTED)Vertex$(NC)    Vertex PointwiseMetric grading"
	@echo ""
	uv run python scripts/eval_full.py --with-surfaces

eval-download:  ## Download documents from GCS
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ Download Documents$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	uv run python scripts/download_documents.py

eval-compare:  ## Run model comparison (requires DATASET variable)
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ Model Comparison$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	@if [ -z "$(DATASET)" ]; then \
		echo "  $(ERROR)✗$(NC) DATASET not specified"; \
		echo ""; \
		echo "  $(MUTED)Usage:$(NC) make eval-compare DATASET=gold-dataset-2026-02-13"; \
		exit 1; \
	fi
	uv run python scripts/run_model_comparison.py --dataset $(DATASET)

eval-upload:  ## Upload report to GCS (requires REPORT variable)
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ Upload Report$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	@if [ -z "$(REPORT)" ]; then \
		echo "  $(ERROR)✗$(NC) REPORT not specified"; \
		echo ""; \
		echo "  $(MUTED)Usage:$(NC) make eval-upload REPORT=data/reports/comparison-report.md"; \
		exit 1; \
	fi
	uv run python scripts/upload_report.py $(REPORT)

# =============================================================================
#  Per-Surface Golden Evaluation (Spec 017 — Lean Graph Architecture)
#
#  Mirrors the pre-017 per-node eval targets (node-eval, node-eval-single,
#  node-eval-matrix, node-eval-vertex) but retargeted at the five LLM-driven
#  surfaces that remain after the 017 graph simplification.
# =============================================================================

.PHONY: per-surface-eval per-surface-eval-single per-surface-eval-fast \
        per-surface-eval-matrix vertex-eval latency-analysis

# ── Per-surface defaults (match pre-017 node eval) ─────────────────────────
# Override any of these on the command line, e.g.:
#   make per-surface-eval EVAL_MODELS=vertex_ai/gemini-2.5-flash EVAL_EFFORT=medium
EVAL_MODELS      ?= vertex_ai/claude-haiku-4-5,vertex_ai/claude-sonnet-4-6,vertex_ai/gemini-2.5-flash
EVAL_EFFORT      ?= low,medium,high
EVAL_CONCURRENCY ?= 120
EVAL_JUDGE_MODEL ?= vertex_ai/gemini-2.5-flash

# per-surface-eval-single expects SURFACE=<name> (no default; fails fast)
SURFACE ?=

per-surface-eval:  ## Run per-surface LLM eval (all surfaces, full matrix). Override: EVAL_MODELS=..., EVAL_EFFORT=..., EVAL_CONCURRENCY=...
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ Per-Surface LLM Evaluation$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	@echo "    $(WHITE)Models:$(NC)      $(EVAL_MODELS)"
	@echo "    $(WHITE)Effort:$(NC)      $(EVAL_EFFORT)"
	@echo "    $(WHITE)Concurrency:$(NC) $(EVAL_CONCURRENCY)"
	@echo "    $(WHITE)Judge:$(NC)       $(EVAL_JUDGE_MODEL)"
	@echo ""
	PYTHONUNBUFFERED=1 CHECKPOINTER__BACKEND=memory uv run --env-file .env python scripts/run_per_surface_eval.py \
		--surface all \
		--models "$(EVAL_MODELS)" \
		--reasoning-effort "$(EVAL_EFFORT)" \
		--concurrency $(EVAL_CONCURRENCY) \
		--judge-model "$(EVAL_JUDGE_MODEL)"
	@echo ""
	@echo "  $(SUCCESS)✓$(NC) Results saved to tests/golden/results/latest/"
	@echo ""

per-surface-eval-single:  ## Single-surface eval. Usage: make per-surface-eval-single SURFACE=conversational_gate
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ Per-Surface LLM Evaluation ($(SURFACE))$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	@if [ -z "$(SURFACE)" ]; then \
		echo "  $(ERROR)✗$(NC) SURFACE not specified"; \
		echo ""; \
		echo "  $(MUTED)Usage:$(NC) make per-surface-eval-single SURFACE=conversational_gate"; \
		echo "  $(MUTED)Valid:$(NC) conversational_gate | agent_tool_decision | finalize_self_report | judge_grounding | analyze_and_plan"; \
		exit 1; \
	fi
	PYTHONUNBUFFERED=1 CHECKPOINTER__BACKEND=memory uv run --env-file .env python scripts/run_per_surface_eval.py \
		--surface "$(SURFACE)" \
		--models "$(EVAL_MODELS)" \
		--reasoning-effort "$(EVAL_EFFORT)" \
		--concurrency $(EVAL_CONCURRENCY) \
		--skip-judge
	@echo ""

per-surface-eval-fast:  ## Per-surface eval without rubric scoring (Layer 1 only)
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ Per-Surface LLM Evaluation (fast mode, no rubric)$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	@echo "    $(WHITE)Models:$(NC)      $(EVAL_MODELS)"
	@echo "    $(WHITE)Effort:$(NC)      $(EVAL_EFFORT)"
	@echo "    $(WHITE)Concurrency:$(NC) $(EVAL_CONCURRENCY)"
	@echo ""
	PYTHONUNBUFFERED=1 CHECKPOINTER__BACKEND=memory uv run --env-file .env python scripts/run_per_surface_eval.py \
		--surface $(if $(SURFACE),$(SURFACE),all) \
		--models "$(EVAL_MODELS)" \
		--reasoning-effort "$(EVAL_EFFORT)" \
		--concurrency $(EVAL_CONCURRENCY) \
		--skip-rubric

.PHONY: lane-provenance-check lane-dashboard-probe lane-pre-impl-gate

lane-provenance-check:  ## Spec 020 — audit tool_lane golden dataset (FR-018 + C-003)
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ Tool-Lane Dataset Provenance Check$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	@uv run --env-file .env python scripts/lane_dataset_provenance_check.py

lane-dashboard-probe:  ## Spec 020 — verify turn.* span attributes land in Phoenix
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ Phoenix Tool-Lane Dashboard Probe$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	@echo "    $(WHITE)Tip:$(NC) kubectl port-forward service/phoenix 6006:6006 -n ignition-internal first"
	@echo ""
	@uv run --env-file .env python scripts/phoenix_lane_dashboard_probe.py

lane-pre-impl-gate:  ## Spec 020 — run / refresh the T052 pre-implementation gate
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ Tool-Lane Pre-Implementation Gate (T052 / T056b)$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	@echo "    $(WHITE)Tip:$(NC) kubectl port-forward service/phoenix 6006:6006 -n ignition-internal first"
	@echo "    $(WHITE)Override:$(NC) WINDOW_DAYS=14 TARGET_SAMPLE=100 PHOENIX_PROJECT=retrieval-agent"
	@echo ""
	@CHECKPOINTER__BACKEND=memory uv run --env-file .env python \
	  specs/020-tool-lane-selection/scripts/run_pre_impl_gate.py

per-surface-eval-matrix:  ## Full matrix + chained Vertex AI rubric (mirrors pre-017 node-eval-matrix)
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ Full Matrix Evaluation$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	@echo "    $(WHITE)Models:$(NC)      $(EVAL_MODELS)"
	@echo "    $(WHITE)Efforts:$(NC)     low,medium,high"
	@echo "    $(WHITE)Concurrency:$(NC) $(EVAL_CONCURRENCY)"
	@echo "    $(WHITE)Judge:$(NC)       $(EVAL_JUDGE_MODEL)"
	@echo ""
	@_tmplog=$$(mktemp); \
	PYTHONUNBUFFERED=1 CHECKPOINTER__BACKEND=memory uv run --env-file .env python scripts/run_per_surface_eval.py \
		--surface all \
		--models "$(EVAL_MODELS)" \
		--reasoning-effort "low,medium,high" \
		--concurrency $(EVAL_CONCURRENCY) \
		--judge-model "$(EVAL_JUDGE_MODEL)" | tee "$$_tmplog"; \
	_run_dir=$$(grep '^RUN_DIR=' "$$_tmplog" | tail -1 | cut -d= -f2); \
	rm -f "$$_tmplog"; \
	if [ -z "$$_run_dir" ] || [ ! -f "$$_run_dir/raw_results.json" ]; then \
		echo ""; \
		echo "  $(ERROR)✗$(NC) Per-surface run did not emit RUN_DIR/raw_results.json; skipping Vertex step"; \
		exit 1; \
	fi; \
	echo ""; \
	echo "  $(BOLD)$(PRIMARY)◆ Vertex AI Rubric Evaluation (chained)$(NC)"; \
	echo "  $(MUTED)──────────────────────────────────────────────$(NC)"; \
	echo "    $(WHITE)Input:$(NC)       $$_run_dir/raw_results.json"; \
	echo "    $(WHITE)Concurrency:$(NC) $(EVAL_CONCURRENCY)"; \
	echo ""; \
	PYTHONUNBUFFERED=1 uv run --env-file .env python scripts/run_vertex_eval.py \
		--input "$$_run_dir/raw_results.json" \
		--concurrency $(EVAL_CONCURRENCY); \
	echo ""; \
	echo "  $(BOLD)$(PRIMARY)◆ Latency Analysis (chained)$(NC)"; \
	echo "  $(MUTED)──────────────────────────────────────────────$(NC)"; \
	echo "    $(WHITE)Run dir:$(NC)     $$_run_dir"; \
	echo "    $(WHITE)Judge:$(NC)       $(EVAL_JUDGE_MODEL)"; \
	echo ""; \
	PYTHONUNBUFFERED=1 uv run --env-file .env python scripts/run_latency_analysis.py \
		--run-dir "$$_run_dir" \
		--judge-model "$(EVAL_JUDGE_MODEL)"; \
	echo ""; \
	echo "  $(SUCCESS)✓$(NC) Full matrix + Vertex AI + latency analysis in $$_run_dir/"

# ── Vertex-only: score an existing run (mirrors pre-017 node-eval-vertex) ──
# Usage: make vertex-eval                            # uses latest run
#        make vertex-eval EVAL_RUN=20260417-095454   # specific run id
#        make vertex-eval INPUT=path/to/raw_results.json  # explicit file
EVAL_RUN ?= latest

vertex-eval:  ## Vertex AI rubric scoring on existing run. Usage: make vertex-eval [EVAL_RUN=<id>|INPUT=<path>]
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ Vertex AI Rubric Evaluation$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	@_input="$(INPUT)"; \
	if [ -z "$$_input" ]; then \
		_input="tests/golden/results/$(EVAL_RUN)/raw_results.json"; \
	fi; \
	if [ ! -f "$$_input" ]; then \
		echo "  $(ERROR)✗$(NC) raw_results.json not found: $$_input"; \
		echo ""; \
		echo "  $(MUTED)Usage:$(NC) make vertex-eval                         # latest run"; \
		echo "         make vertex-eval EVAL_RUN=20260417-095454"; \
		echo "         make vertex-eval INPUT=path/to/raw_results.json"; \
		exit 1; \
	fi; \
	echo "    $(WHITE)Input:$(NC)       $$_input"; \
	echo "    $(WHITE)Concurrency:$(NC) $(EVAL_CONCURRENCY)"; \
	echo ""; \
	PYTHONUNBUFFERED=1 uv run --env-file .env python scripts/run_vertex_eval.py \
		--input "$$_input" \
		--concurrency $(EVAL_CONCURRENCY)
	@echo ""
	@echo "  $(SUCCESS)✓$(NC) Vertex AI report saved alongside raw_results.json"
	@echo ""

# ── Latency analysis: deterministic stats + LLM narrative on an existing run ─
# Usage: make latency-analysis                            # uses latest run
#        make latency-analysis EVAL_RUN=20260417-102605   # specific run id
#        make latency-analysis RUN_DIR=tests/golden/results/20260417-102605
latency-analysis:  ## Latency analysis (deterministic + LLM narrative) on an existing run. Usage: make latency-analysis [EVAL_RUN=<id>|RUN_DIR=<path>]
	@echo ""
	@echo "  $(BOLD)$(PRIMARY)◆ Latency Analysis$(NC)"
	@echo "  $(MUTED)──────────────────────────────────────────────$(NC)"
	@_run_dir="$(RUN_DIR)"; \
	if [ -z "$$_run_dir" ]; then \
		_run_dir="tests/golden/results/$(EVAL_RUN)"; \
	fi; \
	if [ ! -f "$$_run_dir/raw_results.json" ]; then \
		echo "  $(ERROR)✗$(NC) raw_results.json not found under: $$_run_dir"; \
		echo ""; \
		echo "  $(MUTED)Usage:$(NC) make latency-analysis                          # latest run"; \
		echo "         make latency-analysis EVAL_RUN=20260417-102605"; \
		echo "         make latency-analysis RUN_DIR=tests/golden/results/20260417-102605"; \
		exit 1; \
	fi; \
	echo "    $(WHITE)Run dir:$(NC)     $$_run_dir"; \
	echo "    $(WHITE)Judge:$(NC)       $(EVAL_JUDGE_MODEL)"; \
	echo ""; \
	PYTHONUNBUFFERED=1 uv run --env-file .env python scripts/run_latency_analysis.py \
		--run-dir "$$_run_dir" \
		--judge-model "$(EVAL_JUDGE_MODEL)"
	@echo ""
	@echo "  $(SUCCESS)✓$(NC) Latency analysis saved to $$_run_dir/latency_analysis.md"
	@echo ""
