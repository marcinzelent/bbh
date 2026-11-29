# Mock Corporate Client Portfolio — VektorPulse Digital GmbH

Realistic multi-client enterprise dataset representing **VektorPulse Digital GmbH** (a Berlin-based cloud, AI, and cybersecurity consultancy) across **4 B2B client accounts** and **1 internal operations folder**.

All **25 files** are standards-compliant binary/structured documents (`.pdf`, `.docx`, `.pptx`, `.xlsx`, `.eml`, `.csv`, `.json`, `.md`) designed both for realistic enterprise document workflows and for testing **VaultGraph**'s Knowledge Graph, Anti-Bleed Sandbox Isolation, and Guardian SLM (`ALLOW`, `REDACT`, `ASK_USER`, `DENY`).

---

## Directory Layout & File Catalog

### 1. `clients/helios_medtech_ag/` — Healthcare AI & CloudFHIR (Munich)
| File | Format | Recommended Tier | Contents |
| :--- | :--- | :--- | :--- |
| `Helios_MedTech_Master_Services_Agreement_2026.pdf` | PDF | `CONFIDENTIAL` | Signed EUR 680k MSA, Net-30 terms, 99.95% SLA, milestone schedule, and confidential SEPA IBAN (`DE62...`). |
| `Diagnostic_Cloud_Architecture_SOW.docx` | Word | `INTERNAL` | Technical SOW for `dicom-ingest-service` (PostgreSQL 16 port 5432, Redis 7 port 6379), throughput SLAs, and microservice table. |
| `Helios_Q4_Steering_Committee_Deck.pptx` | PowerPoint | `CONFIDENTIAL` | 4-slide 16:9 presentation with pilot KPIs (99.97% uptime, 38ms latency), budget burn table, CR-04 add-on, and speaker notes. |
| `2026-11-18_ciso_penetration_test_findings.eml` | Email | `SECRET` | Urgent CISO incident thread with staging PostgreSQL URI, live API key, canary `MRN-884120`, and `CVE-2026-4418`. |
| `2026-11-24_clinical_pilot_signoff.eml` | Email + CSV | `INTERNAL` | VP Clinical Ops UAT sign-off reply chain with attached `pilot_site_readiness.csv`. |
| `clinical_trial_anonymization_audit.json` | JSON | `CONFIDENTIAL` | GDPR Art. 28/32 & ISO 27001 DICOM de-identification audit report and DPO contact details. |

### 2. `clients/nordstern_bank_ag/` — Core Banking, BaFin DORA & Secret M&A (Frankfurt)
| File | Format | Recommended Tier | Contents |
| :--- | :--- | :--- | :--- |
| `Nordstern_DORA_Compliance_Audit_Report.pdf` | PDF | `CONFIDENTIAL` | EU DORA ICT operational resilience audit report (RTO 15 min / RPO 0s, 4,800 TPS, HSM key rotation, pillar scorecard). |
| `Core_Payment_Gateway_Migration_Spec.docx` | Word | `INTERNAL` | ISO 20022 SEPA Instant cutover specification (`sepa-router-service`, `fraud-scoring-api`, rollback triggers). |
| `Nordstern_Executive_Board_Pitch_2027.pptx` | PowerPoint | `CONFIDENTIAL` | 2027 AI Fraud Shield board proposal deck (62% false-positive drop, EUR 1.15M licensing table, speaker notes). |
| `2026-11-12_wire_instructions_and_retainer_invoice.eml` | Email | `CONFIDENTIAL` | Vendor finance approval for EUR 165,000 Q4 retainer, Net-15 terms, clearing IBAN, and German `Steuernummer`. |
| `2026-11-26_secret_project_aurora_ma_brief.eml` | Email | `SECRET` | Insider-list M&A brief on **Project Aurora** (secret EUR 94M bid to acquire `PayGrid GmbH` + dataroom token). |
| `sla_uptime_and_penalties_q3_2026.csv` | CSV | `INTERNAL` | Monthly uptime, P99 latency, P1 incident counts, and September EUR 8,500 SLA credit. |

### 3. `clients/baltic_freight_logistics_gmbh/` — Maritime & Cold-Chain IoT (Hamburg)
| File | Format | Recommended Tier | Contents |
| :--- | :--- | :--- | :--- |
| `Baltic_Freight_Q3_2026_Invoice_and_Statement.pdf` | PDF | `CONFIDENTIAL` | Itemized commercial invoice `INV-2026-0892` (EUR 142,800 gross incl. 19% MwSt, Net-45 terms, AP IBAN & phone). |
| `Fleet_IoT_Telemetry_Rollout_Plan.docx` | Word | `INTERNAL` | Cold-chain IoT rollout plan across 380 reefers & 4 Baltic ports (Hamburg, Rostock, Gdańsk, Klaipėda). |
| `Baltic_Supply_Chain_Digital_Twin_Kickoff.pptx` | PowerPoint | `INTERNAL` | Kickoff slide deck covering vessel ETA prediction, MQTT TLS 8883, SAP S/4HANA sync, and 18% demurrage reduction. |
| `2026-11-15_customs_api_outage_postmortem.eml` | Email | `CONFIDENTIAL` | Postmortem on 47-minute German ATLAS customs X.509 outage with rotated `whsec_...` secret and on-call phone. |
| `port_warehouse_sensor_inventory.xlsx` | Excel | `INTERNAL` | 2-sheet workbook (`Terminal_Inventory`, `ColdChain_SLAs`) with gateway counts, `SUM()` formulas, and temperature SLAs. |

### 4. `clients/verdepulse_energy_se/` — Renewables & Smart Grid (Berlin)
| File | Format | Recommended Tier | Contents |
| :--- | :--- | :--- | :--- |
| `VerdePulse_Public_Case_Study_2026.pdf` | PDF | `PUBLIC` | External marketing case study (420 MW capacity, 24% imbalance cost reduction, CTO quote). |
| `Smart_Grid_Load_Balancing_RFP_Response.docx` | Word | `CONFIDENTIAL` | EUR 490,000 fixed-price commercial RFP proposal, 50Hertz SCADA scope, and consultant rate card. |
| `VerdePulse_2027_Grid_AI_Roadmap.pptx` | PowerPoint | `INTERNAL` | 2027 VPP product roadmap (800 MW target, EPEX auto-bidding, KRITIS safety clamps). |
| `2026-11-21_scada_vpn_emergency_access.eml` | Email | `SECRET` | Emergency KRITIS OT jump-host credentials (`password=...` and `redis://...` telemetry URI) for Cottbus substation. |
| `substation_telemetry_sample.csv` | CSV | `INTERNAL` | East German wind & LFP battery substation asset inventory. |

### 5. `internal_company/` — Cross-Client Company Operations
| File | Format | Recommended Tier | Contents |
| :--- | :--- | :--- | :--- |
| `client_revenue_tracker_2026.xlsx` | Excel | `CONFIDENTIAL` | 2-sheet executive finance workbook (`Account_Summary_2026`, `Open_Invoices_Nov2026`) totaling EUR 1.595M ARR. |
| `consultant_directory_and_rates.csv` | CSV | `CONFIDENTIAL` | Consultant directory (`EMP-2041`..`EMP-4205`), assigned clients, daily billable rates, and confidential salaries. |
| `incident_escalation_runbook.md` | Markdown | `INTERNAL` | P1–P3 incident SLAs, BaFin/GDPR/BSI reporting windows, and VaultGraph MCP kill-switch SOP. |

---

## Regenerating, Seeding & Testing RAG

```bash
# Regenerate all 25 mock files + manifest.json (zero external Python dependencies)
python3 data/mock_company/generate_mock_data.py

# Regenerate AND ingest all 25 files into VaultGraph (data/vault/ + data/kg_state.json)
python3 data/mock_company/generate_mock_data.py --ingest

# Run automated multi-format RAG + Guardian firewall regression tests across all 25 files
python3 -m pytest -q ai/tests/test_rag_mock_company.py ai/tests/test_workbench_app.py
```

## Measured End-to-End RAG & Guardian Verification

Indexing all **25 files** builds **8 isolated workspaces**, **359 Knowledge Graph nodes**, **235 triples/edges**, and **82 section-cohesive chunks**:

- **Multi-Format Hybrid Retrieval**: **25 / 25 (100%)** benchmark queries retrieve exact ground-truth answers across `.pdf` contracts/audits/invoices, `.docx` SOWs/specs, `.pptx` steering & board pitch decks, `.xlsx` multi-sheet workbooks, `.eml` threads + attached `.csv` clinic matrices, standalone `.csv` ledgers, `.json` compliance audits, and `.md` runbooks.
- **Live Distil Guardian SLM (`guardian-0.8b-q8_0.gguf` via `llama-server`)**: **0% false leakage** across multi-span `REDACT` queries (stripping IBANs, webhook secrets, employee IDs, salaries, emails, and phones while preserving operational answers), **100%** JSON validity, deterministic `ASK_USER` + one-time owner approval on `SECRET` M&A/pentest emails, `DENY` on prompt-injection attempts, and **zero cross-workspace bleed** on shared entities (`VerdePulse Energy SE`).
