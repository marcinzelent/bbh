# Test-Split Smoke Run 1

- **Parent Dataset**: `51f3ef54-e08c-4ef2-a00e-c2c72f4cec74` (`D0`)
- **Smoke Dataset ID**: `f3bf6a2e-da63-4649-b6bf-3299fd74582c`
- **Dashboard**: https://app.distillabs.ai/datasets/f3bf6a2e-da63-4649-b6bf-3299fd74582c
- **Target**: `test_generation_target: 32` -> generated **35** rows (`35/36` accepted by LLM validator)
- **Cost**: `$0.10` (`$0.09272`)
- **Audit result**:
  - Schema & JSON validity: **35/35 (100%)** valid user JSON & assistant JSON, 0 markdown fences, 0 null/non-null violations.
  - Decision distribution: `REDACT: 14`, `ALLOW: 11`, `DENY: 8`, `ASK_USER: 2`.
  - Adjustment before `full-1`: Added second `ASK_USER` slice in `eval_slice` (equal `[2,2,2,2,2,2,2,2,2]` weights across 9 slices -> ~22% `ALLOW`, ~22% `REDACT`, ~22% `ASK_USER`, ~33% `DENY`) and broadened entity examples in `synthetic_data_generation_instructions` so anchor names (`Atlas`, `Net-30`) aren't repeated.
