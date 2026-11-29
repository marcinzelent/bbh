#!/usr/bin/env bash
# End-to-end Distil Labs LoRA adapter -> merged HF -> f16 GGUF -> quantized GGUF
# Usage: bash ai/guardian/tools/export_gguf.sh <slm-dir> <output-gguf-path> [quant_type]
# Example: bash ai/guardian/tools/export_gguf.sh ai/guardian/models/slm-2b ai/guardian/models/guardian-2b-q4_k_m.gguf Q4_K_M

set -euo pipefail

if [ $# -lt 2 ]; then
  echo "Usage: $0 <downloaded-slm-dir> <output-gguf-path> [Q4_K_M|Q8_0]"
  exit 1
fi

SLM_DIR="$1"
OUT_GGUF="$2"
QUANT="${3:-Q4_K_M}"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
VENV_PY="$REPO_ROOT/.venv/bin/python"
LLAMA_BIN_DIR="$REPO_ROOT/llama.cpp-bin/llama-b11669"
export HF_HUB_OFFLINE=1
export TRANSFORMERS_OFFLINE=1

if [ -f "$SLM_DIR/model.tar" ] && [ ! -d "$SLM_DIR/model-adapter" ]; then
  echo "[1/4] Extracting $SLM_DIR/model.tar..."
  tar -xf "$SLM_DIR/model.tar" -C "$SLM_DIR"
fi

MERGED_DIR="${SLM_DIR}-merged"
F16_GGUF="${OUT_GGUF%.gguf}-f16.gguf"

echo "[2/4] Merging LoRA adapter into base checkpoint ($MERGED_DIR)..."
"$VENV_PY" "$REPO_ROOT/ai/guardian/tools/merge.py" "$SLM_DIR" "$MERGED_DIR"

echo "[3/4] Converting merged model to f16 GGUF ($F16_GGUF)..."
"$VENV_PY" "$REPO_ROOT/llama.cpp-src/convert_hf_to_gguf.py" "$MERGED_DIR" --outfile "$F16_GGUF" --outtype f16

echo "[4/4] Quantizing GGUF with $QUANT ($OUT_GGUF)..."
LD_LIBRARY_PATH="$LLAMA_BIN_DIR" "$LLAMA_BIN_DIR/llama-quantize" "$F16_GGUF" "$OUT_GGUF" "$QUANT"

echo "Cleaning up intermediate f16 GGUF and merged HF weights..."
rm -rf "$MERGED_DIR" "$F16_GGUF"

ls -lh "$OUT_GGUF"
echo "Done! Serve locally with:"
echo "  LD_LIBRARY_PATH=$LLAMA_BIN_DIR $LLAMA_BIN_DIR/llama-server -m $OUT_GGUF --jinja --port 8080 --chat-template-kwargs '{\"enable_thinking\": false}'"
