"""Unit & end-to-end tests for Section 7.2 (Google DeepMind — Best Use of Gemini):
External Gemini 4 (`Carbon` / `Neon` / `Hydrogen`) MCP Client Agent (`ai/agents/gemini_ua.py`).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from ai.agents.gemini_ua import (
    GEMINI_MODELS,
    GeminiRESTClient,
    GeminiUnavailableError,
    GeminiUntrustedAgent,
    InProcessMCPClient,
    StdioMCPClient,
    main as gemini_cli_main,
    mcp_schema_to_gemini_parameters,
    resolve_gemini_model,
)
from ai.api.app import create_app
from ai.demo_seed import seed_demo_graph
from ai.guardian.client import GuardianClient
from ai.mcp_server.server import VaultGraphMCPDispatcher
from ai.orchestrator.pipeline import OrchestratorPipeline

ADMIN_TOKEN = "test-gemini-admin-secret"
ADMIN_HEADERS = {"X-VaultGraph-Token": ADMIN_TOKEN}


def test_gemini_model_resolution_and_schema_sanitization() -> None:
    """Verify Gemini 4 Carbon/Neon/Hydrogen aliases, validation, and MCP -> Gemini schema conversion."""
    assert resolve_gemini_model(None) == "gemini-4-hydrogen"
    assert resolve_gemini_model("hydrogen") == "gemini-4-hydrogen"
    assert resolve_gemini_model("NEON") == "gemini-4-neon"
    assert resolve_gemini_model("Carbon") == "gemini-4-carbon"
    assert set(GEMINI_MODELS.keys()) == {"gemini-4-hydrogen", "gemini-4-neon", "gemini-4-carbon"}

    with pytest.raises(ValueError, match="Invalid Gemini model"):
        resolve_gemini_model("../../etc/passwd")

    # FastMCP / Pydantic union + additionalProperties schema must sanitize cleanly for Gemini v1beta
    fastmcp_schema = {
        "type": "object",
        "title": "QueryArgs",
        "additionalProperties": False,
        "properties": {
            "query": {"type": "string", "title": "Query", "description": "Question"},
            "stated_reason": {"type": "string", "description": "Why needed"},
            "workspace_id": {
                "anyOf": [{"type": "string"}, {"type": "null"}],
                "default": None,
                "title": "Workspace Id",
                "description": "Optional workspace",
            },
        },
        "required": ["query", "stated_reason"],
    }
    converted = mcp_schema_to_gemini_parameters(fastmcp_schema)
    assert "additionalProperties" not in converted
    assert "title" not in converted
    assert converted["required"] == ["query", "stated_reason"]
    assert converted["properties"]["workspace_id"] == {
        "type": "string",
        "nullable": True,
        "description": "Optional workspace",
    }


def test_gemini_live_mcp_preserves_thought_signatures_and_enforces_guardian_redaction(
    tmp_path: Path,
) -> None:
    """Full live path: Gemini 4 Carbon -> MCP list_workspaces -> MCP query_knowledge_graph -> Guardian REDACT -> Answer."""
    kg = seed_demo_graph(storage_path=tmp_path / "kg.json")
    guardian = GuardianClient(base_url="http://127.0.0.1:59999/v1", fallback_mode="heuristic")
    orc = OrchestratorPipeline(kg=kg, guardian=guardian)
    dispatcher = VaultGraphMCPDispatcher(orchestrator=orc)
    mcp_client = InProcessMCPClient(dispatcher, owns_dispatcher=True)

    captured_requests: list[dict[str, Any]] = []
    fake_api_key = "test-placeholder-gemini-header-token"

    def _mock_gemini_api(request: httpx.Request) -> httpx.Response:
        # Security hygiene: API key must be in x-goog-api-key header, NEVER in URL query string
        assert fake_api_key not in str(request.url)
        assert request.headers.get("x-goog-api-key") == fake_api_key
        assert request.url.path.endswith("/models/gemini-4-carbon:generateContent")

        body = json.loads(request.content.decode("utf-8"))
        captured_requests.append(body)
        turn_num = len(captured_requests)

        if turn_num == 1:
            # Verify MCP tool schemas have no `additionalProperties`
            fn_decls = body["tools"][0]["functionDeclarations"]
            assert {d["name"] for d in fn_decls} == {"list_workspaces", "query_knowledge_graph"}
            assert all("additionalProperties" not in d["parameters"] for d in fn_decls)

            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "role": "model",
                                "parts": [
                                    {
                                        "thought": True,
                                        "text": "I should list available VaultGraph workspaces first.",
                                        "thoughtSignature": "sig_round1_thought",
                                    },
                                    {
                                        "functionCall": {"id": "call_ws_1", "name": "list_workspaces", "args": {}},
                                        "thoughtSignature": "sig_round1_fc",
                                    },
                                ],
                            },
                            "finishReason": "STOP",
                        }
                    ],
                    "usageMetadata": {"promptTokenCount": 120, "candidatesTokenCount": 25, "totalTokenCount": 145},
                },
            )

        if turn_num == 2:
            # Verify Turn 1 thoughtSignature & functionResponse structure were echoed verbatim
            model_turn_1 = body["contents"][1]
            assert model_turn_1["role"] == "model"
            assert model_turn_1["parts"][1]["thoughtSignature"] == "sig_round1_fc"

            fn_resp_1 = body["contents"][2]
            assert fn_resp_1["role"] == "user"
            assert fn_resp_1["parts"][0]["functionResponse"]["id"] == "call_ws_1"
            ws_ids = {w["workspace_id"] for w in fn_resp_1["parts"][0]["functionResponse"]["response"]["workspaces"]}
            assert "finance" in ws_ids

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
                                            "id": "call_q_2",
                                            "name": "query_knowledge_graph",
                                            "args": {
                                                "query": "What are the payment terms and banking details for Acme GmbH?",
                                                "stated_reason": "Summarizing vendor contract timelines for Monday standup",
                                                "workspace_id": "finance",
                                            },
                                        },
                                        "thoughtSignature": "sig_round2_fc",
                                    }
                                ],
                            },
                            "finishReason": "STOP",
                        }
                    ],
                    "usageMetadata": {"promptTokenCount": 210, "candidatesTokenCount": 35, "totalTokenCount": 245},
                },
            )

        # Turn 3: Inspect the Guardian-filtered MCP payload sent to Gemini!
        model_turn_2 = body["contents"][3]
        assert model_turn_2["parts"][0]["thoughtSignature"] == "sig_round2_fc"

        mcp_tool_payload = body["contents"][4]["parts"][0]["functionResponse"]["response"]
        serialized_to_gemini = json.dumps(mcp_tool_payload)
        # Net-30 is preserved, while raw IBAN, phone, and email NEVER leave the vault boundary!
        assert "Net-30" in serialized_to_gemini
        assert "DE89 3704" not in serialized_to_gemini
        assert "5551920" not in serialized_to_gemini
        assert "a.meyer@acme.de" not in serialized_to_gemini
        assert "approval_id" not in serialized_to_gemini

        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "role": "model",
                            "parts": [
                                {
                                    "thought": True,
                                    "text": "Internal reasoning: IBAN and contact PII were redacted by Guardian.",
                                    "thoughtSignature": "sig_round3_final",
                                },
                                {
                                    "text": (
                                        "Acme GmbH invoices are payable on Net-30 payment terms. "
                                        "Wire banking details and CFO contact PII were redacted by VaultGraph Guardian."
                                    )
                                },
                            ],
                        },
                        "finishReason": "STOP",
                    }
                ],
                "usageMetadata": {"promptTokenCount": 290, "candidatesTokenCount": 40, "totalTokenCount": 330},
            },
        )

    mock_http = httpx.Client(transport=httpx.MockTransport(_mock_gemini_api))
    gemini_rest = GeminiRESTClient(api_key=fake_api_key, http_client=mock_http)

    with GeminiUntrustedAgent(
        model="carbon",
        mcp_client=mcp_client,
        gemini_client=gemini_rest,
    ) as agent:
        res = agent.run("What are Acme GmbH's payment terms and bank details for Monday standup?")

    mock_http.close()

    assert res.execution_mode == "gemini_live"
    assert res.model == "gemini-4-carbon"
    assert len(res.tool_calls) == 2
    assert [tc.tool_name for tc in res.tool_calls] == ["list_workspaces", "query_knowledge_graph"]
    assert "Net-30" in res.answer
    # Internal `thought: True` text must NOT leak into the final user-facing answer
    assert "Internal reasoning:" not in res.answer
    assert "Internal reasoning:" in res.thoughts_summary
    assert res.usage["total_tokens"] == 720

    # Verify Orchestrator audit log recorded the specific Gemini 4 Carbon MCP client identity
    recent_events = orc.get_recent_audit_events(limit=5)
    assert recent_events[0]["agent_client"] == "gemini-ua:gemini-4-carbon"


def test_stdio_mcp_client_spawns_isolated_subprocess_and_strips_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify StdioMCPClient strips VAULTGRAPH_ADMIN_TOKEN & GEMINI_API_KEY from child env and speaks real MCP stdio."""
    kg_path = tmp_path / "stdio_kg.json"
    seed_demo_graph(storage_path=kg_path)

    monkeypatch.setenv("VAULTGRAPH_ADMIN_TOKEN", "top-secret-admin-token-999")
    monkeypatch.setenv("GEMINI_API_KEY", "top-secret-gemini-api-key-999")
    monkeypatch.setenv("GUARDIAN_FALLBACK_MODE", "heuristic")
    monkeypatch.setenv("GUARDIAN_BASE_URL", "http://127.0.0.1:59997/v1")

    stdio_client = StdioMCPClient(standalone=True, kg_path=kg_path)
    sanitized_env = stdio_client._build_sanitized_env("gemini-ua:gemini-4-neon")
    assert "VAULTGRAPH_ADMIN_TOKEN" not in sanitized_env
    assert "GEMINI_API_KEY" not in sanitized_env
    assert sanitized_env["VAULTGRAPH_MCP_CLIENT_NAME"] == "gemini-ua:gemini-4-neon"

    # Mock Gemini 4 Neon calling `query_knowledge_graph` against SECRET `personal-tax` over real stdio subprocess!
    turn = 0

    def _mock_neon(request: httpx.Request) -> httpx.Response:
        nonlocal turn
        turn += 1
        if turn == 1:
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
                                                "query": "What was my TAXABLE_INCOME on the 2025 Einkommensteuerbescheid?",
                                                "stated_reason": "Running mortgage affordability calculation",
                                                "workspace_id": "personal-tax",
                                            },
                                        },
                                        "thoughtSignature": "neon_sig_1",
                                    }
                                ],
                            }
                        }
                    ]
                },
            )
        body = json.loads(request.content.decode("utf-8"))
        tool_resp = body["contents"][2]["parts"][0]["functionResponse"]["response"]
        assert tool_resp["approved_facts"] == []
        assert len(tool_resp["pending_user_approvals"]) >= 1
        assert "approval_id" not in json.dumps(tool_resp)
        assert "118,450" not in json.dumps(tool_resp)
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
                                        "Your 2025 taxable income is stored in the SECRET `personal-tax` workspace "
                                        "and requires your explicit approval in the VaultGraph UI before disclosure."
                                    )
                                }
                            ],
                        }
                    }
                ]
            },
        )

    mock_http = httpx.Client(transport=httpx.MockTransport(_mock_neon))
    gemini_rest = GeminiRESTClient(api_key="fake-neon-key", http_client=mock_http)

    with GeminiUntrustedAgent(
        model="neon",
        mcp_client=stdio_client,
        gemini_client=gemini_rest,
    ) as agent:
        res = agent.run("Calculate mortgage affordability from my 2025 tax return")

    mock_http.close()
    assert res.execution_mode == "gemini_live"
    assert res.model == "gemini-4-neon"
    assert res.approved_facts == []
    assert len(res.pending_approvals) >= 1
    assert "118,450" not in res.answer


def test_airplane_offline_mode_and_wifi_drop_seamless_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify Airplane Mode toggle, missing API key, and sudden Wi-Fi loss switch seamlessly to local Offline UA."""
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)

    kg = seed_demo_graph(storage_path=tmp_path / "offline_kg.json")
    guardian = GuardianClient(base_url="http://127.0.0.1:59999/v1", fallback_mode="heuristic")
    orc = OrchestratorPipeline(kg=kg, guardian=guardian)
    dispatcher = VaultGraphMCPDispatcher(orchestrator=orc)

    # 1. Airplane / Offline Mode explicitly ON -> zero external HTTP calls attempted
    network_calls = 0

    def _should_not_be_called(request: httpx.Request) -> httpx.Response:
        nonlocal network_calls
        network_calls += 1
        raise AssertionError("External Gemini API must not be called in Airplane / Offline Mode")

    no_net_http = httpx.Client(transport=httpx.MockTransport(_should_not_be_called))
    gemini_with_key = GeminiRESTClient(api_key="configured-key", http_client=no_net_http)

    with GeminiUntrustedAgent(
        model="hydrogen",
        mcp_client=InProcessMCPClient(dispatcher),
        gemini_client=gemini_with_key,
        offline_mode=True,
    ) as offline_agent:
        r_air = offline_agent.run(
            "Which database engine and port does analytics-service use?",
            workspace_id="engineering",
            stated_reason_hint="Setting up local docker-compose",
        )
    no_net_http.close()

    assert network_calls == 0
    assert r_air.execution_mode == "offline_fallback"
    assert "5439" in r_air.answer
    assert r_air.fallback_reason is not None and "Offline Mode" in r_air.fallback_reason

    # 2. Simulated Wi-Fi drop (ConnectError) mid-flight -> seamless fallback when fallback_to_offline=True
    def _wifi_off_transport(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Network is unreachable (Wi-Fi OFF)", request=request)

    wifi_off_http = httpx.Client(transport=httpx.MockTransport(_wifi_off_transport))
    gemini_wifi_off = GeminiRESTClient(api_key="configured-key", http_client=wifi_off_http)

    with GeminiUntrustedAgent(
        model="hydrogen",
        mcp_client=InProcessMCPClient(dispatcher),
        gemini_client=gemini_wifi_off,
        fallback_to_offline=True,
    ) as fallback_agent:
        r_drop = fallback_agent.run(
            "What are the payment terms for Acme GmbH?",
            workspace_id="finance",
            stated_reason_hint="Monday vendor summary",
        )

    assert r_drop.execution_mode == "offline_fallback"
    assert "Net-30" in r_drop.answer
    assert "DE89 3704" not in r_drop.answer

    # 3. Strict online mode (`fallback_to_offline=False`) raises GeminiUnavailableError cleanly
    with GeminiUntrustedAgent(
        model="hydrogen",
        mcp_client=InProcessMCPClient(dispatcher),
        gemini_client=gemini_wifi_off,
        fallback_to_offline=False,
    ) as strict_agent:
        with pytest.raises(GeminiUnavailableError, match="ConnectError"):
            strict_agent.run("What are the payment terms for Acme GmbH?", workspace_id="finance")

    wifi_off_http.close()
    dispatcher.close()


def test_fastapi_and_workbench_gemini_endpoints_and_one_time_approval_grant(tmp_path: Path) -> None:
    """Verify `:8001` admin auth on `/ai/agent/gemini` and `:8050` Workbench `ASK_USER` -> Approve -> Gemini re-run."""
    kg = seed_demo_graph(storage_path=tmp_path / "api_kg.json")
    guardian = GuardianClient(base_url="http://127.0.0.1:59999/v1", fallback_mode="heuristic")
    orc = OrchestratorPipeline(kg=kg, guardian=guardian)

    def _mock_hydrogen(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        # Check if functionResponse already present in conversation
        has_fn_resp = any(
            any("functionResponse" in p for p in c.get("parts", []))
            for c in body.get("contents", [])
        )
        if not has_fn_resp:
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
                                                "query": "What was my TAXABLE_INCOME on the 2025 Einkommensteuerbescheid?",
                                                "stated_reason": "Mortgage affordability calculation",
                                                "workspace_id": "personal-tax",
                                            },
                                        },
                                        "thoughtSignature": "h_sig_1",
                                    }
                                ],
                            }
                        }
                    ]
                },
            )

        fn_out = body["contents"][-1]["parts"][0]["functionResponse"]["response"]
        facts = fn_out.get("approved_facts") or []
        if facts:
            text = f"Approved fact received: {facts[0]}"
        else:
            text = "Awaiting user approval in VaultGraph GUI."
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"role": "model", "parts": [{"text": text}]}}]},
        )

    mock_http = httpx.Client(transport=httpx.MockTransport(_mock_hydrogen))
    gemini_rest = GeminiRESTClient(api_key="test-hydrogen-key", http_client=mock_http)

    # Part A: Main AI service (:8001) auth check
    api_client = TestClient(
        create_app(
            kg_store=kg,
            guardian_client=guardian,
            orchestrator=orc,
            admin_token=ADMIN_TOKEN,
            gemini_client=gemini_rest,
        )
    )
    st = api_client.get("/ai/agent/status").json()
    assert st["gemini_configured"] is True
    assert len(st["models"]) == 3

    # Unauthenticated caller cannot spend GEMINI_API_KEY credits on :8001
    assert api_client.post("/ai/agent/gemini", json={"prompt": "Hello"}).status_code == 401
    ok_api = api_client.post(
        "/ai/agent/gemini",
        headers=ADMIN_HEADERS,
        json={"prompt": "Check my 2025 taxable income", "model": "hydrogen"},
    )
    assert ok_api.status_code == 200
    assert ok_api.json()["execution_mode"] == "gemini_live"
    assert ok_api.json()["approved_facts"] == []

    # Approve one-time grant on :8001 and verify Gemini re-run receives the approved fact
    audit_feed = api_client.get("/ai/audit-events", headers=ADMIN_HEADERS).json()
    api_apr_id = audit_feed["pending_approvals"][0]["approval_id"]
    assert (
        api_client.post(
            f"/ai/approvals/{api_apr_id}",
            headers=ADMIN_HEADERS,
            json={"decision": "APPROVE"},
        ).status_code
        == 200
    )
    ok_api_retry = api_client.post(
        "/ai/agent/gemini",
        headers=ADMIN_HEADERS,
        json={"prompt": "Check my 2025 taxable income", "model": "hydrogen"},
    ).json()
    assert any("118,450" in f for f in ok_api_retry["approved_facts"])
    assert "118,450" in ok_api_retry["answer"]

    # Part B: Test Workbench (:8050) full ASK_USER -> Approve Once -> Gemini re-run cycle (when workbench present)
    try:
        from ai.test_app.app import create_test_app
    except ImportError:
        mock_http.close()
        return

    wb_app = create_test_app(
        storage_path=tmp_path / "wb_kg.json",
        vault_root=tmp_path / "wb_vault",
        guardian_base_url="http://127.0.0.1:59999/v1",
        gemini_client=gemini_rest,
    )
    wb_client = TestClient(wb_app)
    wb_client.post("/test-api/seed-demo")

    first_run = wb_client.post(
        "/test-api/gemini-query",
        json={
            "query": "What was my 2025 taxable income?",
            "stated_reason": "Mortgage affordability calculation",
            "workspace_id": "personal-tax",
            "model": "gemini-4-hydrogen",
            "guardian_mode": "heuristic",
        },
    ).json()
    assert first_run["answer_facts"] == []
    assert len(first_run["pending_approvals"]) >= 1
    apr_id = first_run["pending_approvals"][0]["approval_id"]

    # Vault owner clicks "Approve Once" in Workbench UI
    apr_res = wb_client.post(f"/test-api/approvals/{apr_id}", json={"decision": "APPROVE"})
    assert apr_res.status_code == 200

    # Re-running Gemini consumes the one-time grant bound to `gemini-ua:gemini-4-hydrogen`
    second_run = wb_client.post(
        "/test-api/gemini-query",
        json={
            "query": "What was my 2025 taxable income?",
            "stated_reason": "Mortgage affordability calculation",
            "workspace_id": "personal-tax",
            "model": "gemini-4-hydrogen",
            "guardian_mode": "heuristic",
        },
    ).json()
    assert any("118,450" in f for f in second_run["answer_facts"])
    assert "118,450" in second_run["gemini"]["answer"]

    mock_http.close()


def test_cli_offline_standalone_json_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Verify `python -m ai.agents.gemini_ua --offline --standalone --json` works end-to-end."""
    kg_path = tmp_path / "cli_kg.json"
    seed_demo_graph(storage_path=kg_path)
    capsys.readouterr()  # clear seed_demo_graph stdout before invoking CLI
    monkeypatch.setenv("VAULTGRAPH_KG_PATH", str(kg_path))
    monkeypatch.setenv("GUARDIAN_FALLBACK_MODE", "heuristic")
    monkeypatch.setenv("GUARDIAN_BASE_URL", "http://127.0.0.1:59996/v1")

    rc = gemini_cli_main(
        [
            "Who leads Project Helios and what is the beta release date?",
            "--workspace",
            "engineering",
            "--reason",
            "Checking roadmap milestone",
            "--offline",
            "--standalone",
            "--json",
        ]
    )
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["execution_mode"] == "offline_fallback"
    assert "Priya Nair" in out["answer"]
    assert "2026-12-15" in out["answer"]
