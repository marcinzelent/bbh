#!/usr/bin/env bash
# Serve the distilled VaultGraph Guardian GGUF locally on port 8080 (100% offline).
# Usage:
#   bash ai/guardian/tools/serve_local.sh          # serves champion 0.8B Q8_0 (775 MB, fastest)
#   bash ai/guardian/tools/serve_local.sh 2b       # serves 2B Q4_K_M (1.20 GB)

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
LLAMA_BIN_DIR="$REPO_ROOT/llama.cpp-bin/llama-b11669"
SIZE="${1:-0.8b}"
PORT="${PORT:-8080}"

if [ "$SIZE" = "2b" ]; then
  MODEL_PATH="$REPO_ROOT/ai/guardian/models/guardian-2b-q4_k_m.gguf"
else
  MODEL_PATH="$REPO_ROOT/ai/guardian/models/guardian-0.8b-q8_0.gguf"
fi

if [ ! -f "$MODEL_PATH" ]; then
  echo "Error: GGUF model not found at $MODEL_PATH" >&2
  exit 1
fi

echo "Starting VaultGraph Guardian ($SIZE) on http://127.0.0.1:$PORT ..."
exec env LD_LIBRARY_PATH="$LLAMA_BIN_DIR" "$LLAMA_BIN_DIR/llama-server" \
  -m "$MODEL_PATH" \
  --jinja \
  --reasoning off \
  --host 127.0.0.1 \
  --port "$PORT" \
  -ngl 99 \
  -np 1 \
  -c 2048
