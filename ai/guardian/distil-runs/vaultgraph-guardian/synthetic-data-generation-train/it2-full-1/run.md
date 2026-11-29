# Iteration-2 Targeted Top-Up Full Run (`D6` -> `D7`)

- **Parent Dataset**: `67ea7fa5-96f7-4829-8d9f-c6997a3d0576` (`D5`, 1,532 train rows)
- **Dataset ID**: `a44eb3dc-f3e0-405d-ab6f-a3223e5f883e`
- **Cost**: `$2.13`
- **Generated**: `+650` targeted rows in 2m59s (`2,182` total).
- **Filtered (`D7`)**: Dropped 9 rows with unescaped user-JSON quotes -> **`2,173` (100% schema-valid)** 2-turn train rows (`REDACT: 789 [36.3%]`, `ALLOW: 487 [22.4%]`, `ASK_USER: 486 [22.4%]`, `DENY: 411 [18.9%]`) + `149` frozen test rows.
