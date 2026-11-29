#!/usr/bin/env bash
set -euo pipefail

PORT="${PORT:-8080}"
GUARDIAN_PORT="${GUARDIAN_PORT:-8081}"
MODEL_PATH="${GUARDIAN_MODEL_PATH:-/app/ai/guardian/models/guardian-0.8b-q8_0.gguf}"
LLAMA_THREADS="${LLAMA_THREADS:-4}"
PARALLEL_SLOTS="${PARALLEL_SLOTS:-2}"
CTX_SIZE="${CTX_SIZE:-4096}"

mkdir -p "${VAULTGRAPH_VAULT_ROOT:-/app/data/vault}" "${VAULTGRAPH_CHDB_PATH:-/app/data/chdb}"

# Seed the corporate mock dataset once if the encrypted SQLite DB does not exist yet
if [ "${VAULTGRAPH_SEED_MOCK:-true}" = "true" ] && [ ! -f "${VAULTGRAPH_DB_PATH:-/app/data/vaultgraph.db}" ]; then
  echo "[VaultGraph] Seeding corporate mock dataset into ${VAULTGRAPH_DB_PATH:-/app/data/vaultgraph.db}..."
  python3 /app/data/mock_company/generate_mock_data.py --ingest || echo "[VaultGraph] Warning: mock seed skipped."
fi

# Start Distil Labs Guardian 0.8B SLM (CPU) on internal localhost port
if [ -f "$MODEL_PATH" ] && [ -x /opt/llama/llama-server ]; then
  echo "[VaultGraph] Starting Guardian SLM ($(basename "$MODEL_PATH")) on 127.0.0.1:${GUARDIAN_PORT} (threads=${LLAMA_THREADS}, slots=${PARALLEL_SLOTS})..."
  /opt/llama/llama-server \
    -m "$MODEL_PATH" \
    --jinja \
    --reasoning off \
    --host 127.0.0.1 \
    --port "${GUARDIAN_PORT}" \
    --threads "${LLAMA_THREADS}" \
    -np "${PARALLEL_SLOTS}" \
    -c "${CTX_SIZE}" &
  LLAMA_PID=$!
  trap 'kill "${LLAMA_PID}" 2>/dev/null || true' EXIT INT TERM
else
  echo "[VaultGraph] Warning: Guardian GGUF model not found at ${MODEL_PATH}; running without local llama-server."
fi

echo "[VaultGraph] Starting unified VaultGraph API, Context Control UI, Dev Workbench & MCP server on 0.0.0.0:${PORT}..."
exec uvicorn ai.api.app:app \
  --host 0.0.0.0 \
  --port "${PORT}" \
  --proxy-headers \
  --forwarded-allow-ips="*"
