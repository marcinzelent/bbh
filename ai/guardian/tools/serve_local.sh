#!/usr/bin/env bash
# Serve the distilled VaultGraph Guardian GGUF locally on port 8080 (100% offline).
# Usage:
#   bash ai/guardian/tools/serve_local.sh          # champion 0.8B Q8_0 (775 MB, fastest)
#   bash ai/guardian/tools/serve_local.sh 2b       # 2B Q4_K_M (1.20 GB)
#   bash ai/guardian/tools/serve_local.sh 0.8b-it1 # Iteration-1 0.8B Q8_0
#   bash ai/guardian/tools/serve_local.sh 2b-it1   # Iteration-1 2B Q4_K_M
#   bash ai/guardian/tools/serve_local.sh base     # Untrained Qwen3.5-2B base Q4_K_M

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
LLAMA_BIN_DIR="$REPO_ROOT/llama.cpp-bin/llama-b11669"
SIZE="${1:-0.8b}"
PORT="${PORT:-8080}"
# 2 parallel KV slots (2048 tokens/slot = 4096 total) prevents top_k=5 queue timeouts while staying <900 MB VRAM
PARALLEL_SLOTS="${PARALLEL_SLOTS:-2}"
CTX_SIZE="${CTX_SIZE:-4096}"

case "$SIZE" in
  2b)
    MODEL_PATH="$REPO_ROOT/ai/guardian/models/guardian-2b-q4_k_m.gguf"
    ;;
  2b-it1)
    MODEL_PATH="$REPO_ROOT/ai/guardian/models/guardian-2b-it1-q4_k_m.gguf"
    ;;
  0.8b-it1)
    MODEL_PATH="$REPO_ROOT/ai/guardian/models/guardian-0.8b-it1-q8_0.gguf"
    ;;
  base)
    MODEL_PATH="$REPO_ROOT/ai/guardian/models/qwen3.5-2b-base-q4_k_m.gguf"
    ;;
  *)
    MODEL_PATH="$REPO_ROOT/ai/guardian/models/guardian-0.8b-q8_0.gguf"
    ;;
esac

if [ ! -f "$MODEL_PATH" ]; then
  echo "Error: GGUF model not found at $MODEL_PATH" >&2
  exit 1
fi

echo "Starting VaultGraph Guardian ($SIZE -> $(basename "$MODEL_PATH"), slots=$PARALLEL_SLOTS) on http://127.0.0.1:$PORT ..."
exec env LD_LIBRARY_PATH="$LLAMA_BIN_DIR" "$LLAMA_BIN_DIR/llama-server" \
  -m "$MODEL_PATH" \
  --jinja \
  --reasoning off \
  --host 127.0.0.1 \
  --port "$PORT" \
  -ngl 99 \
  -np "$PARALLEL_SLOTS" \
  -c "$CTX_SIZE"
