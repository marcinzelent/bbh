# Unified VaultGraph runtime on official llama.cpp server base (Ubuntu 24.04)
# Guarantees 100% ABI compatibility for llama-server + Python 3.12 + ClickHouse chDB
FROM ghcr.io/ggml-org/llama.cpp:server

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
    VAULTGRAPH_CLOUD_UPLOADS=true \
    VAULTGRAPH_ENABLE_WORKBENCH=true \
    VAULTGRAPH_SEED_MOCK=true \
    VAULTGRAPH_DB_PATH=/srv/vaultgraph/data/vaultgraph.db \
    VAULTGRAPH_VAULT_ROOT=/srv/vaultgraph/data/vault \
    VAULTGRAPH_CHDB_PATH=/srv/vaultgraph/data/chdb \
    GUARDIAN_MODEL_PATH=/srv/vaultgraph/ai/guardian/models/guardian-0.8b-q8_0.gguf \
    LD_LIBRARY_PATH=/opt/llama \
    PATH="/opt/venv/bin:${PATH}"

# Preserve llama-server and its shared libraries before switching WORKDIR
RUN mkdir -p /opt/llama && cp -a /app/* /opt/llama/

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    poppler-utils \
    python3 \
    python3-pip \
    python3-venv \
    && rm -rf /var/lib/apt/lists/*

# Create isolated Python venv and install VaultGraph dependencies
RUN python3 -m venv /opt/venv && \
    /opt/venv/bin/pip install --no-cache-dir --upgrade pip && \
    /opt/venv/bin/pip install --no-cache-dir \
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

WORKDIR /srv/vaultgraph
RUN mkdir -p /srv/vaultgraph/ai/guardian/models /srv/vaultgraph/data/vault /srv/vaultgraph/data/chdb

# Copy application code, frontend, mock dataset generator, and Guardian model
COPY ai /srv/vaultgraph/ai
COPY frontend /srv/vaultgraph/frontend
COPY database /srv/vaultgraph/database
COPY data/mock_company /srv/vaultgraph/data/mock_company
COPY deploy/gcp/start.sh /srv/vaultgraph/deploy/gcp/start.sh
RUN chmod +x /srv/vaultgraph/deploy/gcp/start.sh

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD curl -fsS http://127.0.0.1:${PORT}/health >/dev/null || exit 1

ENTRYPOINT ["/srv/vaultgraph/deploy/gcp/start.sh"]
