# Train-Split Full Run 1 (`D4`)

- **Parent Dataset**: `daa25bfc-2714-412e-a7fa-c1f9f8f5ad73` (`D3`)
- **Dataset ID**: `0822c1b8-2846-4806-a2e5-560643d573fd`
- **Dashboard**: https://app.distillabs.ai/datasets/0822c1b8-2846-4806-a2e5-560643d573fd
- **Cost**: `$4.35` (`$4.34624`)
- **Generated**: `1,537` synthetic rows + `8` seed rows = `1,545` rows in 6m37s.
- **Local filter (`make-rows.md` Step 6)**:
  - Dropped `13` rows with unescaped quotes in user JSON (`[300..303, 865..868, 1356..1359, ...]`), keeping **`1,532` (100% schema-valid)** training rows (`REDACT: 417 [27.2%]`, `ALLOW: 392 [25.6%]`, `ASK_USER: 367 [24.0%]`, `DENY: 356 [23.2%]`; `triple: 704`, `prose: 828`) + frozen `149` test rows -> uploaded as `D5` (`dataset-uploads/train-1532-v1`).
