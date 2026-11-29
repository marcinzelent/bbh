#!/usr/bin/env bash
set -euo pipefail

PORT="${PORT:-8080}"
GUARDIAN_PORT="${GUARDIAN_PORT:-8081}"
MODEL_PATH="${GUARDIAN_MODEL_PATH:-/srv/vaultgraph/ai/guardian/models/guardian-0.8b-q8_0.gguf}"
LLAMA_THREADS="${LLAMA_THREADS:-4}"
PARALLEL_SLOTS="${PARALLEL_SLOTS:-2}"
CTX_SIZE="${CTX_SIZE:-4096}"

mkdir -p "${VAULTGRAPH_VAULT_ROOT:-/srv/vaultgraph/data/vault}" "${VAULTGRAPH_CHDB_PATH:-/srv/vaultgraph/data/chdb}"

# Seed the 25-file corporate mock dataset directly into the encrypted SQLite DB on cold start
if [ "${VAULTGRAPH_SEED_MOCK:-true}" = "true" ] && [ ! -f "${VAULTGRAPH_DB_PATH:-/srv/vaultgraph/data/vaultgraph.db}" ]; then
  echo "[VaultGraph] Seeding corporate mock dataset into ${VAULTGRAPH_DB_PATH:-/srv/vaultgraph/data/vaultgraph.db}..."
  python3 - <<'PY' || echo "[VaultGraph] Warning: mock seed skipped."
import json, os, shutil
from pathlib import Path
from ai.kg.store import KnowledgeGraphStore, default_storage_path

mock_dir = Path("/srv/vaultgraph/data/mock_company")
manifest_path = mock_dir / "manifest.json"
if not manifest_path.is_file():
    from data.mock_company.generate_mock_data import generate_all
    generate_all(mock_dir)

manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
vault_root = Path(os.getenv("VAULTGRAPH_VAULT_ROOT", "/srv/vaultgraph/data/vault")).resolve()
vault_root.mkdir(parents=True, exist_ok=True)
store = KnowledgeGraphStore(storage_path=default_storage_path(), allowed_vault_root=vault_root)

for idx, item in enumerate(manifest.get("files", []), start=1):
    src = mock_dir / item["path"]
    if not src.is_file():
        continue
    file_id = f"f_mock_{idx:02d}"
    dest = vault_root / f"{file_id}_{item['filename']}"
    if not dest.is_file():
        shutil.copyfile(src, dest)
    store.ensure_workspace(
        workspace_id=item["workspace_id"],
        default_sensitivity=item["recommended_sensitivity"],
        mcp_enabled=True,
        description=f"{item['client']} ({item['workspace_id']})",
    )
    store.ingest_file(
        file_id=file_id,
        workspace_id=item["workspace_id"],
        filename=item["filename"],
        file_path=dest,
        sensitivity=item["recommended_sensitivity"],
    )
print(f"[VaultGraph] Seeded {len(store.files)} files across {len(store.workspaces)} workspaces ({len(store.nodes)} nodes, {len(store.edges)} edges).")
store.close()
PY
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
