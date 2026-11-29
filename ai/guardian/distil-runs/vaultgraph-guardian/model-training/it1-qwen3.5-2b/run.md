# Model Training: it1-qwen3.5-2b (`SLM1`)

- **SLM ID**: `88306ead-c7d8-4269-bccf-2e6d72a5f558`
- **Dashboard**: https://app.distillabs.ai/slms/88306ead-c7d8-4269-bccf-2e6d72a5f558
- **Dataset**: `67ea7fa5-96f7-4829-8d9f-c6997a3d0576` (`D5`, 1,532 train rows, 149 test rows)
- **Cost**: `$0.21`
- **Metrics**:
  - **Base `Qwen3.5-2B`**: `llm-as-a-judge = 0.4235`, `llm-as-a-judge-reference-free = 0.4510`, `rouge = 0.3885`
  - **Tuned `Qwen3.5-2B` (`SLM1`)**: **`llm-as-a-judge = 0.9262`** (+0.5027 over base; **`closed = 92.4%`** of base->teacher gap!), **`llm-as-a-judge-reference-free = 0.9463`**, `rouge = 0.6082`
  - **Per-group**: `ALLOW: 1.000`, `ASK_USER: 0.975`, `DENY: 0.943`, `REDACT: 0.840` (`0.980` exact decision match, 5 multi-span MRN/address/IBAN partial redactions -> targeted in Iteration 2)
- **Scores** (`llm-as-a-judge`): base 0.4235 → tuned **0.9262** (free 0.9463, rouge 0.6082); ALLOW 1.000 · ASK_USER 0.975 · DENY 0.943 · REDACT 0.840; 4 leaks; strict JSON 149/149
