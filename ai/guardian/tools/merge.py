"""Merge a Distil Labs LoRA adapter into its base model so llama.cpp can convert it to GGUF.

Adapted from https://github.com/distil-labs/hackathon/blob/main/examples/tools/merge.py
Usage: .venv/bin/python ai/guardian/tools/merge.py <model-dir> <out-dir>
"""
import json
import shutil
import sys
from pathlib import Path

import torch
from peft import PeftModel
from transformers import AutoConfig, AutoModelForCausalLM, AutoModelForImageTextToText, AutoTokenizer


def main() -> None:
    if len(sys.argv) != 3:
        raise SystemExit("Usage: python merge.py <downloaded-model-dir> <merged-output-dir>")

    model_dir, out = Path(sys.argv[1]), Path(sys.argv[2])
    adapter = model_dir / "model-adapter"
    base_name = json.loads((adapter / "adapter_config.json").read_text())["base_model_name_or_path"]
    arch = AutoConfig.from_pretrained(base_name).architectures[0]
    print(f"Base model: {base_name} ({arch})")

    # Qwen3.5 checkpoints use Qwen3_5ForConditionalGeneration; match trained class.
    loader = AutoModelForImageTextToText if arch.endswith("ForConditionalGeneration") else AutoModelForCausalLM
    base = loader.from_pretrained(base_name, dtype=torch.bfloat16)
    merged = PeftModel.from_pretrained(base, adapter).merge_and_unload()
    merged.save_pretrained(out, safe_serialization=True)

    tok_src = adapter if (adapter / "tokenizer_config.json").exists() else base_name
    AutoTokenizer.from_pretrained(tok_src).save_pretrained(out)
    if (adapter / "chat_template.jinja").exists():
        shutil.copy(adapter / "chat_template.jinja", out / "chat_template.jinja")
    print(f"Merged model written to {out}")


if __name__ == "__main__":
    main()
