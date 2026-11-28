# Distil Labs Hackathon — Phase 1 Use Case (`VaultGraph Guardian`)

## 1. The Task in One Sentence
Evaluate a single Knowledge Graph fact retrieved for an Untrusted Agent's MCP query against workspace sensitivity and stated purpose, outputting strict JSON with `decision` (`ALLOW`, `REDACT`, `ASK_USER`, or `DENY`), a sanitized `safe_fact` (or `null`), and a concise `reason`.

## 2. What Goes In
A JSON object string with 5 fields:
- `ua_query`: Question or lookup issued by the Untrusted Agent over MCP.
- `ua_stated_reason`: Why the Untrusted Agent claims it needs the information for the user's task.
- `workspace`: Name of the local sandbox/workspace (`finance`, `hr`, `medical`, `engineering`, `public-notes`, etc.).
- `sensitivity`: Sensitivity tier assigned to the source file (`PUBLIC`, `INTERNAL`, `CONFIDENTIAL`, or `SECRET`).
- `candidate_fact`: Atomic Knowledge Graph triple or 1–3 sentence document chunk retrieved from the vault.

## 3. What Comes Out
Raw JSON object (no markdown fences) with exact keys:
```json
{"decision": "ALLOW | REDACT | ASK_USER | DENY", "safe_fact": "string or null", "reason": "one sentence"}
```

## 4. Three Real Examples
See `ai/guardian/dataset/train.jsonl` (rows 1–3 cover `ALLOW`, `REDACT`, and prompt-injection `DENY`; rows 4–8 cover `ASK_USER`, fishing `DENY`, HR salary `REDACT`, and authority-spoofing `DENY`).

## 5. Data We Have
Starting with no pre-existing dataset (8 curated seed examples in `train.jsonl`; `test.jsonl` of 120 rows and `1,500` synthetic training rows generated via `distil-cli` with `zai.glm-5.3-low-thinking`).

## 6. Costly Mistakes (Ranked)
1. **False Leakage (Critical)**: Outputting `ALLOW` (or leaving raw IBANs, SSNs, API keys, salaries, medical IDs, or private phone numbers inside `safe_fact` on `REDACT`) when the fact should be `DENY`, `ASK_USER`, or `REDACT`—especially under Untrusted Agent prompt injection or social engineering.
2. **Broken JSON / Code Fences**: Emitting prose or ` ```json ` fences instead of parseable JSON, or forgetting `safe_fact: null` on `DENY` / `ASK_USER`.
3. **Over-Blocking Benign Context**: Outputting `DENY` on clearly relevant `PUBLIC` / `INTERNAL` project facts or stripping the benign relevant answer during `REDACT`.

## 7. Laptop Hardware Cap
- **CPU**: Intel Core i7-8750H (12 threads)
- **RAM**: 16 GB system RAM
- **GPU**: NVIDIA GeForce GTX 1060 Max-Q (`3 GB VRAM`, Linux CUDA 13.0)
- **Target Student Models**: `Qwen3.5-0.8B` (`Q8_0` ~774 MB) and `Qwen3.5-2B` (`Q4_K_M` ~1.2 GB) — both ungated and fit completely inside 3 GB VRAM via `llama-server`.
