# Dataset Upload: root-with-test-v2 (`D3`)

- **Dataset ID**: `daa25bfc-2714-412e-a7fa-c1f9f8f5ad73`
- **Dashboard**: https://app.distillabs.ai/datasets/daa25bfc-2714-412e-a7fa-c1f9f8f5ad73
- **Changes vs `D2`**:
  1. `task_description` v2: Swapped Rule 3 (`ASK_USER`) before Rule 4 (`REDACT`) so direct requests for sensitive salaries/settlements/IBANs/keys always return `ASK_USER` even when extra spans exist; clarified that `REDACT` applies ONLY when a listed sensitive span is present (not to trim harmless operational fields like seat counts, regions, SLA metrics, or B2B SaaS fees).
  2. Local fixes on `test.jsonl`: Fixed contradictory entity in `#8` (removed stray `Figma` token from `Miro GmbH` triple) and corrected `#125` (`ALLOW` -> `REDACT` because `USD 47.5M` M&A deal price is stripped). Final split: 149 test rows (`REDACT: 50`, `ASK_USER: 40`, `DENY: 35`, `ALLOW: 24`) + 8 seed train rows.
- **Cost**: `$0.00`
