#!/bin/bash
set -e

echo "============================================"
echo "Retrieval Agent - Starting"
echo "============================================"
KB_URL="${KNOWLEDGE_BASE__BASE_URL:-${TOOLS__DOMAINS__EMAGINE__BASE_URL:-http://localhost:8000}}"
echo "Host:               ${HOST:-0.0.0.0}"
echo "Port:               ${PORT:-8001}"
echo "Workers:            ${WORKERS:-2}"
echo "Log Level:          ${LOG_LEVEL:-info}"
echo "Mode:               ${SERVER_MODE:-production}"
echo "Knowledge Base URL: ${KB_URL}"
echo "Checkpointer:       ${CHECKPOINTER__BACKEND:-memory}"
echo "============================================"

# Wait for dependencies if needed
if [ -n "$WAIT_FOR_KB" ] && [ "$WAIT_FOR_KB" = "true" ]; then
    echo "Waiting for Knowledge Base to be ready..."
    check_kb_health() {
        if [ -n "${KNOWLEDGE_BASE__PROXY_SECRET:-}" ]; then
            curl -sf -H "X-Proxy-Secret: ${KNOWLEDGE_BASE__PROXY_SECRET}" "${KB_URL}/health" > /dev/null 2>&1
        else
            curl -sf "${KB_URL}/health" > /dev/null 2>&1
        fi
    }

    until check_kb_health; do
        echo "  Knowledge Base not ready, waiting..."
        sleep 2
    done
    echo "  Knowledge Base is ready!"
fi

if [ -n "$CHECKPOINTER__POSTGRES_URL" ] && [ "$CHECKPOINTER__BACKEND" = "postgres" ]; then
    echo "Waiting for PostgreSQL to be ready..."
    PG_HOST=$(echo "$CHECKPOINTER__POSTGRES_URL" | sed -n 's/.*@\([^:\/]*\).*/\1/p')
    PG_PORT=$(echo "$CHECKPOINTER__POSTGRES_URL" | sed -n 's/.*:\([0-9]*\)\/.*/\1/p')
    PG_PORT=${PG_PORT:-5432}

    until python -c "import socket,sys; s=socket.socket(); s.settimeout(1); s.connect((sys.argv[1], int(sys.argv[2]))); s.close()" "$PG_HOST" "$PG_PORT" 2>/dev/null; do
        echo "  PostgreSQL not ready at ${PG_HOST}:${PG_PORT}, waiting..."
        sleep 2
    done
    echo "  PostgreSQL is ready!"
fi

# Run the application based on mode
if [ "${SERVER_MODE:-production}" = "development" ]; then
    # Development mode: uvicorn with hot reload
    echo "Starting in DEVELOPMENT mode (hot reload enabled)..."
    exec python -m uvicorn retrieval_agent.server:app \
        --host "${HOST:-0.0.0.0}" \
        --port "${PORT:-8001}" \
        --reload \
        --log-level "${LOG_LEVEL:-info}"
else
    # Production mode: gunicorn with uvicorn workers
    # --preload: load app once in master, then fork (saves ~40s per worker + memory via COW)
    # --max-requests / --jitter: recycle workers periodically to bound RSS
    #   growth from libtorch/litellm internals. Override via MAX_REQUESTS/
    #   MAX_REQUESTS_JITTER env vars. Defaults raised to 5000 (was 1000) to
    #   cut recycling frequency 5x — every recycle prints noisy "Task was
    #   destroyed but it is pending" warnings from litellm/phoenix that we
    #   cannot fully drain in 30s of graceful timeout.
    echo "Starting in PRODUCTION mode (gunicorn + uvicorn workers)..."
    exec gunicorn retrieval_agent.server:app \
        --worker-class uvicorn.workers.UvicornWorker \
        --workers "${WORKERS:-2}" \
        --bind "${HOST:-0.0.0.0}:${PORT:-8001}" \
        --preload \
        --timeout 180 \
        --keep-alive 5 \
        --graceful-timeout 30 \
        --max-requests "${MAX_REQUESTS:-5000}" \
        --max-requests-jitter "${MAX_REQUESTS_JITTER:-250}" \
        --access-logfile - \
        --error-logfile - \
        --log-level "${LOG_LEVEL:-info}" \
        --capture-output
fi
