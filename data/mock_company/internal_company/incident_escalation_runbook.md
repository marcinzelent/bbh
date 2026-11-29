# VektorPulse Client Incident & Security Escalation Runbook

## 1. Severity Tiers & Response SLAs
- **P1 Critical Outage / Active Breach**: Initial response within **15 minutes** (Nordstern Bank AG & VerdePulse KRITIS) or **30 minutes** (Helios MedTech AG & Baltic Freight).
- **P2 Degraded Redundancy**: Initial response within **2 hours**; status updates every 4 hours.
- **P3 Minor Defect**: Triaged next business day.

## 2. Regulatory Notification Windows
- Nordstern Bank AG -> BAFIN_DORA_INCIDENT_WINDOW -> Initial notification within 4 hours of P1 classification
- Helios MedTech AG -> GDPR_BREACH_WINDOW -> Supervisory authority notification within 72 hours (Art. 33)
- VerdePulse Energy SE -> BSI_KRITIS_WINDOW -> Immediate BSI reporting for grid telecontrol anomalies

## 3. VaultGraph MCP Emergency Kill-Switch
If an external AI coding or browser assistant exhibits anomalous fishing queries against client workspaces, immediately toggle `mcp_enabled = false` on the affected client workspace in the VaultGraph GUI.
