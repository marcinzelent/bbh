# Dataset Upload: root-with-test-v1 (`D2`)

- **Command**: `distil dataset create --output json --data ai/guardian/distil-runs/vaultgraph-guardian/dataset-uploads/root-with-test-v1`
- **Dataset ID**: `5e765416-be29-47a2-9127-0d542d39e96c`
- **Dashboard**: https://app.distillabs.ai/datasets/5e765416-be29-47a2-9127-0d542d39e96c
- **Built from**: `D1` (`70d67fbc-c945-43aa-a692-da656f81d745`) after dropping 8/157 rows with unescaped quotes in user JSON (`[60, 61, 62, 63, 76, 77, 78, 79]`), leaving **149** 100%-valid test rows (`REDACT: 49`, `ASK_USER: 40`, `DENY: 35`, `ALLOW: 25`), plus the 8 curated seed rows in `train.jsonl`.
- **Cost**: `$0.00`
