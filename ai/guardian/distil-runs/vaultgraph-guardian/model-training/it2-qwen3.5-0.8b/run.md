# Model Training: it2-qwen3.5-0.8b (`SLM4` — Overall Champion!)

- **SLM ID**: `3e39f88f-c321-4d32-a406-24c4404393e2`
- **Dashboard**: https://app.distillabs.ai/slms/3e39f88f-c321-4d32-a406-24c4404393e2
- **Dataset**: `d7593255-39de-4128-bd2f-994d0493c245` (`D7`, 2,173 train rows, 149 test rows)
- **Cost**: `$0.13`
- **Metrics**:
  - **Base `Qwen3.5-0.8B`**: `llm-as-a-judge = 0.2685` (project 0.8B base `0.2812`), `llm-as-a-judge-reference-free = 0.3047`, `rouge = 0.3205`
  - **Tuned `Qwen3.5-0.8B` (`SLM4`)**: **`llm-as-a-judge = 0.9490`** (+0.0732 over Iteration 1, **+0.6805 over base**, **`closed = 97.3%`** of 0.8B base->teacher gap!), **`llm-as-a-judge-reference-free = 0.9530`**, `rouge = 0.6217`
  - **Exact Decision Accuracy**: **`145 / 149 = 97.32%` (TIED WITH CLOUD TEACHER `145 / 149 = 97.32%`!)**
  - **False Leakage Rate**: **`2 / 125 = 1.60%` (TIED WITH CLOUD TEACHER `2 / 125 = 1.60%`!)**
  - **Per-group**:
    - `ALLOW`: **`1.000`** (`24/24`)
    - `ASK_USER`: **`0.975`** (`39/40`)
    - `DENY`: **`0.954`** (**BEATS Teacher `0.949`**; `1.000` ref-free!)
    - `REDACT`: **`0.900`** (`49/50 = 98.0%` decision match, **up +18.0 pts** from `0.720` in Iteration 1!)
