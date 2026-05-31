#!/usr/bin/env bash
# ===========================================================================
# Ignition Framework - All-Docker Local Startup
# ===========================================================================
# Brings up the entire Ignition stack in Docker containers connected via
# a shared 'ignition-net' bridge network.
#
# Usage:
#   ./scripts/start-all-docker.sh              # Start (fast, no rebuild)
#   ./scripts/start-all-docker.sh --build      # Start + rebuild changed images
#   ./scripts/start-all-docker.sh --nuke       # Wipe everything and rebuild from scratch
#   ./scripts/start-all-docker.sh --down       # Stop all services
#   ./scripts/start-all-docker.sh --status     # Show status of all services
#
# Prerequisites:
#   - Docker Desktop running
#   - All repos cloned as siblings under the same parent directory
#   - .env files configured in: AKB, LRA, Glass-Box-BE
#   - GCP credentials for Vertex AI (gcloud auth application-default login)
# ===========================================================================

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LRA_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
REPOS_DIR="$(cd "$LRA_DIR/.." && pwd)"

AKB_DIR="$REPOS_DIR/agentic-knowledge-base"
INFERENCE_DIR="$REPOS_DIR/inference-service"
DOCEX_DIR="$REPOS_DIR/document-extractor"
THINKY_DIR="$REPOS_DIR/thinky-proxy"
GLASS_BE_DIR="$REPOS_DIR/glass-box-be"
GLASS_FE_DIR="$REPOS_DIR/glass-box-fe"

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

log()  { echo -e "${BLUE}[ignition]${NC} $1"; }
ok()   { echo -e "${GREEN}[   ok   ]${NC} $1"; }
warn() { echo -e "${YELLOW}[ warn  ]${NC} $1"; }
err()  { echo -e "${RED}[ error ]${NC} $1"; }

check_dir() {
    if [ ! -d "$1" ]; then
        err "Directory not found: $1"
        err "Ensure all repos are cloned as siblings under $REPOS_DIR"
        exit 1
    fi
}

ensure_network() {
    if ! docker network inspect ignition-net &>/dev/null; then
        log "Creating shared Docker network: ignition-net"
        docker network create ignition-net
        ok "Network created"
    else
        ok "Network ignition-net already exists"
    fi
}

stop_all() {
    log "Stopping all Ignition services..."

    log "Stopping Glass-Box-FE..."
    (cd "$GLASS_FE_DIR" && docker compose -f docker-compose.local.yml down 2>/dev/null) || true

    log "Stopping Glass-Box-BE..."
    (cd "$GLASS_BE_DIR" && docker compose down 2>/dev/null) || true

    log "Stopping Thinky-Proxy..."
    (cd "$THINKY_DIR" && docker compose -f docker-compose.ignition.yml down 2>/dev/null) || true

    log "Stopping LRA (Retrieval Agent)..."
    (cd "$LRA_DIR" && docker compose --profile prod down 2>/dev/null) || true

    log "Stopping AKB..."
    (cd "$AKB_DIR" && docker compose down 2>/dev/null) || true

    log "Stopping Document Extractor..."
    (cd "$DOCEX_DIR" && docker compose down 2>/dev/null) || true

    log "Stopping Inference Service..."
    (cd "$INFERENCE_DIR" && docker compose down 2>/dev/null) || true

    ok "All services stopped"
}

show_status() {
    log "Service status on ignition-net:"
    echo ""
    printf "%-25s %-15s %-30s\n" "SERVICE" "STATUS" "PORTS"
    printf "%-25s %-15s %-30s\n" "-------" "------" "-----"

    for container in inference-service document-extractor-api ingestion_app_dev retrieval-agent thinky-proxy glass-box-app glass-box-fe; do
        status=$(docker inspect --format='{{.State.Status}}' "$container" 2>/dev/null || echo "not found")
        ports=$(docker port "$container" 2>/dev/null | tr '\n' ', ' | sed 's/,$//' || echo "-")
        if [ "$status" = "running" ]; then
            printf "%-25s ${GREEN}%-15s${NC} %-30s\n" "$container" "$status" "$ports"
        elif [ "$status" = "not found" ]; then
            printf "%-25s ${YELLOW}%-15s${NC} %-30s\n" "$container" "$status" "-"
        else
            printf "%-25s ${RED}%-15s${NC} %-30s\n" "$container" "$status" "-"
        fi
    done
    echo ""
}

start_all() {
    local BUILD_FLAG=""
    if [ "${DO_BUILD:-false}" = "true" ]; then
        BUILD_FLAG="--build"
        log "Starting Ignition Framework (all-Docker, with rebuild)..."
    else
        log "Starting Ignition Framework (all-Docker, cached images)..."
    fi
    echo ""

    for dir in "$AKB_DIR" "$INFERENCE_DIR" "$DOCEX_DIR" "$THINKY_DIR" "$GLASS_BE_DIR" "$GLASS_FE_DIR" "$LRA_DIR"; do
        check_dir "$dir"
    done
    ok "All repo directories found"

    ensure_network

    # Layer 1: Infrastructure-only services (databases, inference)
    log "=== Layer 1: Infrastructure & Inference ==="

    log "Starting Inference Service..."
    (cd "$INFERENCE_DIR" && docker compose up -d $BUILD_FLAG)
    ok "Inference Service started (host:8002 -> container:8000)"

    log "Starting Document Extractor..."
    (cd "$DOCEX_DIR" && docker compose up -d $BUILD_FLAG)
    ok "Document Extractor started (host:8010 -> container:8000)"

    # Layer 2: AKB (depends on inference + docex)
    log ""
    log "=== Layer 2: Agentic Knowledge Base ==="

    log "Starting AKB (Neo4j + Weaviate + PostgreSQL + App)..."
    (cd "$AKB_DIR" && docker compose up -d $BUILD_FLAG)
    ok "AKB started (host:8000 -> container:8000)"

    # Layer 3: LRA (depends on AKB)
    log ""
    log "=== Layer 3: Retrieval Agent ==="

    log "Starting LRA with PostgreSQL..."
    (cd "$LRA_DIR" && docker compose --profile prod up -d $BUILD_FLAG)
    ok "LRA started (host:8001 -> container:8001)"

    # Layer 4: Thinky-Proxy (depends on AKB)
    log ""
    log "=== Layer 4: Thinky Proxy ==="

    log "Starting Thinky-Proxy..."
    (cd "$THINKY_DIR" && docker compose -f docker-compose.ignition.yml up -d $BUILD_FLAG)
    ok "Thinky-Proxy started (host:8003 -> container:8001)"

    # Layer 5: Glass-Box-BE (depends on LRA + Thinky-Proxy)
    log ""
    log "=== Layer 5: Glass-Box Backend ==="

    log "Starting Glass-Box-BE (PostgreSQL + Redis + NestJS)..."
    (cd "$GLASS_BE_DIR" && docker compose up -d $BUILD_FLAG)
    ok "Glass-Box-BE started (host:3000 -> container:3000)"

    # Layer 6: Glass-Box-FE
    log ""
    log "=== Layer 6: Glass-Box Frontend ==="

    log "Building & starting Glass-Box-FE..."
    (cd "$GLASS_FE_DIR" && docker compose -f docker-compose.local.yml up -d $BUILD_FLAG)
    ok "Glass-Box-FE started (host:3001 -> container:80)"

    echo ""
    log "============================================"
    ok "All services started!"
    log "============================================"
    echo ""
    log "Access points:"
    echo "  Frontend:          http://localhost:3001"
    echo "  Glass-Box-BE API:  http://localhost:3000/api/health"
    echo "  Retrieval Agent:   http://localhost:8001/api/internal/health"
    echo "  AKB:               http://localhost:8000/health"
    echo "  Thinky-Proxy:      http://localhost:8003/health"
    echo "  Inference Service: http://localhost:8002/health"
    echo "  Document Extractor:http://localhost:8010/health"
    echo ""
    log "Use './scripts/start-all-docker.sh --status' to check service health"
    log "Use './scripts/start-all-docker.sh --down' to stop everything"
}

nuke_and_rebuild() {
    warn "NUKE MODE: Stopping everything, removing containers, images, and volumes..."
    echo ""

    stop_all

    log "Removing Ignition containers and volumes..."
    (cd "$GLASS_FE_DIR" && docker compose -f docker-compose.local.yml down -v --rmi local 2>/dev/null) || true
    (cd "$GLASS_BE_DIR" && docker compose down -v --rmi local 2>/dev/null) || true
    (cd "$THINKY_DIR" && docker compose -f docker-compose.ignition.yml down -v --rmi local 2>/dev/null) || true
    (cd "$LRA_DIR" && docker compose --profile prod down -v --rmi local 2>/dev/null) || true
    (cd "$AKB_DIR" && docker compose down -v --rmi local 2>/dev/null) || true
    (cd "$DOCEX_DIR" && docker compose down -v --rmi local 2>/dev/null) || true
    (cd "$INFERENCE_DIR" && docker compose down -v --rmi local 2>/dev/null) || true

    log "Removing ignition-net network..."
    docker network rm ignition-net 2>/dev/null || true

    log "Pruning dangling images and build cache..."
    docker image prune -f 2>/dev/null || true
    docker builder prune -f 2>/dev/null || true

    ok "Everything wiped clean"
    echo ""

    log "Rebuilding from scratch..."
    DO_BUILD=true start_all
}

case "${1:-}" in
    --down)
        stop_all
        ;;
    --status)
        show_status
        ;;
    --build)
        DO_BUILD=true start_all
        ;;
    --nuke)
        nuke_and_rebuild
        ;;
    *)
        start_all
        ;;
esac
