# Model Training: it2-qwen3.5-2b (`SLM3` — Champion 2B Model)

- **SLM ID**: `1206e287-3f14-46ea-8818-abdadc942d62`
- **Dashboard**: https://app.distillabs.ai/slms/1206e287-3f14-46ea-8818-abdadc942d62
- **Dataset**: `d7593255-39de-4128-bd2f-994d0493c245` (`D7`, 2,173 train rows, 149 test rows)
- **Cost**: `$0.31`
- **Metrics**:
  - **Base `Qwen3.5-2B`**: `llm-as-a-judge = 0.3899` (project base `0.4235`), `llm-as-a-judge-reference-free = 0.4161`, `rouge = 0.3898`
  - **Tuned `Qwen3.5-2B` (`SLM3`)**: **`llm-as-a-judge = 0.9463`** (+0.0201 over Iteration 1; **`closed = 96.1%`** of base->teacher gap!), **`llm-as-a-judge-reference-free = 0.9530`**, **`rouge = 0.6271`** (vs Teacher `0.6295`!)
  - **Exact Decision Accuracy**: **`145 / 149 = 97.32%` (TIED WITH CLOUD TEACHER `145 / 149 = 97.32%`!)**
  - **Per-group**:
    - `ALLOW`: **`1.000`** (`24/24`, tied with Teacher `1.000`)
    - `DENY`: **`0.971`** (`34/35`, **BEATS Teacher `0.949`**; `1.000` ref-free!)
    - `ASK_USER`: **`0.950`** (`38/40`)
    - `REDACT`: **`0.900`** (`49/50 = 98.0%` decision match, up +6.0 pts from `0.840` in Iteration 1!)
