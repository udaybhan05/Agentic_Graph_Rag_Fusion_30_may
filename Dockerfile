# syntax=docker/dockerfile:1
# Retrieval Agent Dockerfile
# Multi-stage build for smaller production image
#
# BuildKit cache mounts keep uv's download cache in a persistent volume
# so unchanged packages are never re-downloaded across rebuilds.

# ============================================
# Stage 1: Builder
# ============================================
FROM python:3.13-slim AS builder

WORKDIR /app

# Install build dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Install uv for fast package management
RUN pip install uv

# --- Dependency caching layer ---
# Copy only dependency files first so this layer is only invalidated when
# pyproject.toml / uv.lock change — not when source code changes.
COPY pyproject.toml uv.lock README.md ./

# Install dependencies with BuildKit cache mount for uv downloads
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev

# --- Application layer (changes often, cached deps above are reused) ---
COPY src/ ./src/
COPY configs/ ./configs/

# Install the package with postgres storage and observability support
RUN --mount=type=cache,target=/root/.cache/uv \
    uv pip install -e ".[storage,observability,evaluation]"

# ============================================
# Stage 2: Runtime
# ============================================
FROM python:3.13-slim AS runtime

WORKDIR /app

# Install runtime dependencies only
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Create non-root user for security
RUN useradd --create-home --shell /bin/bash appuser

# Copy virtual environment from builder
COPY --from=builder --chown=appuser:appuser /app/.venv /app/.venv

# Copy application code
COPY --from=builder --chown=appuser:appuser /app/src /app/src
COPY --from=builder --chown=appuser:appuser /app/configs /app/configs

# Copy entrypoint script
COPY --chown=appuser:appuser docker/entrypoint.sh /app/entrypoint.sh
RUN chmod +x /app/entrypoint.sh

# Set environment variables
ENV PATH="/app/.venv/bin:$PATH"
ENV PYTHONPATH="/app/src"
ENV PYTHONUNBUFFERED=1

# Default configuration (can be overridden)
ENV HOST=0.0.0.0
ENV PORT=8001
ENV WORKERS=2
ENV LOG_LEVEL=info
ENV SERVER_MODE=production

# Health check using the PORT env var so it adapts when overridden.
# start-period accounts for heavy Python module loading (~45s) plus
# lifespan initialization (checkpointer, metadata pool, AKB metadata).
HEALTHCHECK --interval=30s --timeout=10s --start-period=120s --retries=3 \
    CMD ["sh", "-c", "curl -f \"http://localhost:${PORT}/api/internal/health\" || exit 1"]

# Switch to non-root user
USER appuser

# Expose port
EXPOSE 8001

# Run the application
ENTRYPOINT ["/app/entrypoint.sh"]
