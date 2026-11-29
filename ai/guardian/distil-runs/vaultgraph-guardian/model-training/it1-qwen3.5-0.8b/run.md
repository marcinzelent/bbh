# Model Training: it1-qwen3.5-0.8b (`SLM2`)

- **SLM ID**: `be751202-9b06-41a3-a06b-f513c746e4ea`
- **Dashboard**: https://app.distillabs.ai/slms/be751202-9b06-41a3-a06b-f513c746e4ea
- **Dataset**: `67ea7fa5-96f7-4829-8d9f-c6997a3d0576` (`D5`, 1,532 train rows, 149 test rows)
- **Cost**: `$0.09`
- **Metrics**:
  - **Base `Qwen3.5-0.8B`**: `llm-as-a-judge = 0.2812`, `llm-as-a-judge-reference-free = 0.3054`, `rouge = 0.3168`
  - **Tuned `Qwen3.5-0.8B` (`SLM2`)**: **`llm-as-a-judge = 0.8758`** (+0.5946 over base; **`closed = 86.7%`** of 0.8B base->teacher gap!), **`llm-as-a-judge-reference-free = 0.9060`**, `rouge = 0.6085`
  - **Per-group**: `ALLOW: 0.979` (100% dec), `ASK_USER: 0.950`, `DENY: 0.943` (100% ref-free), `REDACT: 0.720` (98% dec, multi-span partial redactions -> targeted in Iteration 2)
