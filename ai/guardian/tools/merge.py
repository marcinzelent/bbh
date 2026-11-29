"""Merge a Distil Labs LoRA adapter into its base model so llama.cpp can convert it to GGUF.

Adapted from https://github.com/distil-labs/hackathon/blob/main/examples/tools/merge.py
Usage: .venv/bin/python ai/guardian/tools/merge.py <model-dir> <out-dir>

The merged model is the Guardian policy enforcement point, so every input is treated as untrusted:
  - the base model comes from a local allowlist pinned to an exact revision (the adapter's
    `base_model_name_or_path` is only checked against it, never used to pick a model);
  - weights must be safetensors; pickle-based checkpoints (`.bin`, `.pt`, `.pth`, `.ckpt`, `.pkl`) are rejected;
  - nothing is downloaded (`local_files_only=True`), so the approved snapshot must already be in the HF cache;
  - the chat template written next to the merged model must match an approved SHA-256 digest.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import torch
from huggingface_hub import hf_hub_download
from peft import PeftModel
from transformers import AutoConfig, AutoModelForCausalLM, AutoModelForImageTextToText, AutoTokenizer

# base model id -> pinned Hugging Face commit and the architecture the Guardian adapters were trained on
APPROVED_BASES: dict[str, dict[str, str]] = {
    "Qwen/Qwen3.5-0.8B": {
        "revision": "2fc06364715b967f1860aea9cf38778875588b17",
        "architecture": "Qwen3_5ForConditionalGeneration",
    },
    "Qwen/Qwen3.5-2B": {
        "revision": "15852e8c16360a2fea060d615a32b45270f8a8fc",
        "architecture": "Qwen3_5ForConditionalGeneration",
    },
}

# SHA-256 of chat templates allowed to ship with a Guardian model (stock Qwen3.5 template)
APPROVED_CHAT_TEMPLATE_SHA256 = frozenset(
    {"273d8e0e683b885071fb17e08d71e5f2a5ddfb5309756181681de4f5a1822d80"}
)

PICKLE_SUFFIXES = (".bin", ".pt", ".pth", ".ckpt", ".pkl", ".pickle")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _reject_pickle_weights(directory: Path) -> None:
    unsafe = sorted(p.name for p in directory.rglob("*") if p.is_file() and p.suffix.lower() in PICKLE_SUFFIXES)
    if unsafe:
        raise SystemExit(f"Refusing pickle-based checkpoint files in {directory}: {', '.join(unsafe)}")
    if not (directory / "adapter_model.safetensors").is_file():
        raise SystemExit(f"Missing {directory / 'adapter_model.safetensors'}; only safetensors adapters are accepted.")


def _approved_template(base_name: str, revision: str) -> str:
    path = Path(hf_hub_download(base_name, "chat_template.jinja", revision=revision, local_files_only=True))
    text = path.read_text(encoding="utf-8")
    if _sha256(text.encode("utf-8")) not in APPROVED_CHAT_TEMPLATE_SHA256:
        raise SystemExit(f"Base model chat template for {base_name}@{revision} does not match an approved digest.")
    return text


def _check_adapter_template(adapter: Path) -> None:
    candidates: list[tuple[str, str]] = []
    tpl_file = adapter / "chat_template.jinja"
    if tpl_file.exists():
        candidates.append((str(tpl_file), tpl_file.read_text(encoding="utf-8")))
    tok_cfg = adapter / "tokenizer_config.json"
    if tok_cfg.exists():
        embedded = json.loads(tok_cfg.read_text(encoding="utf-8")).get("chat_template")
        if isinstance(embedded, str):
            candidates.append((f"{tok_cfg}:chat_template", embedded))
        elif embedded is not None:
            raise SystemExit(f"Unsupported non-string chat_template in {tok_cfg}.")
    for where, text in candidates:
        if _sha256(text.encode("utf-8")) not in APPROVED_CHAT_TEMPLATE_SHA256:
            raise SystemExit(f"Unapproved chat template in {where}; refusing to export a Guardian model with it.")


def main() -> None:
    if len(sys.argv) != 3:
        raise SystemExit("Usage: python merge.py <downloaded-model-dir> <merged-output-dir>")

    model_dir, out = Path(sys.argv[1]), Path(sys.argv[2])
    adapter = model_dir / "model-adapter"
    _reject_pickle_weights(adapter)

    claimed_base = json.loads((adapter / "adapter_config.json").read_text(encoding="utf-8")).get(
        "base_model_name_or_path"
    )
    approved = APPROVED_BASES.get(str(claimed_base))
    if approved is None:
        raise SystemExit(
            f"Adapter base {claimed_base!r} is not an approved Guardian base ({', '.join(sorted(APPROVED_BASES))})."
        )
    base_name, revision = str(claimed_base), approved["revision"]

    config = AutoConfig.from_pretrained(base_name, revision=revision, local_files_only=True)
    arch = (config.architectures or [""])[0]
    if arch != approved["architecture"]:
        raise SystemExit(f"Base {base_name}@{revision} has architecture {arch!r}, expected {approved['architecture']!r}.")
    print(f"Base model: {base_name}@{revision} ({arch})")

    _check_adapter_template(adapter)
    template = _approved_template(base_name, revision)

    # Qwen3.5 checkpoints use Qwen3_5ForConditionalGeneration; match trained class.
    loader = AutoModelForImageTextToText if arch.endswith("ForConditionalGeneration") else AutoModelForCausalLM
    base = loader.from_pretrained(
        base_name,
        revision=revision,
        dtype=torch.bfloat16,
        local_files_only=True,
        use_safetensors=True,
    )
    merged = PeftModel.from_pretrained(base, adapter).merge_and_unload()
    merged.save_pretrained(out, safe_serialization=True)

    if (adapter / "tokenizer_config.json").exists():
        tok = AutoTokenizer.from_pretrained(adapter, local_files_only=True)
    else:
        tok = AutoTokenizer.from_pretrained(base_name, revision=revision, local_files_only=True)
    # Always ship the approved template, whatever the tokenizer files carried
    tok.chat_template = template
    tok.save_pretrained(out)
    (out / "chat_template.jinja").write_text(template, encoding="utf-8")
    print(f"Merged model written to {out}")


if __name__ == "__main__":
    main()
