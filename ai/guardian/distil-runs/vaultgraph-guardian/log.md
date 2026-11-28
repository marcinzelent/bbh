# vaultgraph-guardian

Entry: B/C (8 seed train rows, generated test set per hackathon no-data workflow)   ·   Backend: CLI
Task type: question-answering (JSON output)   ·   Teacher: zai.glm-5.3-low-thinking   ·   Student(s): Qwen3.5-2B (Q4_K_M), Qwen3.5-0.8B (Q8_0)
Metric: llm-as-a-judge (graded 0-1 rubric, plus llm-as-a-judge-reference-free check)   ·   Judge: zai.glm-5.3-low-thinking, rubric in job_description.json
Budget: $50.00 cap ($200.00 available on account marcin@zelent.net)   ·   Spent: $0.48
Review thresholds: label errors <= 5%, undecidable <= 5%, test-set sample 20 rows (hackathon fast review)
Run sizes: smoke 128 rows (32 for test smoke), test set 128 rows, first train set 1,500 rows, top-up 300-700 rows
Scope: ai/guardian/use-case.md · Coverage table: pending Phase 3

Phase status: 0 done · 1 done · 2 done (job description v1 agreed) · 3 in_progress · 4 - · 5 -
Root Dataset: 51f3ef54-e08c-4ef2-a00e-c2c72f4cec74 (agreed job description v1)
Test set: pending
Target: teacher score on zai.glm-5.3-low-thinking · Teacher score: pending · Noise: pending · Base student: pending
Production model: none (greenfield offline privacy firewall)
Best model: pending · Best Dataset: pending

## Rules

- 2026-11-28: Follow `distil-cli` rules with `distil-hackathon` weekend overrides (`zai.glm-5.3-low-thinking` teacher & judge, `llm_num_parallel_requests: 32`, `train_generation_target: 1500`, skip subagent blind-review of smokes in favor of direct inspection + team sample review, skip training memory smoke since `4x4` for `2B` and `16x1` for `0.8B` are validated in hackathon prep).
- 2026-11-28: Price every platform job with `--dry-run` before submitting and record cost here.
- 2026-11-28: One change per iteration; training data only grows.
- 2026-11-28: Security priority — zero false leaks (`ALLOW` on `DENY`/`ASK_USER`/`REDACT`, or unredacted PII/secrets in `safe_fact`) scores `0.0`.

## Lineage

| # | Entity | Id | Parent | What it is | Cost $ | Status |
|---|---|---|---|---|---|---|
| D0 | Dataset (upload) | `51f3ef54-e08c-4ef2-a00e-c2c72f4cec74` | none | 8 seed train rows, empty test/traces, agreed job_description v1 | 0.00 | JOB_SUCCESS |
| D1-smoke | Dataset (gen-test smoke) | `f3bf6a2e-da63-4649-b6bf-3299fd74582c` | `D0` | 32-row test-split smoke -> 35/36 valid; caught ASK_USER weight (2/35) | 0.10 | JOB_SUCCESS |

## Ledger

_(Populated once test set is frozen in Phase 3)_

## Log

- **2026-11-28 22:08 CET**: Installed `distil` CLI `0.43.0` (`~/.local/bin/distil`) and `distil-cli` skill `16.4.0` (`~/.agents/skills/distil-cli`).
- **2026-11-28 22:14 CET**: Validated Phase 1 scope (`ai/guardian/use-case.md`), `job_description.json` v1 (dual reference + reference-free compatible graded `<score>` rubric), `train.jsonl` (8 curated seed rows across all 4 decisions and 4 workspaces), `config.yaml` (`Qwen3.5-2B`, `4x4`, 2 epochs), `config_0.8b.yaml` (`Qwen3.5-0.8B`, `16x1`, 3 epochs), and `test_gen_config.yaml` (distinct edge-case mutators for 128-row test split generation). Awaiting `distil auth` to upload `D0` and run `--dry-run` pricing.
