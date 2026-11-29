"""End-to-end integration tests for the Context Control frontend <-> VaultGraph AI backend bridge."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
from fastapi.testclient import TestClient

from ai.agents.gemini_ua import GeminiRESTClient
from ai.agents.tavily_search import TavilySearchClient
from ai.api.app import create_app
from ai.guardian.client import GuardianClient
from ai.kg.store import KnowledgeGraphStore
from ai.orchestrator.pipeline import OrchestratorPipeline

LOCAL_HEADERS = {"Origin": "http://127.0.0.1:8001"}


def _make_client(
    tmp_path: Path,
    *,
    gemini_client: GeminiRESTClient | None = None,
    tavily_client: TavilySearchClient | None = None,
) -> tuple[TestClient, KnowledgeGraphStore]:
    db_path = tmp_path / "integrated_vault.db"
    kg = KnowledgeGraphStore(storage_path=db_path)
    guardian = GuardianClient(base_url="http://127.0.0.1:59999/v1", fallback_mode="heuristic")
    orc = OrchestratorPipeline(kg=kg, guardian=guardian)
    app = create_app(
        kg_store=kg,
        guardian_client=guardian,
        orchestrator=orc,
        admin_token="test-cc-admin-token",
        gemini_client=gemini_client,
        tavily_client=tavily_client,
    )
    return TestClient(app, base_url="http://127.0.0.1:8001"), kg


def test_workspace_bootstrap_documents_and_etag_concurrency(tmp_path: Path) -> None:
    client, kg = _make_client(tmp_path)

    # Lazy initialization: KG starts empty before Context Control Workspace API is touched
    assert len(kg.files) == 0

    snap_resp = client.get("/context-control/api/v1/workspace", headers=LOCAL_HEADERS)
    assert snap_resp.status_code == 200
    snap = snap_resp.json()
    assert snap["account"]["id"] == "vaultgraph-local"
    assert snap["account"]["mcpEndpoint"] == "http://127.0.0.1:8001/mcp"
    assert snap["policy"]["threshold"] == "medium"
    assert len(snap["documents"]) == 6
    assert all("content" not in d for d in snap["documents"])
    assert len(kg.files) == 6

    # Status endpoint reports encrypted SQLite & KG counts
    st = client.get("/context-control/api/v1/status", headers=LOCAL_HEADERS).json()
    assert st["encryptedAtRest"] is True
    assert st["counts"]["files"] == 6
    assert st["counts"]["chunks"] > 0

    # Read single document & update with If-Match optimistic concurrency
    biz = client.get("/context-control/api/v1/documents/business", headers=LOCAL_HEADERS).json()
    assert biz["name"] == "BUSINESS.md"
    assert "## Positioning" in biz["content"]
    v1 = biz["version"]

    # Stale If-Match rejected with 412
    stale = client.put(
        "/context-control/api/v1/documents/business",
        headers={**LOCAL_HEADERS, "If-Match": '"wrong-version"'},
        json={"content": "# Business\n\nUpdated"},
    )
    assert stale.status_code == 412

    updated_content = f"{biz['content'].rstrip()}\n\n## Expansion\nLaunching enterprise SSO in Q1 2027.\n"
    saved = client.put(
        "/context-control/api/v1/documents/business",
        headers={**LOCAL_HEADERS, "If-Match": f'"{v1}"'},
        json={"title": "Business", "description": biz["description"], "level": "low", "content": updated_content},
    )
    assert saved.status_code == 200
    assert saved.json()["version"] != v1

    # Immediate live KG sync: newly added section is retrievable in both /context/resolve and KG
    resolved = client.post(
        "/context-control/api/v1/context/resolve",
        headers=LOCAL_HEADERS,
        json={"prompt": "When are we launching enterprise SSO?", "docId": "business"},
    ).json()
    assert len(resolved) >= 1
    assert all(r["docId"] == "business" for r in resolved)
    assert any("Q1 2027" in r["text"] for r in resolved)

    kg_hits = kg.retrieve("enterprise SSO launch Q1 2027", workspace_id="business")
    assert any("Q1 2027" in h.fact_text for h in kg_hits)

    # Create new document, search, batch collection edit, and export CONTEXT.md
    created = client.post(
        "/context-control/api/v1/documents",
        headers=LOCAL_HEADERS,
        json={
            "title": "Security Policy",
            "description": "Zero-trust MCP rules",
            "level": "high",
            "content": "# Security Policy\n\nAll hardware keys use FIDO2 YubiKey authentication.\n",
        },
    )
    assert created.status_code == 201
    sec_doc = created.json()
    assert sec_doc["id"] == "security-policy"

    matches = client.post(
        "/context-control/api/v1/search",
        headers=LOCAL_HEADERS,
        json={"query": "YubiKey FIDO2"},
    ).json()
    assert any(m["id"] == "security-policy" and "content" not in m for m in matches)

    coll = client.get("/context-control/api/v1/documents/collection", headers=LOCAL_HEADERS).json()
    sec_in_coll = next(d for d in coll if d["id"] == "security-policy")
    conflict_batch = client.put(
        "/context-control/api/v1/documents/collection",
        headers=LOCAL_HEADERS,
        json={"changes": [{"id": "security-policy", "version": "stale", "content": "# Changed"}]},
    )
    assert conflict_batch.status_code == 412

    ok_batch = client.put(
        "/context-control/api/v1/documents/collection",
        headers=LOCAL_HEADERS,
        json={
            "changes": [
                {
                    "id": "security-policy",
                    "version": sec_in_coll["version"],
                    "content": "# Security Policy\n\nAll hardware keys require FIDO2 YubiKey + PIN.\n",
                }
            ]
        },
    )
    assert ok_batch.status_code == 204

    exported = client.get("/context-control/api/v1/export", headers=LOCAL_HEADERS)
    assert exported.status_code == 200
    assert exported.headers["content-type"].startswith("text/markdown")
    assert "FIDO2 YubiKey + PIN" in exported.text

    # Apply starter suggestion on operations
    sug = client.get("/context-control/api/v1/suggestions/weekly", headers=LOCAL_HEADERS).json()
    sug_apply = client.post(
        "/context-control/api/v1/suggestions/weekly/decision",
        headers={**LOCAL_HEADERS, "If-Match": f'"{sug["version"]}"'},
        json={"action": "apply", "documentVersion": sug["documentVersion"]},
    )
    assert sug_apply.status_code == 204
    ops_after = client.get("/context-control/api/v1/documents/operations", headers=LOCAL_HEADERS).json()
    assert "Tuesday meeting" in ops_after["content"]

    kg.close()


def test_library_file_sync_mcp_redaction_vault_only_and_approvals(tmp_path: Path) -> None:
    client, kg = _make_client(tmp_path)

    # 1. Sync an uploaded Context Library file with `access="mcp"` and mixed PII/IBAN content
    sync_mcp = client.put(
        "/context-control/api/v1/library-files/file-acme-1",
        headers=LOCAL_HEADERS,
        json={
            "name": "Acme_Contract_2026.pdf",
            "folder": "business",
            "folderName": "Business",
            "sensitivity": "confidential",
            "access": "mcp",
            "trashed": False,
            "content": (
                "# Acme Vendor Contract\n"
                "Acme Corp invoices are payable on Net-45 terms via wire to IBAN DE89 3704 0044 0532 0130 00 "
                "(Contact: Anna Meyer, +49 170 5551920)."
            ),
        },
    )
    assert sync_mcp.status_code == 200
    assert kg.files["cc_lib_file-acme-1"].sensitivity == "CONFIDENTIAL"

    # Run live MCP test request via Dashboard endpoint -> Guardian REDACT strips IBAN & phone!
    test_redact = client.post(
        "/context-control/api/v1/test-request",
        headers=LOCAL_HEADERS,
        json={
            "prompt": "What are the payment terms for Acme Corp?",
            "statedReason": "Summarizing vendor payment schedule",
            "agent": "claude",
            "workspaceId": "business",
        },
    )
    assert test_redact.status_code == 200
    act_redact = test_redact.json()["activity"]
    assert act_redact["status"] == "allowed"
    shared_joined = " ".join(s["text"] for s in act_redact["shared"])
    assert "Net-45" in shared_joined
    assert "DE89 3704" not in shared_joined

    # 2. Switch library file to `access="local"` -> becomes VAULT_ONLY (invisible to MCP!)
    sync_local = client.put(
        "/context-control/api/v1/library-files/file-acme-1",
        headers=LOCAL_HEADERS,
        json={
            "name": "Acme_Contract_2026.pdf",
            "folder": "business",
            "folderName": "Business",
            "sensitivity": "confidential",
            "access": "local",
            "trashed": False,
        },
    )
    assert sync_local.status_code == 200
    assert kg.files["cc_lib_file-acme-1"].sensitivity == "VAULT_ONLY"
    assert kg.retrieve("Acme Corp Net-45 payment terms", workspace_id="business") == []

    # 3. Sync a SECRET file (`access="mcp"`, `sensitivity="secret"`) -> triggers ASK_USER pending approval!
    client.put(
        "/context-control/api/v1/library-files/file-tax-9",
        headers=LOCAL_HEADERS,
        json={
            "name": "Tax_Filing_2025.pdf",
            "folder": "investors",
            "folderName": "Investors",
            "sensitivity": "secret",
            "access": "mcp",
            "trashed": False,
            "content": "2025 corporate tax assessment reserve is EUR 410,000.",
        },
    )

    # Query via Streamable HTTP `/mcp` JSON-RPC endpoint!
    mcp_call = client.post(
        "/mcp",
        headers={"X-MCP-Client-Name": "claude-desktop"},
        json={
            "jsonrpc": "2.0",
            "id": 10,
            "method": "tools/call",
            "params": {
                "name": "query_knowledge_graph",
                "arguments": {
                    "query": "What is the 2025 corporate tax assessment reserve?",
                    "stated_reason": "Quarterly audit reconciliation",
                    "workspace_id": "investors",
                },
            },
        },
    )
    assert mcp_call.status_code == 200
    mcp_body = mcp_call.json()
    assert mcp_body["result"]["isError"] is False

    # Dashboard shows pending activity; Vault Owner inspects and clicks "Approve once"
    snap = client.get("/context-control/api/v1/workspace", headers=LOCAL_HEADERS).json()
    pending_act = next(a for a in snap["activity"] if a["status"] == "pending")
    detail = client.get(f"/context-control/api/v1/activity/{pending_act['id']}", headers=LOCAL_HEADERS).json()
    assert len(detail["pending"]) >= 1
    assert any("410,000" in p["text"] for p in detail["pending"])

    approve_resp = client.post(
        f"/context-control/api/v1/activity/{detail['id']}/decision",
        headers={**LOCAL_HEADERS, "If-Match": f'"{detail["version"]}"'},
        json={"decision": "approved"},
    )
    assert approve_resp.status_code == 204

    detail_after = client.get(f"/context-control/api/v1/activity/{detail['id']}", headers=LOCAL_HEADERS).json()
    assert detail_after["status"] == "approved"
    assert any("410,000" in s["text"] for s in detail_after["shared"])

    # Retrying identical MCP call consumes the one-time grant and receives EUR 410,000!
    mcp_retry = client.post(
        "/mcp",
        headers={"X-MCP-Client-Name": "claude-desktop"},
        json={
            "jsonrpc": "2.0",
            "id": 11,
            "method": "tools/call",
            "params": {
                "name": "query_knowledge_graph",
                "arguments": {
                    "query": "What is the 2025 corporate tax assessment reserve?",
                    "stated_reason": "Quarterly audit reconciliation",
                    "workspace_id": "investors",
                },
            },
        },
    ).json()
    assert "410,000" in mcp_retry["result"]["content"][0]["text"]

    # 4. Pausing Claude in Connections (`PATCH /agents/claude`) blocks subsequent Claude MCP queries!
    claude_agent = next(ag for ag in snap["agents"] if ag["id"] == "claude")
    pause_resp = client.patch(
        "/context-control/api/v1/agents/claude",
        headers={**LOCAL_HEADERS, "If-Match": f'"{claude_agent["version"]}"'},
        json={"enabled": False},
    )
    assert pause_resp.status_code == 204

    blocked_res = client.post(
        "/context-control/api/v1/test-request",
        headers=LOCAL_HEADERS,
        json={
            "prompt": "What are our current business goals?",
            "statedReason": "Standup prep",
            "agent": "claude",
            "workspaceId": "business",
        },
    ).json()["activity"]
    assert blocked_res["status"] == "blocked"
    assert "paused" in blocked_res["reason"].lower()

    # 5. Setting policy threshold to "low" holds INTERNAL ("team") queries for manual approval!
    pol_ver = snap["policy"]["version"]
    set_low = client.put(
        "/context-control/api/v1/policy",
        headers={**LOCAL_HEADERS, "If-Match": f'"{pol_ver}"'},
        json={"threshold": "low"},
    )
    assert set_low.status_code == 204

    team_res = client.post(
        "/context-control/api/v1/test-request",
        headers=LOCAL_HEADERS,
        json={
            "prompt": "Who leads product and design on the team?",
            "statedReason": "Checking team directory",
            "agent": "chatgpt",
            "workspaceId": "team",
        },
    ).json()["activity"]
    assert team_res["status"] == "pending"

    # Moving file to Trash removes it from KG
    del_resp = client.delete("/context-control/api/v1/library-files/file-tax-9", headers=LOCAL_HEADERS)
    assert del_resp.status_code == 200
    assert "cc_lib_file-tax-9" not in kg.files

    kg.close()


def test_local_ai_runtime_endpoints_and_origin_security(tmp_path: Path) -> None:
    # Mock Gemini UA for Dashboard Gemini test-request verification as well
    def _mock_gemini_http(request: httpx.Request) -> httpx.Response:
        body_text = request.content.decode("utf-8")
        if "functionResponse" not in body_text:
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "role": "model",
                                "parts": [
                                    {
                                        "functionCall": {
                                            "name": "query_knowledge_graph",
                                            "args": {
                                                "query": "current business goals",
                                                "stated_reason": "Summarizing goals",
                                                "workspace_id": "business",
                                            },
                                        },
                                        "thoughtSignature": "sig-cc-1",
                                    }
                                ],
                            },
                            "finishReason": "STOP",
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "role": "model",
                            "parts": [{"text": "Studio Nord aims to onboard three pilot workspaces in December."}],
                        },
                        "finishReason": "STOP",
                    }
                ]
            },
        )

    mock_http = httpx.Client(transport=httpx.MockTransport(_mock_gemini_http))
    gemini_client = GeminiRESTClient(api_key="test-key", http_client=mock_http)
    client, kg = _make_client(tmp_path, gemini_client=gemini_client)

    # Cross-origin & non-local Host requests are rejected with 403 across both v1 and runtime
    assert client.get("/context-control/api/v1/workspace", headers={"Origin": "https://evil.example"}).status_code == 403
    assert client.get("/context-control/api/v1/workspace", headers={"Host": "evil.example"}).status_code == 403
    assert (
        client.post(
            "/context-control/api/runtime/chat",
            headers={"Origin": "https://evil.example"},
            json={"prompt": "hi", "messages": [], "context": []},
        ).status_code
        == 403
    )

    # 1. /runtime/chat
    chat_resp = client.post(
        "/context-control/api/runtime/chat",
        headers=LOCAL_HEADERS,
        json={
            "prompt": "What are our current goals?",
            "messages": [{"role": "user", "text": "What are our current goals?"}],
            "context": [
                {
                    "docId": "business",
                    "index": 0,
                    "name": "BUSINESS.md",
                    "heading": "Current goals",
                    "level": "low",
                    "text": "- Onboard three pilot workspaces in December.\n- Make sharing traceable.",
                }
            ],
        },
    )
    assert chat_resp.status_code == 200
    assert "three pilot workspaces" in chat_resp.json()["text"]

    # 2. /runtime/organize & /runtime/organize-context
    org_resp = client.post(
        "/context-control/api/runtime/organize",
        headers=LOCAL_HEADERS,
        json={
            "document": {"title": "Business", "name": "BUSINESS.md", "markdown": "# Business\n\nTarget: December.\n"},
            "instruction": 'Replace "December" with "January"',
        },
    )
    assert org_resp.status_code == 200
    assert "January" in org_resp.json()["markdown"]

    coll_resp = client.post(
        "/context-control/api/runtime/organize-context",
        headers=LOCAL_HEADERS,
        json={
            "documents": [
                {"id": "business", "title": "Business", "name": "BUSINESS.md", "markdown": "# Business\n\n- Keep MCP traceable.\n- Keep MCP traceable.\n"},
                {"id": "product", "title": "Product", "name": "PRODUCT.md", "markdown": "# Product\n\n- Keep MCP traceable.\n- Ship pilot export.\n"},
            ],
            "instruction": "Organize the full context and remove duplicate statements.",
        },
    )
    assert coll_resp.status_code == 200
    docs_out = {d["id"]: d["markdown"] for d in coll_resp.json()["documents"]}
    assert "Keep MCP traceable." in docs_out["business"]
    assert "Keep MCP traceable." not in docs_out["product"]
    assert "Ship pilot export." in docs_out["product"]

    # 3. /runtime/capture-chat
    cap_resp = client.post(
        "/context-control/api/runtime/capture-chat",
        headers=LOCAL_HEADERS,
        json={
            "messages": [
                {"role": "user", "text": "We decided to price the enterprise tier at EUR 490 per workspace starting Q1."},
                {"role": "assistant", "text": "Noted."},
            ],
            "documents": [
                {"id": "business", "name": "BUSINESS.md", "title": "Business", "description": "Pricing and business model"},
                {"id": "brand", "name": "BRAND.md", "title": "Brand", "description": "Writing tone and voice"},
            ],
        },
    )
    assert cap_resp.status_code == 200
    suggestions = cap_resp.json()["suggestions"]
    assert len(suggestions) == 1
    assert suggestions[0]["docId"] == "business"
    assert "490" in suggestions[0]["markdown"]

    # 4. Live Gemini 4 Untrusted Agent run through Dashboard /test-request
    gem_resp = client.post(
        "/context-control/api/v1/test-request",
        headers=LOCAL_HEADERS,
        json={
            "prompt": "Summarize our current business goals",
            "statedReason": "Preparing board update",
            "agent": "gemini:hydrogen",
            "workspaceId": "business",
        },
    )
    assert gem_resp.status_code == 200
    gem_data = gem_resp.json()
    assert gem_data["agentRun"]["executionMode"] == "gemini_live"
    assert "three pilot workspaces" in gem_data["agentRun"]["answer"]
    assert gem_data["activity"]["agentId"] == "gemini"
    assert gem_data["activity"]["status"] == "allowed"

    mock_http.close()
    kg.close()


def test_runtime_chat_gemini_model_selection_and_guards(tmp_path: Path, monkeypatch: Any) -> None:
    captured_requests: list[tuple[str, dict[str, Any]]] = []

    def _mock_gemini_chat(request: httpx.Request) -> httpx.Response:
        import json

        payload = json.loads(request.content.decode("utf-8"))
        captured_requests.append((str(request.url), payload))
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "role": "model",
                            "parts": [{"text": "Based on **BUSINESS.md**, the target is three pilot workspaces in December."}],
                        },
                        "finishReason": "STOP",
                    }
                ]
            },
        )

    mock_http = httpx.Client(transport=httpx.MockTransport(_mock_gemini_chat))
    gemini_client = GeminiRESTClient(api_key="test-key", http_client=mock_http)
    client, kg = _make_client(tmp_path, gemini_client=gemini_client)

    # 1. Default local chat never invokes Gemini
    local_resp = client.post(
        "/context-control/api/runtime/chat",
        headers=LOCAL_HEADERS,
        json={
            "prompt": "What are our goals?",
            "messages": [{"role": "user", "text": "What are our goals?"}],
            "context": [
                {
                    "docId": "business",
                    "index": 0,
                    "name": "BUSINESS.md",
                    "heading": "Current goals",
                    "level": "low",
                    "text": "- Onboard three pilot workspaces in December.",
                }
            ],
        },
    )
    assert local_resp.status_code == 200
    assert local_resp.json()["provider"] == "local"
    assert len(captured_requests) == 0

    # 2. Opt-in Gemini chat routes through GeminiRESTClient with resolved model and selected context
    gem_chat = client.post(
        "/context-control/api/runtime/chat",
        headers=LOCAL_HEADERS,
        json={
            "provider": "gemini",
            "model": "neon",
            "prompt": "What are our goals?",
            "messages": [
                {"role": "user", "text": "Hi"},
                {"role": "assistant", "text": "Hello!"},
                {"role": "user", "text": "What are our goals?"},
            ],
            "context": [
                {
                    "docId": "business",
                    "index": 0,
                    "name": "BUSINESS.md",
                    "heading": "Current goals",
                    "level": "low",
                    "text": "- Onboard three pilot workspaces in December.",
                }
            ],
        },
    )
    assert gem_chat.status_code == 200
    body = gem_chat.json()
    assert body["provider"] == "gemini"
    assert body["model"] == "gemini-4-neon"
    assert "three pilot workspaces" in body["text"]
    assert len(captured_requests) == 1
    req_url, req_payload = captured_requests[0]
    assert "/models/gemini-4-neon:generateContent" in req_url
    assert req_payload["contents"][1]["role"] == "model"
    assert "BUSINESS.md" in req_payload["contents"][-1]["parts"][0]["text"]

    # 3. Offline mode blocks external Gemini chat with HTTP 503
    monkeypatch.setenv("VAULTGRAPH_OFFLINE_MODE", "true")
    offline_resp = client.post(
        "/context-control/api/runtime/chat",
        headers=LOCAL_HEADERS,
        json={"provider": "gemini", "model": "gemini-4-hydrogen", "prompt": "Hello", "messages": [], "context": []},
    )
    assert offline_resp.status_code == 503
    assert "offline mode" in offline_resp.json()["detail"].lower()
    monkeypatch.delenv("VAULTGRAPH_OFFLINE_MODE", raising=False)

    mock_http.close()
    kg.close()

    # 4. Missing GEMINI_API_KEY returns HTTP 503
    unconfigured_client = GeminiRESTClient(api_key="")
    unconfigured_client.api_key = ""
    client2, kg2 = _make_client(tmp_path / "no_key", gemini_client=unconfigured_client)
    no_key_resp = client2.post(
        "/context-control/api/runtime/chat",
        headers=LOCAL_HEADERS,
        json={"provider": "gemini", "model": "gemini-4-hydrogen", "prompt": "Hello", "messages": [], "context": []},
    )
    assert no_key_resp.status_code == 503
    assert "GEMINI_API_KEY" in no_key_resp.json()["detail"]
    unconfigured_client.close()
    kg2.close()


def test_runtime_chat_optional_tavily_web_search(tmp_path: Path, monkeypatch: Any) -> None:
    import json

    tavily_calls: list[tuple[str, dict[str, Any]]] = []
    gemini_calls: list[dict[str, Any]] = []

    def _mock_tavily(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("authorization") == "Bearer tvly-test-key"
        payload = json.loads(request.content.decode("utf-8"))
        tavily_calls.append((str(request.url), payload))
        return httpx.Response(
            200,
            json={
                "answer": "Tavily provides a real-time web search API tailored for AI agents.",
                "results": [
                    {
                        "title": "Tavily Docs",
                        "url": "https://docs.tavily.com/",
                        "content": "Tavily Search API delivers grounded public web snippets.",
                        "score": 0.98,
                    },
                    {
                        "title": "Unsafe link filtered out",
                        "url": "javascript:alert(1)",
                        "content": "Should be ignored",
                        "score": 0.1,
                    },
                ],
            },
        )

    def _mock_gemini(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content.decode("utf-8"))
        gemini_calls.append(payload)
        if len(gemini_calls) == 1:
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "role": "model",
                                "parts": [
                                    {"text": "Need public docs via Tavily.", "thought": True, "thoughtSignature": "sig-1"},
                                    {
                                        "functionCall": {
                                            "id": "call-1",
                                            "name": "tavily_search",
                                            "args": {"query": "Tavily Search API", "max_results": 3},
                                        }
                                    },
                                ],
                            },
                            "finishReason": "STOP",
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "role": "model",
                            "parts": [
                                {
                                    "text": (
                                        "Your local **BUSINESS.md** targets three pilot workspaces, "
                                        "and according to Tavily Docs, Tavily provides real-time web search."
                                    )
                                }
                            ],
                        },
                        "finishReason": "STOP",
                    }
                ]
            },
        )

    tavily_http = httpx.Client(transport=httpx.MockTransport(_mock_tavily))
    gemini_http = httpx.Client(transport=httpx.MockTransport(_mock_gemini))
    tavily_client = TavilySearchClient(api_key="tvly-test-key", http_client=tavily_http)
    gemini_client = GeminiRESTClient(api_key="gem-test-key", http_client=gemini_http)
    client, kg = _make_client(tmp_path, gemini_client=gemini_client, tavily_client=tavily_client)

    # 1. Status endpoint advertises Tavily availability
    status_resp = client.get("/context-control/api/v1/status", headers=LOCAL_HEADERS)
    assert status_resp.status_code == 200
    assert status_resp.json()["tavilyConfigured"] is True

    # 2. Local chat with webSearch=True runs Tavily and returns sanitized webSources
    local_web = client.post(
        "/context-control/api/runtime/chat",
        headers=LOCAL_HEADERS,
        json={
            "prompt": "What is Tavily Search API?",
            "messages": [{"role": "user", "text": "What is Tavily Search API?"}],
            "context": [],
            "webSearch": True,
        },
    )
    assert local_web.status_code == 200
    local_body = local_web.json()
    assert local_body["provider"] == "local"
    assert local_body["webSearchUsed"] is True
    assert len(local_body["webSources"]) == 1
    assert local_body["webSources"][0]["url"] == "https://docs.tavily.com/"
    assert "real-time web search API" in local_body["text"]
    assert len(tavily_calls) == 1

    # 3. Gemini chat with webSearch=True exposes tavily_search tool and preserves thoughtSignature
    gem_web = client.post(
        "/context-control/api/runtime/chat",
        headers=LOCAL_HEADERS,
        json={
            "provider": "gemini",
            "model": "hydrogen",
            "webSearch": True,
            "prompt": "Compare our goals with Tavily Search API",
            "messages": [{"role": "user", "text": "Compare our goals with Tavily Search API"}],
            "context": [
                {
                    "docId": "business",
                    "index": 0,
                    "name": "BUSINESS.md",
                    "heading": "Current goals",
                    "level": "low",
                    "text": "- Onboard three pilot workspaces in December.",
                }
            ],
        },
    )
    assert gem_web.status_code == 200
    gem_body = gem_web.json()
    assert gem_body["provider"] == "gemini"
    assert gem_body["webSearchUsed"] is True
    assert gem_body["webSources"][0]["title"] == "Tavily Docs"
    assert "three pilot workspaces" in gem_body["text"]
    assert len(gemini_calls) == 2
    assert gemini_calls[0]["tools"][0]["functionDeclarations"][0]["name"] == "tavily_search"
    # Second Gemini turn preserves thoughtSignature from first model turn
    assert gemini_calls[1]["contents"][1]["parts"][0]["thoughtSignature"] == "sig-1"

    # 4. Offline mode blocks Tavily web search with HTTP 503
    monkeypatch.setenv("VAULTGRAPH_OFFLINE_MODE", "true")
    offline_resp = client.post(
        "/context-control/api/runtime/chat",
        headers=LOCAL_HEADERS,
        json={"prompt": "Latest news", "messages": [], "context": [], "webSearch": True},
    )
    assert offline_resp.status_code == 503
    assert "offline mode" in offline_resp.json()["detail"].lower()
    monkeypatch.delenv("VAULTGRAPH_OFFLINE_MODE", raising=False)

    tavily_http.close()
    gemini_http.close()
    kg.close()

    # 5. Missing TAVILY_API_KEY returns HTTP 503 when webSearch=True
    unconfigured_tavily = TavilySearchClient(api_key="")
    unconfigured_tavily.api_key = ""
    client2, kg2 = _make_client(tmp_path / "no_tavily", tavily_client=unconfigured_tavily)
    no_key = client2.post(
        "/context-control/api/runtime/chat",
        headers=LOCAL_HEADERS,
        json={"prompt": "Latest news", "messages": [], "context": [], "webSearch": True},
    )
    assert no_key.status_code == 503
    assert "TAVILY_API_KEY" in no_key.json()["detail"]
    unconfigured_tavily.close()
    kg2.close()


def test_cloud_library_blob_upload_list_download_restart_and_delete(tmp_path: Path, monkeypatch: Any) -> None:
    vault_dir = tmp_path / "gcs_mount"
    vault_dir.mkdir()
    monkeypatch.setenv("VAULTGRAPH_VAULT_ROOT", str(vault_dir))
    monkeypatch.setenv("VAULTGRAPH_CLOUD_UPLOADS", "false")

    client, kg = _make_client(tmp_path / "run1")

    # Disabled by default in local mode
    st_off = client.get("/context-control/api/v1/status", headers=LOCAL_HEADERS).json()
    assert st_off["cloudStorageEnabled"] is False
    denied = client.post(
        "/context-control/api/v1/library-files/f-cloud-1/blob",
        params={"name": "contract.pdf", "folder": "business"},
        headers={**LOCAL_HEADERS, "X-Context-Control": "upload", "Content-Type": "application/pdf"},
        content=b"%PDF-1.4 sample payload",
    )
    assert denied.status_code == 403

    # Enable cloud uploads (as on GCP Cloud Run)
    monkeypatch.setenv("VAULTGRAPH_CLOUD_UPLOADS", "true")
    monkeypatch.setenv("VAULTGRAPH_GCS_BUCKET", "test-vaultgraph-uploads")
    st_on = client.get("/context-control/api/v1/status", headers=LOCAL_HEADERS).json()
    assert st_on["cloudStorageEnabled"] is True
    assert st_on["cloudStorageBucket"] == "test-vaultgraph-uploads"

    payload = b"%PDF-1.4 cloud persisted document"
    up = client.post(
        "/context-control/api/v1/library-files/f-cloud-1/blob",
        params={
            "name": "Acme_Contract.pdf",
            "folder": "business",
            "folderName": "Business",
            "sensitivity": "confidential",
            "access": "mcp",
        },
        headers={**LOCAL_HEADERS, "X-Context-Control": "upload", "Content-Type": "application/pdf"},
        content=payload,
    )
    assert up.status_code == 200
    assert up.json()["storedInCloud"] is True
    assert up.json()["size"] == len(payload)

    # List & download back
    listed = client.get("/context-control/api/v1/library-files", headers=LOCAL_HEADERS).json()
    assert len(listed) == 1
    assert listed[0]["id"] == "f-cloud-1"
    assert listed[0]["name"] == "Acme_Contract.pdf"
    assert listed[0]["storedInCloud"] is True

    dl = client.get("/context-control/api/v1/library-files/f-cloud-1/blob", headers=LOCAL_HEADERS)
    assert dl.status_code == 200
    assert dl.content == payload
    kg.close()

    # Simulate Cloud Run cold restart (fresh SQLite DB, same mounted GCS vault_dir)
    client2, kg2 = _make_client(tmp_path / "run2")
    listed_after_restart = client2.get("/context-control/api/v1/library-files", headers=LOCAL_HEADERS).json()
    assert len(listed_after_restart) == 1
    assert listed_after_restart[0]["id"] == "f-cloud-1"
    dl2 = client2.get("/context-control/api/v1/library-files/f-cloud-1/blob", headers=LOCAL_HEADERS)
    assert dl2.status_code == 200
    assert dl2.content == payload

    # Delete removes both metadata and blob from mounted bucket
    del_resp = client2.delete("/context-control/api/v1/library-files/f-cloud-1", headers=LOCAL_HEADERS)
    assert del_resp.status_code == 200
    assert client2.get("/context-control/api/v1/library-files", headers=LOCAL_HEADERS).json() == []
    assert client2.get("/context-control/api/v1/library-files/f-cloud-1/blob", headers=LOCAL_HEADERS).status_code == 404
    kg2.close()
