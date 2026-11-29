# Stage 1: Official llama.cpp server binary (CPU-ready for Cloud Run)
FROM ghcr.io/ggml-org/llama.cpp:server AS llama-server

# Stage 2: Unified VaultGraph runtime (Context Control UI + AI/KG/MCP API + Dev Workbench + Guardian 0.8B SLM)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080 \
    GUARDIAN_PORT=8081 \
    GUARDIAN_BASE_URL=http://127.0.0.1:8081/v1 \
    GUARDIAN_MODEL_NAME=local \
    GUARDIAN_TIMEOUT_SECONDS=30 \
    GUARDIAN_FALLBACK_MODE=deny \
    VAULTGRAPH_AI_HOST=0.0.0.0 \
    VAULTGRAPH_PUBLIC_MODE=true \
    VAULTGRAPH_ENABLE_WORKBENCH=true \
    VAULTGRAPH_SEED_MOCK=true \
    VAULTGRAPH_DB_PATH=/app/data/vaultgraph.db \
    VAULTGRAPH_VAULT_ROOT=/app/data/vault \
    VAULTGRAPH_CHDB_PATH=/app/data/chdb \
    LD_LIBRARY_PATH=/opt/llama

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    libgomp1 \
    poppler-utils \
    && rm -rf /var/lib/apt/lists/*

# Copy llama-server binary and shared libraries
RUN mkdir -p /opt/llama /app/ai/guardian/models /app/data/vault /app/data/chdb
COPY --from=llama-server /app/llama-server /opt/llama/llama-server
COPY --from=llama-server /app/*.so* /opt/llama/

WORKDIR /app

# Install Python dependencies (core + MCP + embedded ClickHouse chDB)
COPY ai/pyproject.toml /app/ai/pyproject.toml
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir \
      "fastapi>=0.115.0" \
      "uvicorn[standard]>=0.32.0" \
      "pydantic>=2.9.0" \
      "httpx>=0.27.0" \
      "numpy>=1.26.0" \
      "python-multipart>=0.0.12" \
      "cryptography>=43.0.0" \
      "mcp>=1.2.0" \
      "chdb>=4.0.0" \
      "pypdf>=5.0.0"

# Copy application code, frontend, mock dataset generator, and Guardian dataset
COPY ai /app/ai
COPY frontend /app/frontend
COPY database /app/database
COPY data/mock_company /app/data/mock_company
COPY deploy/gcp/start.sh /app/deploy/gcp/start.sh
RUN chmod +x /app/deploy/gcp/start.sh

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD curl -fsS http://127.0.0.1:${PORT}/healthz >/dev/null || exit 1

ENTRYPOINT ["/app/deploy/gcp/start.sh"]
