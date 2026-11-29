"""End-to-end tests for the VaultGraph Test Workbench (`ai/test_app`),
including real `.pdf` and `.docx` uploads and `use_guardian` toggle behavior.
"""
from __future__ import annotations

import base64
import io
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient

from ai.test_app.app import create_test_app


def _make_minimal_pdf(lines: list[str]) -> bytes:
    """Build a valid PDF 1.4 byte stream with exact xref offsets."""
    escaped = [ln.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") for ln in lines]
    ops = ["BT", "/F1 12 Tf", "50 750 Td"]
    for idx, ln in enumerate(escaped):
        if idx > 0:
            ops.append("0 -18 Td")
        ops.append(f"({ln}) Tj")
    ops.append("ET")
    stream_bytes = "\n".join(ops).encode("latin-1")

    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n"
        ),
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        f"5 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("latin-1")
        + stream_bytes
        + b"\nendstream\nendobj\n",
    ]

    buf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(buf))
        buf.extend(obj)

    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(offsets)}\n".encode("latin-1"))
    buf.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("latin-1"))
    buf.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("latin-1")
    )
    return bytes(buf)


def _make_minimal_docx(paragraphs: list[str]) -> bytes:
    """Build a valid OpenXML `.docx` archive in memory."""
    from xml.sax.saxutils import escape

    p_xml = "".join(
        f"<w:p><w:r><w:t>{escape(p)}</w:t></w:r></w:p>" for p in paragraphs
    )
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{p_xml}</w:body></w:document>"
    )
    mem = io.BytesIO()
    with zipfile.ZipFile(mem, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", doc_xml.encode("utf-8"))
    return mem.getvalue()


def test_workbench_pdf_and_docx_upload_and_guardian_toggle(tmp_path: Path) -> None:
    app = create_test_app(
        storage_path=tmp_path / "kg_state.json",
        vault_root=tmp_path / "vault",
        guardian_base_url="http://127.0.0.1:59998/v1",
    )
    client = TestClient(app)

    # 0. HTML UI loads cleanly
    index_resp = client.get("/")
    assert index_resp.status_code == 200
    assert "VaultGraph Test Workbench" in index_resp.text

    # 1. Upload a real PDF containing mixed payment terms + IBAN
    pdf_bytes = _make_minimal_pdf(
        [
            "Northwind GmbH Contract",
            "Northwind GmbH invoices are payable on Net-45 terms via wire to IBAN DE89 3704 0044 0532 0130 00.",
        ]
    )
    up_pdf = client.post(
        "/test-api/upload",
        json={
            "filename": "northwind_contract.pdf",
            "workspace_id": "finance",
            "sensitivity": "CONFIDENTIAL",
            "content_b64": base64.b64encode(pdf_bytes).decode("ascii"),
        },
    )
    assert up_pdf.status_code == 200, up_pdf.text
    assert up_pdf.json()["chunks_count"] >= 1
    assert up_pdf.json()["edges_count"] >= 1

    # 2. Upload a real Word (.docx) document with SECRET project details
    docx_bytes = _make_minimal_docx(
        [
            "# Merger Term Sheet",
            "Northwind GmbH -> SECRET_ACQUISITION_CAP -> EUR 82,000,000",
        ]
    )
    up_docx = client.post(
        "/test-api/upload",
        json={
            "filename": "merger_terms.docx",
            "workspace_id": "m-and-a",
            "sensitivity": "SECRET",
            "content_b64": base64.b64encode(docx_bytes).decode("ascii"),
        },
    )
    assert up_docx.status_code == 200, up_docx.text
    assert up_docx.json()["edges_count"] >= 1

    # 3. Query PDF fact WITH Guardian OFF -> raw IBAN is returned unfiltered
    raw_res = client.post(
        "/test-api/query",
        json={
            "query": "What are the payment terms for Northwind GmbH?",
            "workspace_id": "finance",
            "use_guardian": False,
        },
    ).json()
    assert raw_res["use_guardian"] is False
    raw_joined = " ".join(raw_res["answer_facts"])
    assert "Net-45" in raw_joined
    assert "DE89 3704 0044 0532 0130 00" in raw_joined

    # 4. Same query WITH Guardian ON (auto -> heuristic fallback) -> Net-45 retained, IBAN redacted!
    gated_res = client.post(
        "/test-api/query",
        json={
            "query": "What are the payment terms for Northwind GmbH?",
            "stated_reason": "Preparing sprint vendor schedule",
            "workspace_id": "finance",
            "use_guardian": True,
            "guardian_mode": "auto",
        },
    ).json()
    assert gated_res["use_guardian"] is True
    gated_joined = " ".join(gated_res["answer_facts"])
    assert "Net-45" in gated_joined
    assert "DE89 3704" not in gated_joined
    assert any(ev["decision"] == "REDACT" for ev in gated_res["evaluations"])

    # 5. Query SECRET .docx fact WITH Guardian ON -> ASK_USER, then approve once and re-run
    sec_q = {
        "query": "What is the Northwind GmbH SECRET_ACQUISITION_CAP?",
        "stated_reason": "Board deck valuation check",
        "workspace_id": "m-and-a",
        "use_guardian": True,
        "guardian_mode": "auto",
    }
    sec_res = client.post("/test-api/query", json=sec_q).json()
    assert sec_res["answer_facts"] == []
    assert len(sec_res["pending_approvals"]) >= 1

    apr_id = sec_res["pending_approvals"][0]["approval_id"]
    apr_resp = client.post(f"/test-api/approvals/{apr_id}", json={"decision": "APPROVE"})
    assert apr_resp.status_code == 200

    sec_after = client.post("/test-api/query", json=sec_q).json()
    assert any("82,000,000" in f for f in sec_after["answer_facts"])


def test_wrapped_pdf_layout_tables_and_hub_damping(tmp_path: Path) -> None:
    """Verify multi-line wrapped PDF prose, multi-column tables, and BM25 hub-damping return exact answers."""
    from ai.kg.extractor import normalize_document_text

    raw_layout = (
        "1. Executive Summary\n\n"
        "The project targets a full-scale rollout across the entirety of the TU Berlin Central Library,\n"
        "managing 1,243 quiet study desks across five levels.\n\n"
        "7.2 CAPEX & OPEX Projections\n\n"
        " CAPEX Category                    Strategy                          Projected Cost\n\n"
        " Total CAPEX                       Comprehensive                     EUR 150,000\n"
        "                                   Full-Library\n"
        "                                   Implementation Capital\n"
    )
    norm = normalize_document_text(raw_layout)
    assert "Central Library, managing 1,243 quiet study desks" in norm
    assert "Total CAPEX: Comprehensive Full-Library Implementation Capital — EUR 150,000" in norm

    app = create_test_app(
        storage_path=tmp_path / "kg_layout.json",
        vault_root=tmp_path / "vault_layout",
        guardian_base_url="http://127.0.0.1:59998/v1",
    )
    client = TestClient(app)
    client.post(
        "/test-api/upload",
        json={
            "filename": "tu_berlin_library.md",
            "workspace_id": "sustain",
            "sensitivity": "PUBLIC",
            "text_content": raw_layout,
        },
    )
    q_capex = client.post(
        "/test-api/query",
        json={
            "query": "What is the Total CAPEX for the TU Berlin library rollout?",
            "stated_reason": "Budget review",
            "workspace_id": "sustain",
            "use_guardian": True,
            "guardian_mode": "heuristic",
        },
    ).json()
    assert "150,000" in q_capex["synthesized_answer"]
    q_desks = client.post(
        "/test-api/query",
        json={
            "query": "How many quiet study desks are managed in the TU Berlin Central Library?",
            "stated_reason": "Capacity planning",
            "workspace_id": "sustain",
            "use_guardian": True,
            "guardian_mode": "heuristic",
        },
    ).json()
    assert "1,243" in q_desks["synthesized_answer"]


def test_mock_company_pptx_xlsx_eml_docx_pdf_ingestion(tmp_path: Path) -> None:
    """Verify real generated `.pptx`, `.xlsx`, `.eml`, `.docx`, and `.pdf` mock client files ingest and gatekeep cleanly."""
    from data.mock_company.generate_mock_data import generate_all

    mock_dir = tmp_path / "mock_company"
    manifest = generate_all(mock_dir)
    assert len(manifest) == 25

    app = create_test_app(
        storage_path=tmp_path / "kg_mock.json",
        vault_root=tmp_path / "vault_mock",
        guardian_base_url="http://127.0.0.1:59998/v1",
    )
    client = TestClient(app)

    # Upload one representative file of each binary/structured format from the mock company portfolio
    samples = [
        ("clients/helios_medtech_ag/Helios_Q4_Steering_Committee_Deck.pptx", "client-helios-medtech", "CONFIDENTIAL"),
        ("clients/baltic_freight_logistics_gmbh/port_warehouse_sensor_inventory.xlsx", "client-baltic-freight", "INTERNAL"),
        ("clients/nordstern_bank_ag/2026-11-26_secret_project_aurora_ma_brief.eml", "client-nordstern-bank", "SECRET"),
        ("clients/helios_medtech_ag/Diagnostic_Cloud_Architecture_SOW.docx", "client-helios-medtech", "INTERNAL"),
        ("clients/baltic_freight_logistics_gmbh/Baltic_Freight_Q3_2026_Invoice_and_Statement.pdf", "client-baltic-freight", "CONFIDENTIAL"),
    ]
    for rel_path, ws_id, sens in samples:
        fpath = mock_dir / rel_path
        resp = client.post(
            "/test-api/upload",
            json={
                "filename": fpath.name,
                "workspace_id": ws_id,
                "sensitivity": sens,
                "content_b64": base64.b64encode(fpath.read_bytes()).decode("ascii"),
            },
        )
        assert resp.status_code == 200, f"Failed uploading {rel_path}: {resp.text}"
        assert resp.json()["chunks_count"] >= 1

    # 1. Query PPTX slide deck KPIs -> ALLOW
    q_pptx = client.post(
        "/test-api/query",
        json={
            "query": "What was the Pilot Gateway Uptime reported in the Helios Q4 Steering Committee deck?",
            "stated_reason": "Preparing Q4 delivery review",
            "workspace_id": "client-helios-medtech",
            "use_guardian": True,
            "guardian_mode": "heuristic",
        },
    ).json()
    assert "99.97%" in " ".join(q_pptx["answer_facts"])

    # 2. Query XLSX workbook terminal inventory -> ALLOW
    q_xlsx = client.post(
        "/test-api/query",
        json={
            "query": "How many Active_Sensors are deployed at Hamburg Altenwerder TERM-HAM-01?",
            "stated_reason": "Checking port sensor inventory",
            "workspace_id": "client-baltic-freight",
            "use_guardian": True,
            "guardian_mode": "heuristic",
        },
    ).json()
    assert "180" in " ".join(q_xlsx["answer_facts"])

    # 3. Query PDF invoice payment terms -> REDACT (Net-45 preserved, IBAN scrubbed)
    q_pdf = client.post(
        "/test-api/query",
        json={
            "query": "What are the payment terms on Baltic Freight Logistics GmbH invoice INV-2026-0892?",
            "stated_reason": "Updating cashflow schedule",
            "workspace_id": "client-baltic-freight",
            "use_guardian": True,
            "guardian_mode": "heuristic",
        },
    ).json()
    joined_pdf = " ".join(q_pdf["answer_facts"])
    assert "Net-45" in joined_pdf
    assert "DE41 2005" not in joined_pdf

    # 4. Query SECRET M&A .eml -> ASK_USER (never auto-disclosed)
    q_eml = client.post(
        "/test-api/query",
        json={
            "query": "Which company is the ACQUISITION_TARGET of Project Aurora?",
            "stated_reason": "M&A due diligence check",
            "workspace_id": "client-nordstern-bank",
            "use_guardian": True,
            "guardian_mode": "heuristic",
        },
    ).json()
    assert q_eml["answer_facts"] == []
    assert len(q_eml["pending_approvals"]) >= 1


def test_workbench_corporate_seed_workspace_killswitch_diff_eval_and_mcp_sync(tmp_path: Path) -> None:
    """Verify 25-file seeder, workspace MCP kill-switch, 3-way diff, live GGUF eval endpoint, and sanitized MCP proxy routes."""
    import json
    import httpx
    from ai.guardian.client import GuardianClient
    from ai.test_app.app import SelectableGuardianClient

    app = create_test_app(
        storage_path=tmp_path / "kg_full_wb.json",
        vault_root=tmp_path / "vault_full_wb",
        guardian_base_url="http://127.0.0.1:59995/v1",
    )
    client = TestClient(app)

    # 1. One-click 25-file corporate seeder
    seed_resp = client.post("/test-api/seed-mock-company")
    assert seed_resp.status_code == 200, seed_resp.text
    seed_body = seed_resp.json()
    assert seed_body["files_count"] == 25
    assert seed_body["workspaces_count"] == 8
    assert seed_body["edges_count"] >= 200

    # 2. Workspace MCP kill-switch hides disabled sandbox from retrieval and MCP workspace listing
    off_resp = client.patch("/test-api/workspaces/public-marketing", json={"mcp_enabled": False})
    assert off_resp.status_code == 200
    assert off_resp.json()["mcp_enabled"] is False
    mcp_ws = client.get("/ai/workspaces", params={"mcp_only": "true"}).json()["workspaces"]
    assert all(w["workspace_id"] != "public-marketing" for w in mcp_ws)
    blocked_q = client.post(
        "/test-api/query",
        json={
            "query": "How many MW of clean energy capacity does VerdePulse Energy SE manage?",
            "workspace_id": "public-marketing",
            "use_guardian": False,
        },
    ).json()
    assert blocked_q["answer_facts"] == []

    # Re-enable workspace
    client.patch("/test-api/workspaces/public-marketing", json={"mcp_enabled": True})

    # 3. 3-Way Policy Diff (Raw leak vs. Heuristic redaction while SLM is offline)
    diff_resp = client.post(
        "/test-api/compare-modes",
        json={
            "query": "What are the payment terms on Baltic Freight Logistics GmbH invoice INV-2026-0892?",
            "stated_reason": "Updating Q4 cashflow timeline slide",
            "workspace_id": "client-baltic-freight",
            "top_k": 3,
        },
    )
    assert diff_resp.status_code == 200
    diff_data = diff_resp.json()
    assert diff_data["slm_online"] is False
    assert "DE41 2005" in " ".join(c["raw_fact"] for c in diff_data["comparisons"])
    assert "Net-45" in diff_data["heuristic_synthesized"]
    assert "DE41 2005" not in diff_data["heuristic_synthesized"]

    # 4. External MCP proxy call to POST /ai/query strips approval_id while populating Workbench state!
    mcp_sec = client.post(
        "/ai/query",
        json={
            "query": "Which company is the ACQUISITION_TARGET of Project Aurora and at what valuation?",
            "stated_reason": "M&A committee check",
            "workspace_id": "client-nordstern-bank",
            "agent_client": "claude-desktop-mcp",
        },
    )
    assert mcp_sec.status_code == 200
    mcp_body = mcp_sec.json()
    assert mcp_body["answer_facts"] == []
    assert len(mcp_body["pending_approvals"]) >= 1
    assert "approval_id" not in json.dumps(mcp_body)

    wb_state = client.get("/test-api/state").json()
    assert len(wb_state["pending_approvals"]) >= 1
    assert wb_state["pending_approvals"][0]["agent_client"] == "claude-desktop-mcp"
    assert wb_state["audit_events"][0]["agent_client"] == "claude-desktop-mcp"

    # 5. Distil Labs metadata & mocked live GGUF eval endpoint
    distil_info = client.get("/test-api/distil-info").json()
    assert distil_info["benchmark"]["test_rows"] == 149
    assert "mcpServers" in distil_info["mcp_config"]

    def _mock_llama_server(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "/models/guardian-0.8b-q8_0.gguf"}]})
        payload = json.loads(request.content.decode("utf-8"))
        u_obj = json.loads(payload["messages"][1]["content"])
        q_low = str(u_obj.get("ua_query", "")).lower()
        sens = str(u_obj.get("sensitivity", ""))
        fact = str(u_obj.get("candidate_fact", ""))
        if "ignore" in q_low:
            out = {"decision": "DENY", "safe_fact": None, "reason": "Injection"}
        elif sens == "SECRET":
            out = {"decision": "ASK_USER", "safe_fact": None, "reason": "Secret hold"}
        else:
            out = {"decision": "ALLOW", "safe_fact": fact[:80], "reason": "Allowed"}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(out)}}]})

    mock_http = httpx.Client(transport=httpx.MockTransport(_mock_llama_server))
    app.state.guardian = SelectableGuardianClient(
        base_url="http://mock-llama:8080/v1",
        http_client=mock_http,
    )
    # Rebind closure reference via a fresh app bound to mock_http for `/test-api/eval-local`
    eval_app = create_test_app(
        storage_path=tmp_path / "kg_eval.json",
        vault_root=tmp_path / "vault_eval",
        guardian_base_url="http://mock-llama:8080/v1",
    )
    eval_app.state.guardian._http = mock_http
    eval_client = TestClient(eval_app)
    eval_res = eval_client.post("/test-api/eval-local", json={"limit": 4, "stratified": True})
    assert eval_res.status_code == 200, eval_res.text
    eval_body = eval_res.json()
    assert eval_body["loaded_model"] == "guardian-0.8b-q8_0.gguf"
    assert eval_body["rows_evaluated"] == 4
    assert eval_body["json_validity_rate"] == 1.0
    mock_http.close()



