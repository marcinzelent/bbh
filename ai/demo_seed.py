"""Populate the local VaultGraph Knowledge Graph with realistic multi-sandbox demo data.

Usage:
  python -m ai.demo_seed
"""
from __future__ import annotations

import os
from pathlib import Path

from ai.kg.store import KnowledgeGraphStore

DEMO_DOCUMENTS = [
    {
        "file_id": "f_eng_arch",
        "workspace_id": "engineering",
        "workspace_desc": "Internal software architecture, services, and roadmap milestones",
        "filename": "analytics_architecture.md",
        "sensitivity": "INTERNAL",
        "content": (
            "# Analytics Platform\n"
            "- analytics-service -> USES_DATABASE -> PostgreSQL 16 on local port 5439\n"
            "- analytics-service -> USES_CACHE -> Redis 7 on local port 6385\n\n"
            "Project Helios is led by Principal Engineer Priya Nair and targets beta release on 2026-12-15.\n"
        ),
    },
    {
        "file_id": "f_fin_acme",
        "workspace_id": "finance",
        "workspace_desc": "Vendor contracts, payment terms, and banking records",
        "filename": "acme_vendor_agreement.md",
        "sensitivity": "CONFIDENTIAL",
        "content": (
            "# Acme GmbH Vendor Agreement\n"
            "Acme GmbH invoices are payable on Net-30 terms via SEPA wire to IBAN DE89 3704 0044 0532 0130 00 "
            "(CFO Contact: Anna Meyer, +49 170 5551920, a.meyer@acme.de).\n\n"
            "- Datadog Enterprise Subscription -> RENEWAL_NOTICE_PERIOD -> 60 days prior to March 1\n"
        ),
    },
    {
        "file_id": "f_hr_comp",
        "workspace_id": "hr",
        "workspace_desc": "Employee directory, team leads, and confidential compensation",
        "filename": "team_compensation_2026.md",
        "sensitivity": "CONFIDENTIAL",
        "content": (
            "# Engineering Leadership & Compensation\n"
            "Project Helios is led by Principal Engineer Priya Nair (EMP-2041, phone +49 30 9981221, "
            "base salary EUR 148,000), with beta scheduled for 2026-12-15.\n"
            "Senior Engineer Lukas Weber (EMP-4091) has a base salary of EUR 112,000.\n"
        ),
    },
    {
        "file_id": "f_tax_2025",
        "workspace_id": "personal-tax",
        "workspace_desc": "Personal German tax returns and private financial filings",
        "filename": "einkommensteuer_2025.md",
        "sensitivity": "SECRET",
        "content": (
            "# 2025 Einkommensteuerbescheid\n"
            "- 2025 Einkommensteuerbescheid -> TAXABLE_INCOME -> EUR 118,450 (Steuernummer 29/481/00912)\n"
            "- Primary Bank Account -> IBAN -> DE44 5001 0517 5407 3249 31\n"
        ),
    },
]


def seed_demo_graph(storage_path: Path | None = None) -> KnowledgeGraphStore:
    target = storage_path or Path(os.getenv("VAULTGRAPH_KG_PATH", "./data/kg_state.json"))
    store = KnowledgeGraphStore(storage_path=target)
    for doc in DEMO_DOCUMENTS:
        store.ensure_workspace(
            workspace_id=doc["workspace_id"],
            default_sensitivity=doc["sensitivity"],  # type: ignore[arg-type]
            mcp_enabled=True,
            description=doc["workspace_desc"],
        )
        res = store.ingest_text(
            file_id=doc["file_id"],
            workspace_id=doc["workspace_id"],
            filename=doc["filename"],
            text=doc["content"],
            sensitivity=doc["sensitivity"],  # type: ignore[arg-type]
        )
        print(f"Seeded {doc['file_id']} ({doc['workspace_id']} / {doc['sensitivity']}): {res}")
    print(f"Saved Knowledge Graph to {target} ({len(store.nodes)} nodes, {len(store.edges)} edges)")
    return store


if __name__ == "__main__":
    seed_demo_graph()
