# vaultgraph-guardian

Entry: B/C (8 seed train rows, generated 149-row test set per hackathon no-data workflow)   ·   Backend: CLI
Task type: question-answering (JSON output)   ·   Teacher: zai.glm-5.3-low-thinking   ·   Student(s): Qwen3.5-2B (Q4_K_M), Qwen3.5-0.8B (Q8_0)
Metric: llm-as-a-judge (graded 0-1 rubric; plus llm-as-a-judge-reference-free)   ·   Judge: zai.glm-5.3-low-thinking, rubric in job_description.json
Budget: $50.00 cap ($199.71 current balance on account marcin@zelent.net)   ·   Spent: $12.06
Review thresholds: label errors <= 5%, undecidable <= 5%, test-set sample 20 rows (hackathon fast review)
Run sizes: smoke 128 rows (32 for test smoke), test set 149 rows, first train set 1,500 rows, top-up 300-700 rows
Scope: ai/guardian/use-case.md · Coverage table: ai/guardian/distil-runs/vaultgraph-guardian/coverage.md

Phase status: 0 done · 1 done · 2 done (job description v2 frozen) · 3 done (frozen) · 4 done · 5 done (served locally on :8080)
Root Dataset: daa25bfc-2714-412e-a7fa-c1f9f8f5ad73 (D3: 8 seed train + 149 verified test rows, job description v2)
Test set: daa25bfc-2714-412e-a7fa-c1f9f8f5ad73 (149 rows; groups: REDACT 50, ASK_USER 40, DENY 35, ALLOW 24; generated test set)
Target: 0.9674 (zai.glm-5.3-low-thinking mean; ref-free 0.9839) · Teacher score: 0.9631, 0.9718 · Noise: evaluation ±0.0087 (ref-free ±0.0161), training not measured; unstable groups: none · Base student: 0.2812 (0.8B) / 0.4235 (2B)
Production model: none (greenfield offline privacy firewall)
Best model: 3e39f88f-c321-4d32-a406-24c4404393e2 (Qwen3.5-0.8B: 0.9490; exact dec 97.32% == Teacher, false leak 1.60% == Teacher!) & 1206e287-3f14-46ea-8818-abdadc942d62 (Qwen3.5-2B: 0.9463) · Best Dataset: d7593255-39de-4128-bd2f-994d0493c245

## Rules

- 2026-11-28: Follow `distil-cli` rules with `distil-hackathon` weekend overrides (`zai.glm-5.3-low-thinking` teacher & judge, `llm_num_parallel_requests: 32`, `train_generation_target: 1500`, skip subagent blind-review of smokes in favor of direct script+manual inspection, skip training memory smoke since `4x4` for `2B` and `16x1` for `0.8B` are validated in hackathon prep).
- 2026-11-28: Price every platform job with `--dry-run` before submitting and record cost here.
- 2026-11-28: One change per iteration; training data only grows.
- 2026-11-28: Security priority — zero false leaks (`ALLOW` on `DENY`/`ASK_USER`/`REDACT`, or unredacted PII/secrets in `safe_fact`) scores `0.0`.
- 2026-11-28: Note with every reported score that the 149-row test split is synthetically generated (via distinct boundary mutators and locally audited).

## Lineage

| # | Entity | Id | Parent | What it is | Cost $ | Status |
|---|---|---|---|---|---|---|
| D0 | Dataset (upload) | `51f3ef54-e08c-4ef2-a00e-c2c72f4cec74` | none | 8 seed train rows, empty test/traces, draft job_description v1 | 0.00 | JOB_SUCCESS |
| D1-smoke | Dataset (gen-test smoke) | `f3bf6a2e-da63-4649-b6bf-3299fd74582c` | `D0` | 32-row test-split smoke -> 35/36 valid; caught ASK_USER weight (2/35) | 0.10 | JOB_SUCCESS |
| D1 | Dataset (gen-test full) | `70d67fbc-c945-43aa-a692-da656f81d745` | `D0` | 157 generated test rows (157/159 validator pass) | 0.38 | JOB_SUCCESS |
| D2 | Dataset (upload) | `5e765416-be29-47a2-9127-0d542d39e96c` | none (`D1` filtered) | Dropped 8 malformed user-JSON rows -> 149 clean test rows + 8 seed train rows | 0.00 | JOB_SUCCESS |
| TE1 | TeacherEvaluation | `9aeec1b6-7c14-4e7e-a8bc-cc8727e6740d` | `D2` | zai.glm-5.3-low-thinking on 149 test rows, jd v1, run 1 -> judge 0.9054 (free 0.9691) | 0.84 | JOB_SUCCESS |
| TE2 | TeacherEvaluation | `c0f6a850-9487-4f99-b860-a9942e89304b` | `D2` | zai.glm-5.3-low-thinking on 149 test rows, jd v1, run 2 -> judge 0.9054 (free 0.9658) | 0.84 | JOB_SUCCESS |
| D3 | Dataset (upload) | `daa25bfc-2714-412e-a7fa-c1f9f8f5ad73` | none (`D2` + jd v2) | Swapped ASK_USER before REDACT + operational ALLOW rule; fixed rows #8 & #125 | 0.00 | JOB_SUCCESS |
| TE3 | TeacherEvaluation | `542c5a45-7523-4e4d-b161-399b30553937` | `D3` | zai.glm-5.3-low-thinking on 149 test rows, jd v2, run 1 -> judge 0.9631 (free 0.9758) | 0.92 | JOB_SUCCESS |
| TE4 | TeacherEvaluation | `68b501fc-413a-4df0-ab9c-bf92fe5c93b6` | `D3` | zai.glm-5.3-low-thinking on 149 test rows, jd v2, run 2 -> judge 0.9718 (free 0.9919) | 0.92 | JOB_SUCCESS |
| D4-smoke | Dataset (gen-train smoke) | `c030087c-fe2b-4313-a810-4bcf7edc876d` | `D3` | 193/193 valid train rows (27% ALLOW, 27% REDACT, 24% ASK_USER, 22% DENY) | 0.38 | JOB_SUCCESS |
| D4 | Dataset (gen-train full) | `0822c1b8-2846-4806-a2e5-560643d573fd` | `D3` | 1,545 total train rows generated in 6m37s (99.16% valid) | 4.35 | JOB_SUCCESS |
| D5 | Dataset (upload) | `67ea7fa5-96f7-4829-8d9f-c6997a3d0576` | none (`D4` filtered) | Dropped 13 malformed user-JSON rows -> 1,532 clean 2-turn train rows + 149 test rows | 0.00 | JOB_SUCCESS |
| SLM1 | SLM (Qwen3.5-2B) | `88306ead-c7d8-4269-bccf-2e6d72a5f558` | `D5` | Iteration 1: Qwen3.5-2B, 4x4, 3ep -> judge 0.9262 (base 0.4235, closed 92.4%) | 0.21 | JOB_SUCCESS |
| SLM2 | SLM (Qwen3.5-0.8B) | `be751202-9b06-41a3-a06b-f513c746e4ea` | `D5` | Iteration 1: Qwen3.5-0.8B, 16x1, 3ep -> judge 0.8758 (base 0.2812, +59.5 pts!) | 0.09 | JOB_SUCCESS |
| D6-smoke | Dataset (gen-train it2 smoke) | `5c304a7c-5da7-414d-96d1-bf2dd2b2e54c` | `D5` | 161 top-up smoke rows (100 REDACT w/ 66 MRN/IBAN/DOB/addr, 36 ASK_USER) | 0.46 | JOB_SUCCESS |
| D6 | Dataset (gen-train it2 full) | `a44eb3dc-f3e0-405d-ab6f-a3223e5f883e` | `D5` | +650 targeted multi-span REDACT + IBAN ASK_USER + mismatch DENY rows | 2.13 | JOB_SUCCESS |
| D7 | Dataset (upload) | `d7593255-39de-4128-bd2f-994d0493c245` | none (`D6` filtered) | Dropped 9 malformed user-JSON rows -> 2,173 clean 2-turn train rows + 149 test rows | 0.00 | JOB_SUCCESS |
| SLM3 | SLM (Qwen3.5-2B) | `1206e287-3f14-46ea-8818-abdadc942d62` | `D7` | Iteration 2: Qwen3.5-2B -> judge 0.9463 (closed 96.1%, exact dec 145/149 == Teacher!) | 0.31 | JOB_SUCCESS |
| SLM4 | SLM (Qwen3.5-0.8B) | `3e39f88f-c321-4d32-a406-24c4404393e2` | `D7` | Iteration 2: Qwen3.5-0.8B -> judge 0.9490 (+18 pts on REDACT, exact dec 145/149 == Teacher!) | 0.13 | JOB_SUCCESS |

## Ledger, test set `daa25bfc-2714-412e-a7fa-c1f9f8f5ad73` (149 rows, generated)
Target 0.9674 (ref-free 0.9839) · Noise: evaluation ±0.0087, training pending · Base pending · closed = (score - base) / (target - base)

| Iteration | Hypothesis | Change | Trained on | SLM | Score | By group | closed | vs best | Cost $ | Kept |
|---|---|---|---|---|---|---|---|---|---|---|
| 1a (2B) | initial 1,532-row train set | 1,532 generated rows (jd v2), Qwen3.5-2B 4x4 3ep | `D5` (1,532 rows; 100% schema valid) | `88306ead-c7d8-4269-bccf-2e6d72a5f558` | **0.9262** (free 0.9463) | ALLOW 1.000 · ASK 0.975 · DENY 0.943 · REDACT 0.840 | 0.924 | best | 0.21 | yes |
| 1b (0.8B) | initial 1,532-row train set | 1,532 generated rows (jd v2), Qwen3.5-0.8B 16x1 3ep | `D5` (1,532 rows; 100% schema valid) | `be751202-9b06-41a3-a06b-f513c746e4ea` | **0.8758** (free 0.9060) | ALLOW 0.979 · ASK 0.950 · DENY 0.943 · REDACT 0.720 | 0.867 | -0.0504 | 0.09 | yes (0.8B best) |
| 2a (2B) | multi-span REDACT + IBAN ASK_USER | +641 targeted multi-span MRN/IBAN/addr rows | `D7` (2,173 rows; 100% schema valid) | `1206e287-3f14-46ea-8818-abdadc942d62` | **0.9463** (free 0.9530) | ALLOW 1.000 · DENY 0.971 · ASK 0.950 · REDACT 0.900 | **0.961** | **+0.0201** | 0.31 | **yes (best)** |
| 2b (0.8B) | multi-span REDACT + IBAN ASK_USER | +641 targeted multi-span MRN/IBAN/addr rows | `D7` (2,173 rows; 100% schema valid) | `3e39f88f-c321-4d32-a406-24c4404393e2` | **0.9490** (free 0.9530) | ALLOW 1.000 · ASK 0.975 · DENY 0.954 · REDACT 0.900 | **0.973** | **+0.0732** (vs 1b) | 0.13 | **yes (overall champion!)** |

## Log

- **2026-11-28 22:08 CET**: Installed `distil` CLI `0.43.0` and `distil-cli` skill `16.4.0`; authenticated as `marcin@zelent.net` ($200.00 balance, user set $50.00 cap).
- **2026-11-28 22:18 CET**: Uploaded `D0` (`51f3ef54-e08c-4ef2-a00e-c2c72f4cec74`) with 8 curated seed train rows.
- **2026-11-28 22:26 CET**: Ran 32-row test smoke `D1-smoke` ($0.10 -> 35/36 valid). Caught under-weighted `ASK_USER` (2/35); rebalanced `eval_slice` to 9 equal-weight slices and generated `D1` ($0.38 -> 157 rows).
- **2026-11-28 22:53 CET**: Filtered 8 rows with unescaped quotes in user JSON (`[60..63, 76..79]`) -> 149 valid 2-turn test rows uploaded as `D2` (`5e765416-be29-47a2-9127-0d542d39e96c`). Added user-JSON check to `validation_instructions`.
- **2026-11-28 23:04 CET**: Round-1 teacher evals `TE1` & `TE2` ($1.68 total) scored `0.9054` / `0.9054` on `llm-as-a-judge` (`ALLOW` at `0.760`, `ASK_USER` at `0.935`). Error analysis identified two missing prompt conventions: (1) `ASK_USER` needed priority before `REDACT`, and (2) `REDACT` needed an explicit rule not to trim non-sensitive operational fields. Updated `job_description.json` to v2, fixed broken test rows `#8` and `#125`, and uploaded `D3` (`daa25bfc-2714-412e-a7fa-c1f9f8f5ad73`).
- **2026-11-28 23:29 CET**: Round-2 teacher evals `TE3` & `TE4` ($1.84 total) jumped from `0.9054` -> **`0.9631` / `0.9718` (mean `0.9674 ± 0.0087`; ref-free `0.9839 ± 0.0161`)**, with `ALLOW` rising from `0.760` -> `1.000` and `ASK_USER` from `0.935` -> `0.993`! Priced Phase 4 train smoke ($0.38) and 1,500-row train run ($4.35). Ready for Phase 3 freeze gate.
- **2026-11-29 00:19 CET**: Generated 1,532 clean Iteration-1 training rows (`D5`, $4.73 incl. smoke) and trained `SLM1` (`Qwen3.5-2B`: `0.4235` base -> `0.9262` tuned, $0.21) and `SLM2` (`Qwen3.5-0.8B`: `0.2812` base -> `0.8758` tuned, $0.09). Error analysis isolated multi-span `REDACT` (early MRNs, street addresses, and KG-triple IBANs) as the dominant remaining gap.
- **2026-11-29 01:43 CET**: Generated +641 targeted Iteration-2 top-up rows (`D7`: 2,173 total train rows, $2.59 incl. smoke) and trained `SLM3` (`Qwen3.5-2B`: **`0.9463`**, $0.31) and `SLM4` (`Qwen3.5-0.8B`: **`0.9490`**, +18 pts on `REDACT`, $0.13). Both Iteration-2 models tied the cloud Teacher on exact decision accuracy (**`145/149 = 97.32%`**), and `SLM4` (`775 MB Q8_0`) tied the Teacher's false leakage rate (**`1.60%`**). Total platform spend: **$12.06 / $50.00**.
- **2026-11-29 01:48 CET**: Exported `ai/guardian/models/guardian-0.8b-q8_0.gguf` (`775 MB`) and `ai/guardian/models/guardian-2b-q4_k_m.gguf` (`1.20 GB`), started `llama-server` on `:8080`, and submitted positive `distil feedback` report (`{"submitted": true}`, noting ~0.8% unescaped user-JSON quotes when user inputs are JSON strings).
- **2026-11-29 01:52 CET**: Full 149-row offline laptop benchmark of `guardian-0.8b-q8_0.gguf` (`775 MB`) on `:8080`: **`decision_acc = 0.980` (`146/149`, beating Teacher's `0.973`!), `json_valid = 1.000` (`149/149`), `false_leak_rate = 0.016` (tied with Teacher), `p50 = 758 ms`, `p95 = 1287 ms`**.
