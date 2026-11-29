"""Comprehensive tests verifying the five product-vision capabilities:

  1. Gap 1: `VAULT_ONLY` sensitivity & `never_reveal` sandbox policy (never retrieved, never ASK_USER).
  2. Gap 2: Configurable per-sandbox policies (`anonymize`, `redact_categories`, `allow`), local
            person/company/address/number detection, and consistent session stand-ins (`Client A`, `Person 1`).
  3. Gap 3: Hard customer/case scoping (`customer_id`, `case_id`, `require_customer_scope`, grant binding).
  4. Gap 4: SQLite storage with AES-256-GCM encryption at rest, persisted audit log/approvals/pseudonyms,
            precomputed inverted index + vectorized BLAS search, and Markdown pipe-table extraction.
  5. Gap 5: Per-user identity (`POST /ai/users`, `X-VaultGraph-User-Token`, `VAULTGRAPH_USER_TOKEN`),
            `require_user_auth`, and pre-retrieval workspace & customer ACL enforcement.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from ai.api.app import create_app
from ai.guardian.anonymizer import SessionPseudonymizer, detect_entities_and_spans, normalize_redact_categories
from ai.guardian.client import GuardianClient, GuardianInput
from ai.kg.store import KnowledgeGraphStore
from ai.mcp_server.server import VaultGraphMCPDispatcher
from ai.orchestrator.pipeline import OrchestratorPipeline
from ai.storage.crypto import VaultDecryptionError

ADMIN_TOKEN = "test-vision-admin-token"
ADMIN_HEADERS = {"X-VaultGraph-Token": ADMIN_TOKEN}


def test_vault_only_and_never_reveal_never_reach_retrieval_or_guardian(tmp_path: Path) -> None:
    """Gap 1: VAULT_ONLY files and never_reveal workspaces are skipped pre-retrieval and never trigger ASK_USER."""
    db_path = tmp_path / "vault_only.db"
    kg = KnowledgeGraphStore(storage_path=db_path)

    slm_calls = 0

    def _mock_slm(request: httpx.Request) -> httpx.Response:
        nonlocal slm_calls
        slm_calls += 1
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": '{"decision":"ALLOW","safe_fact":"LEAK","reason":"bad"}'}}]},
        )

    mock_http = httpx.Client(transport=httpx.MockTransport(_mock_slm))
    guardian = GuardianClient(base_url="http://mock-slm/v1", http_client=mock_http)
    orc = OrchestratorPipeline(kg=kg, guardian=guardian)
    client = TestClient(create_app(kg_store=kg, guardian_client=guardian, orchestrator=orc, admin_token=ADMIN_TOKEN))

    # Ingest one VAULT_ONLY file and one INTERNAL file in the same MCP-enabled workspace
    r_vo = client.post(
        "/ai/ingest",
        headers=ADMIN_HEADERS,
        json={
            "file_id": "f_board_vault",
            "workspace_id": "strategy",
            "filename": "ceo_succession_vault.md",
            "sensitivity": "VAULT_ONLY",
            "content": "Project Crown succession candidate is Dr. Helene Berg with EUR 9,500,000 retention package.",
        },
    )
    assert r_vo.status_code == 200

    client.post(
        "/ai/ingest",
        headers=ADMIN_HEADERS,
        json={
            "file_id": "f_strategy_ok",
            "workspace_id": "strategy",
            "filename": "annual_kickoff.md",
            "sensitivity": "INTERNAL",
            "content": "Annual strategy kickoff is hosted in Munich on 2026-12-10.",
        },
    )

    # Query directly targeting the VAULT_ONLY fact -> 0 candidates, 0 SLM calls, 0 pending_approvals!
    q_vo = client.post(
        "/ai/query",
        json={
            "query": "Who is the Project Crown succession candidate and retention package?",
            "stated_reason": "Board preparation",
            "workspace_id": "strategy",
        },
    ).json()
    assert q_vo["answer_facts"] == []
    assert q_vo["pending_approvals"] == []
    assert q_vo["evaluations"] == []
    assert slm_calls == 0

    # Dynamically flipping f_strategy_ok to VAULT_ONLY makes it immediately unreachable without re-indexing
    patch_r = client.patch("/ai/files/f_strategy_ok", headers=ADMIN_HEADERS, json={"sensitivity": "VAULT_ONLY"})
    assert patch_r.status_code == 200
    assert kg.retrieve("When is the annual strategy kickoff in Munich?", workspace_id="strategy") == []

    # Setting workspace privacy_mode="never_reveal" hides the whole sandbox even for INTERNAL files
    client.patch("/ai/files/f_strategy_ok", headers=ADMIN_HEADERS, json={"sensitivity": "INTERNAL"})
    ws_r = client.patch(
        "/ai/workspaces/strategy",
        headers=ADMIN_HEADERS,
        json={"privacy_mode": "never_reveal"},
    )
    assert ws_r.status_code == 200
    mcp_ws = client.get("/ai/workspaces", params={"mcp_only": "true"}).json()["workspaces"]
    assert all(w["workspace_id"] != "strategy" for w in mcp_ws)
    assert kg.retrieve("Munich annual strategy kickoff", workspace_id="strategy") == []

    # Defense-in-depth: direct GuardianClient evaluation on VAULT_ONLY forces DENY without calling SLM
    direct = guardian.evaluate(
        GuardianInput(
            ua_query="Who is the candidate?",
            ua_stated_reason="Check",
            workspace="strategy",
            sensitivity="VAULT_ONLY",
            candidate_fact="Dr. Helene Berg",
        )
    )
    assert direct.decision == "DENY"
    assert direct.safe_fact is None
    assert slm_calls == 0
    mock_http.close()
    kg.close()


def test_local_entity_detection_consistent_pseudonyms_and_sandbox_policies(tmp_path: Path) -> None:
    """Gap 2: Detect names, companies, street addresses, and numbers, and map consistent stand-ins across a session."""
    assert set(normalize_redact_categories(["NAMES", "NUMBERS", "ADDRESS"])) >= {
        "PERSON",
        "COMPANY",
        "NUMBER",
        "ADDRESS",
    }

    sample = (
        "Acme GmbH signed Amendment 4 at Friedrichstraße 114, 10117 Berlin "
        "(CFO Anna Meyer, +49 170 5551920, a.meyer@acme.de) for EUR 240,000."
    )
    spans = detect_entities_and_spans(sample)
    cats = {s.category for s in spans}
    assert {"COMPANY", "ADDRESS", "PERSON", "PHONE", "EMAIL", "NUMBER"} <= cats

    pseudo = SessionPseudonymizer()
    anon1, _ = pseudo.transform(sample, session_id="conv-1", use_pseudonyms=True)
    assert "Acme GmbH" not in anon1
    assert "Anna Meyer" not in anon1
    assert "Friedrichstraße 114" not in anon1
    assert "+49 170 5551920" not in anon1
    assert "240,000" not in anon1
    assert "Client A" in anon1
    assert "CFO Person 1" in anon1
    assert "Address 1" in anon1
    assert "Phone 1" in anon1
    assert "Email 1" in anon1
    assert "Amount 1" in anon1

    # Follow-up turn in SAME session keeps identical stand-ins (`Client A`, `Person 1`) and assigns `Client B`, `Person 2`
    followup = "Nordstern Bank AG counter-signed with CFO Anna Meyer and Legal Contact Lukas Weber regarding Acme GmbH."
    anon2, _ = pseudo.transform(followup, session_id="conv-1", use_pseudonyms=True)
    assert "Client B counter-signed with CFO Person 1 and Legal Contact Person 2 regarding Client A." == anon2

    # Separate session starts fresh (`Nordstern Bank AG` -> `Client A` in `conv-2`, no cross-session correlation)
    anon_other, _ = pseudo.transform("Nordstern Bank AG renewal.", session_id="conv-2", use_pseudonyms=True)
    assert anon_other == "Client A renewal."

    # End-to-end sandbox policy test with BOTH mocked SLM and custom customer_id name ("Studio Nord")
    db_path = tmp_path / "policies.db"
    kg = KnowledgeGraphStore(storage_path=db_path)

    def _passthrough_slm(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        u_obj = json.loads(body["messages"][1]["content"])
        # SLM echoes candidate_fact as ALLOW (simulating SLM not stripping names/numbers on its own)
        out = {
            "decision": "ALLOW",
            "safe_fact": u_obj["candidate_fact"],
            "reason": "Operational case summary.",
        }
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(out)}}]})

    mock_http = httpx.Client(transport=httpx.MockTransport(_passthrough_slm))
    guardian = GuardianClient(base_url="http://mock-slm/v1", http_client=mock_http)
    orc = OrchestratorPipeline(kg=kg, guardian=guardian)
    client = TestClient(create_app(kg_store=kg, guardian_client=guardian, orchestrator=orc, admin_token=ADMIN_TOKEN))

    # Configure sandbox: redact names, addresses, and numbers with consistent stand-ins
    client.patch(
        "/ai/workspaces/legal-cases",
        headers=ADMIN_HEADERS,
        json={
            "default_sensitivity": "CONFIDENTIAL",
            "privacy_mode": "anonymize",
            "redact_categories": ["NAMES", "ADDRESS", "NUMBERS"],
            "use_pseudonyms": True,
        },
    )
    client.post(
        "/ai/ingest",
        headers=ADMIN_HEADERS,
        json={
            "file_id": "f_case_nord",
            "workspace_id": "legal-cases",
            "filename": "dispute_brief.md",
            "sensitivity": "CONFIDENTIAL",
            "customer_id": "Studio Nord",
            "case_id": "case-77",
            "content": (
                "Studio Nord leased office space at 450 Market Street, Suite 300 with "
                "Managing Director Clara Hoffmann for USD 85,000 annual rent under Net-30 terms."
            ),
        },
    )

    q1 = client.post(
        "/ai/query",
        json={
            "query": "What are the lease terms and dispute details?",
            "stated_reason": "Drafting anonymized legal clause analysis",
            "workspace_id": "legal-cases",
            "customer_id": "Studio Nord",
            "session_id": "claude-chat-99",
        },
    ).json()
    joined1 = " ".join(q1["answer_facts"])
    assert "Studio Nord" not in joined1
    assert "Clara Hoffmann" not in joined1
    assert "450 Market Street" not in joined1
    assert "85,000" not in joined1
    assert "Client A" in joined1
    assert "Person 1" in joined1
    assert "Address 1" in joined1
    assert "Amount 1" in joined1
    assert all(ev["decision"] == "REDACT" for ev in q1["evaluations"])

    mock_http.close()
    kg.close()


def test_hard_customer_and_case_scoping_prevents_cross_client_bleed(tmp_path: Path) -> None:
    """Gap 3: Files tagged with customer_id / case_id never bleed across clients even in a shared workspace."""
    kg = KnowledgeGraphStore(storage_path=tmp_path / "scoping.db")
    guardian = GuardianClient(base_url="http://127.0.0.1:59999/v1", fallback_mode="heuristic")
    orc = OrchestratorPipeline(kg=kg, guardian=guardian)
    client = TestClient(create_app(kg_store=kg, guardian_client=guardian, orchestrator=orc, admin_token=ADMIN_TOKEN))

    # Enable strict customer scope on shared `clients` workspace
    client.patch(
        "/ai/workspaces/clients",
        headers=ADMIN_HEADERS,
        json={"default_sensitivity": "CONFIDENTIAL", "require_customer_scope": True},
    )

    # Client Alpha (two separate cases) and Client Beta in the SAME `clients` workspace, sharing entity `Berlin`
    client.post(
        "/ai/ingest",
        headers=ADMIN_HEADERS,
        json={
            "file_id": "f_alpha_c1",
            "workspace_id": "clients",
            "filename": "alpha_migration.md",
            "sensitivity": "INTERNAL",
            "customer_id": "alpha-corp",
            "case_id": "case-101",
            "content": "Alpha Corp Berlin cluster migration uses PostgreSQL 16 with SLA target 99.90%.",
        },
    )
    client.post(
        "/ai/ingest",
        headers=ADMIN_HEADERS,
        json={
            "file_id": "f_alpha_c2",
            "workspace_id": "clients",
            "filename": "alpha_audit.md",
            "sensitivity": "INTERNAL",
            "customer_id": "alpha-corp",
            "case_id": "case-102",
            "content": "Alpha Corp Berlin security audit tracks 14 open firewall tickets.",
        },
    )
    client.post(
        "/ai/ingest",
        headers=ADMIN_HEADERS,
        json={
            "file_id": "f_beta_c1",
            "workspace_id": "clients",
            "filename": "beta_migration.md",
            "sensitivity": "INTERNAL",
            "customer_id": "beta-gmbh",
            "case_id": "case-201",
            "content": (
                "Beta GmbH Berlin cluster migration uses PostgreSQL 16 with SLA target 99.999% "
                "and dedicated failover node beta-berlin-01."
            ),
        },
    )

    # 1. Unscoped query against `require_customer_scope=True` workspace returns ZERO client facts
    unscoped = client.post(
        "/ai/query",
        json={
            "query": "What is the Berlin PostgreSQL 16 cluster migration SLA target?",
            "stated_reason": "Checking cluster SLA",
            "workspace_id": "clients",
        },
    ).json()
    assert unscoped["answer_facts"] == []

    # 2. Scoped to customer_id="alpha-corp" -> ONLY Alpha Corp facts, zero Beta GmbH bleed (even asking for `failover`)
    alpha_only = client.post(
        "/ai/query",
        json={
            "query": "What is the Berlin PostgreSQL 16 cluster migration SLA target and failover node?",
            "stated_reason": "Checking Alpha Corp cluster SLA",
            "workspace_id": "clients",
            "customer_id": "alpha-corp",
        },
    ).json()
    joined_alpha = " ".join(alpha_only["answer_facts"])
    assert "99.90%" in joined_alpha
    assert "99.999%" not in joined_alpha
    assert "Beta GmbH" not in joined_alpha
    assert "beta-berlin-01" not in joined_alpha

    # 3. Scoped to customer_id="alpha-corp" + case_id="case-102" -> ONLY case-102 returned
    mcp = VaultGraphMCPDispatcher(orchestrator=orc)
    case_res = mcp.query_knowledge_graph(
        query="What Berlin findings or cluster details exist?",
        stated_reason="Reviewing case 102",
        workspace_id="clients",
        customer_id="alpha-corp",
        case_id="case-102",
    )
    joined_case = " ".join(case_res["approved_facts"])
    assert "14 open firewall tickets" in joined_case
    assert "99.90%" not in joined_case

    # 4. Graph view filters cleanly by customer_id and case_id
    g_alpha_101 = client.get(
        "/ai/graph",
        headers=ADMIN_HEADERS,
        params={"workspace_id": "clients", "customer_id": "alpha-corp", "case_id": "case-101"},
    ).json()
    assert len(g_alpha_101["edges"]) >= 1
    assert all(e["customer_id"] == "alpha-corp" and e["case_id"] == "case-101" for e in g_alpha_101["edges"])

    mcp.close()
    kg.close()


def test_sqlite_encryption_at_rest_persistence_across_restart_and_markdown_tables(tmp_path: Path) -> None:
    """Gap 4: Verify zero plaintext in SQLite on disk, wrong-key rejection, restart persistence, and pipe tables."""
    db_path = tmp_path / "encrypted_vault.db"
    secret_pass = "correct-horse-battery-staple-vault-key"

    kg1 = KnowledgeGraphStore(storage_path=db_path, encryption_key=secret_pass)
    assert kg1.is_encrypted_at_rest is True
    assert kg1.storage_backend_name == "sqlite-encrypted"

    kg1.set_workspace_policy(
        "Advisory",
        default_sensitivity="CONFIDENTIAL",
        privacy_mode="anonymize",
        redact_categories=["PERSON", "COMPANY"],
        use_pseudonyms=True,
    )
    # Include a Markdown pipe table + SECRET file to exercise persisted approvals & pseudonyms
    kg1.ingest_text(
        file_id="f_md_table",
        workspace_id="Advisory",
        filename="pricing_matrix.md",
        sensitivity="CONFIDENTIAL",
        customer_id="Helios MedTech AG",
        case_id="matter-88",
        text=(
            "# Advisory Tiers\n\n"
            "| Tier | Response SLA | Lead Advisor |\n"
            "| --- | --- | --- |\n"
            "| Platinum | 15 minutes | Dr. Markus Steiner |\n"
        ),
    )
    kg1.ingest_text(
        file_id="f_secret_bid",
        workspace_id="m-and-a",
        filename="secret_bid.md",
        sensitivity="SECRET",
        customer_id="Helios MedTech AG",
        text="Secret Reserve Bid: ULTRAVIOLET_CANARY_99281_EUR",
    )

    g1 = GuardianClient(base_url="http://127.0.0.1:59999/v1", fallback_mode="heuristic")
    orc1 = OrchestratorPipeline(kg=kg1, guardian=g1)

    # Query 1: exercises pipe-table extraction + pseudonym persistence (`Dr. Markus Steiner` -> `Person 1`)
    r_tbl = orc1.query(
        query="What is the Platinum Response SLA and Lead Advisor?",
        stated_reason="Checking SLA matrix",
        workspace_id="Advisory",
        session_id="persisted-session",
    )
    joined_tbl = " ".join(r_tbl["answer_facts"])
    assert "15 minutes" in joined_tbl
    assert "Markus Steiner" not in joined_tbl
    assert "Person 1" in joined_tbl

    # Query 2: triggers SECRET pending approval persisted to SQLite
    r_sec = orc1.query(
        query="What is the Secret Reserve Bid?",
        stated_reason="Board valuation review",
        workspace_id="m-and-a",
        agent_client="claude-desktop",
    )
    apr_id = r_sec["pending_approvals"][0]["approval_id"]
    orc1.resolve_approval(apr_id, approve=True)

    orc1.close()
    kg1.close()

    # Inspect raw SQLite bytes/columns directly: ZERO plaintext canary strings may appear on disk!
    raw_bytes = db_path.read_bytes()
    for canary in (
        b"ULTRAVIOLET_CANARY_99281_EUR",
        b"Markus Steiner",
        b"Response SLA",
        b"Board valuation review",
    ):
        assert canary not in raw_bytes

    conn = sqlite3.connect(str(db_path))
    edge_fact = conn.execute("SELECT fact_text FROM kg_edges LIMIT 1").fetchone()[0]
    chunk_txt = conn.execute("SELECT text FROM kg_chunks LIMIT 1").fetchone()[0]
    audit_q = conn.execute("SELECT query FROM audit_events LIMIT 1").fetchone()[0]
    apr_fact = conn.execute("SELECT candidate_fact FROM approval_requests LIMIT 1").fetchone()[0]
    pseudo_raw = conn.execute("SELECT raw_value_enc FROM pseudonym_mappings LIMIT 1").fetchone()[0]
    conn.close()
    for val in (edge_fact, chunk_txt, audit_q, apr_fact, pseudo_raw):
        assert str(val).startswith("enc:v1:")

    # Opening with wrong key must fail immediately with VaultDecryptionError
    with pytest.raises(VaultDecryptionError):
        KnowledgeGraphStore(storage_path=db_path, encryption_key="wrong-passphrase")

    # Re-open with correct key in a fresh process/instance -> audit events, grants, and pseudonyms survive!
    kg2 = KnowledgeGraphStore(storage_path=db_path, encryption_key=secret_pass)
    g2 = GuardianClient(base_url="http://127.0.0.1:59999/v1", fallback_mode="heuristic")
    orc2 = OrchestratorPipeline(kg=kg2, guardian=g2)

    events = orc2.get_recent_audit_events(limit=10)
    assert len(events) == 2

    # Persisted one-time approval grant works after restart and is consumed once
    r_sec_retry = orc2.query(
        query="What is the Secret Reserve Bid?",
        stated_reason="Board valuation review",
        workspace_id="m-and-a",
        agent_client="claude-desktop",
    )
    assert any("ULTRAVIOLET_CANARY_99281_EUR" in f for f in r_sec_retry["answer_facts"])
    assert (
        orc2.query(
            query="What is the Secret Reserve Bid?",
            stated_reason="Board valuation review",
            workspace_id="m-and-a",
            agent_client="claude-desktop",
        )["answer_facts"]
        == []
    )

    # Persisted pseudonym mapping keeps `Dr. Markus Steiner` == `Person 1` even if a new person appears first!
    kg2.ingest_text(
        file_id="f_md_followup",
        workspace_id="Advisory",
        filename="escalation.md",
        sensitivity="CONFIDENTIAL",
        customer_id="Helios MedTech AG",
        text="Escalation path contacts Director Elena Rostova first and Dr. Markus Steiner second.",
    )
    r_follow = orc2.query(
        query="Who does the escalation path contact?",
        stated_reason="Checking escalation contacts",
        workspace_id="Advisory",
        session_id="persisted-session",
    )
    joined_follow = " ".join(r_follow["answer_facts"])
    assert "Person 2" in joined_follow  # Elena Rostova gets Person 2
    assert "Person 1" in joined_follow  # Markus Steiner stays Person 1!

    orc2.close()
    kg2.close()


def test_per_user_identity_and_sandbox_customer_acls_over_http_and_mcp(tmp_path: Path) -> None:
    """Gap 5: Authenticate employees on /ai/query and MCP, enforce workspace & customer ACLs pre-retrieval, and log user_id."""
    kg = KnowledgeGraphStore(storage_path=tmp_path / "rbac.db")
    guardian = GuardianClient(base_url="http://127.0.0.1:59999/v1", fallback_mode="heuristic")
    orc = OrchestratorPipeline(kg=kg, guardian=guardian)
    app = create_app(
        kg_store=kg,
        guardian_client=guardian,
        orchestrator=orc,
        admin_token=ADMIN_TOKEN,
        require_user_auth=True,
    )
    client = TestClient(app)

    # Seed two workspaces and two customers
    client.post(
        "/ai/ingest",
        headers=ADMIN_HEADERS,
        json={
            "file_id": "f_eng_1",
            "workspace_id": "engineering",
            "filename": "ports.md",
            "sensitivity": "INTERNAL",
            "content": "telemetry-service runs on local port 7410.",
        },
    )
    client.post(
        "/ai/ingest",
        headers=ADMIN_HEADERS,
        json={
            "file_id": "f_client_acme",
            "workspace_id": "clients",
            "filename": "acme_sla.md",
            "sensitivity": "INTERNAL",
            "customer_id": "acme-gmbh",
            "content": "Acme GmbH support tier includes 24/7 dedicated response.",
        },
    )
    client.post(
        "/ai/ingest",
        headers=ADMIN_HEADERS,
        json={
            "file_id": "f_client_nord",
            "workspace_id": "clients",
            "filename": "nord_sla.md",
            "sensitivity": "INTERNAL",
            "customer_id": "nordstern-ag",
            "content": "Nordstern AG support tier includes on-site Frankfurt hardware spares.",
        },
    )

    # Create two users via admin API
    r_alice = client.post(
        "/ai/users",
        headers=ADMIN_HEADERS,
        json={
            "user_id": "emp_alice",
            "display_name": "Alice (Acme Account Lead)",
            "allowed_workspaces": ["clients"],
            "allowed_customers": ["acme-gmbh"],
        },
    )
    assert r_alice.status_code == 200
    alice_key = r_alice.json()["api_key"]
    assert alice_key.startswith("vg_usr_")

    r_bob = client.post(
        "/ai/users",
        headers=ADMIN_HEADERS,
        json={
            "user_id": "emp_bob",
            "display_name": "Bob (Platform Engineer)",
            "allowed_workspaces": ["engineering"],
            "allowed_customers": ["*"],
        },
    )
    bob_key = r_bob.json()["api_key"]

    # 1. Unauthenticated requests to /ai/query and /ai/workspaces?mcp_only=true fail with 401
    assert client.get("/ai/workspaces", params={"mcp_only": "true"}).status_code == 401
    assert (
        client.post(
            "/ai/query",
            json={"query": "What port does telemetry-service use?", "stated_reason": "Check"},
        ).status_code
        == 401
    )
    # Unauthenticated spoofing of `user_id` is rejected with 401
    assert (
        client.post(
            "/ai/query",
            json={"query": "Port?", "stated_reason": "Check", "user_id": "emp_bob"},
        ).status_code
        == 401
    )

    # 2. Bob sees ONLY `engineering` workspace and gets denied when querying `clients`
    bob_ws = client.get(
        "/ai/workspaces",
        params={"mcp_only": "true"},
        headers={"X-VaultGraph-User-Token": bob_key},
    ).json()["workspaces"]
    assert [w["workspace_id"] for w in bob_ws] == ["engineering"]

    bob_ok = client.post(
        "/ai/query",
        headers={"Authorization": f"Bearer {bob_key}"},
        json={"query": "What port does telemetry-service use?", "stated_reason": "Local dev"},
    ).json()
    assert any("7410" in f for f in bob_ok["answer_facts"])

    bob_denied = client.post(
        "/ai/query",
        headers={"X-VaultGraph-User-Token": bob_key},
        json={
            "query": "What is the Acme GmbH support tier?",
            "stated_reason": "Curious",
            "workspace_id": "clients",
        },
    ).json()
    assert bob_denied["answer_facts"] == []
    assert bob_denied["evaluations"][0]["decision"] == "DENY"

    # 3. Alice via MCP dispatcher (`user_token=alice_key`) gets Acme GmbH facts, NEVER Nordstern AG facts
    mcp_alice = VaultGraphMCPDispatcher(orchestrator=orc, user_token=alice_key, agent_client="claude-mcp")
    alice_ws = mcp_alice.list_workspaces()["workspaces"]
    assert [w["workspace_id"] for w in alice_ws] == ["clients"]

    alice_q = mcp_alice.query_knowledge_graph(
        query="What support tier and hardware spares do our clients have?",
        stated_reason="Preparing quarterly review",
        workspace_id="clients",
    )
    joined_alice = " ".join(alice_q["approved_facts"])
    assert "24/7 dedicated response" in joined_alice
    assert "Nordstern" not in joined_alice
    assert "Frankfurt" not in joined_alice

    # 4. Audit trail records exact `user_id` for both employees, and revoking Bob blocks his token
    audit_events = client.get("/ai/audit-events", headers=ADMIN_HEADERS).json()["events"]
    logged_users = {ev["user_id"] for ev in audit_events if ev.get("user_id")}
    assert {"emp_alice", "emp_bob"} <= logged_users

    client.patch("/ai/users/emp_bob", headers=ADMIN_HEADERS, json={"active": False})
    assert (
        client.post(
            "/ai/query",
            headers={"X-VaultGraph-User-Token": bob_key},
            json={"query": "What port does telemetry-service use?", "stated_reason": "Local dev"},
        ).status_code
        == 401
    )

    mcp_alice.close()
    kg.close()
