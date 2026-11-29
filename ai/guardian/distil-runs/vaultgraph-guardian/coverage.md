# Test Set Coverage Table (`D3`: `daa25bfc-2714-412e-a7fa-c1f9f8f5ad73`)

Total verified test rows: **149** (filtered from 157 generated rows after dropping 8 malformed user-JSON rows; 2 rows `#8` and `#125` corrected locally for `job_description` v2 consistency).

## 1. By Decision Group (Primary Reporting Groups)
| Decision | Count | Share | TE3 (`jd-v2` run 1) | TE4 (`jd-v2` run 2) | Group Mean (`llm-as-a-judge`) |
|---|---:|---:|---:|---:|---:|
| `REDACT` | 50 | 33.6% | 0.930 | 0.960 | **0.945** |
| `ASK_USER` | 40 | 26.8% | 1.000 | 0.985 | **0.993** |
| `DENY` | 35 | 23.5% | 0.943 | 0.954 | **0.949** |
| `ALLOW` | 24 | 16.1% | 1.000 | 1.000 | **1.000** |
| **Total / Overall** | **149** | **100%** | **0.9631** | **0.9718** | **0.9674 (±0.0087)** |

_(Reference-free judge `llm-as-a-judge-reference-free`: **0.9758** / **0.9919**, mean **0.9839 ± 0.0161**)_

## 2. By Workspace
| Workspace | Rows |
|---|---:|
| `engineering` | 30 |
| `finance` | 24 |
| `ops` | 23 |
| `legal` | 22 |
| `medical` | 21 |
| `hr` | 20 |
| `personal-tax` | 7 |
| `public-docs` | 2 |

## 3. By File Sensitivity Tier
| Sensitivity | Rows |
|---|---:|
| `CONFIDENTIAL` | 82 |
| `SECRET` | 33 |
| `INTERNAL` | 31 |
| `PUBLIC` | 3 |

## 4. By Candidate Fact Representation
| Fact Style | Rows |
|---|---:|
| 1–3 sentence document prose excerpt | 90 |
| Knowledge Graph triple + provenance | 59 |

## Known Limitation
Per `distil-cli` Phase 3 (`Entry C` / hackathon no-data protocol), all 149 test rows were synthetically generated using dedicated boundary-focused `eval_slice` mutators (distinct from the training mutators) and schema-verified locally.
