"""VaultGraph MCP Server (`list_workspaces` & `query_knowledge_graph`).

Supports:
1. Official `mcp` Python SDK (`FastMCP`) when installed (`uv sync --extra mcp`).
2. Built-in zero-dependency MCP JSON-RPC 2.0 `stdio` transport so Claude Desktop, Cursor, or any
   local MCP client works immediately out of the box without extra dependencies.

Supports per-user identity (`VAULTGRAPH_USER_TOKEN`), customer/case hard scoping (`customer_id`,
`case_id`), and session-consistent pseudonymization (`session_id`).
"""
from __future__ import annotations

import json
import os
import sys
import uuid
from collections import deque
from typing import Any

import httpx

from ai.guardian.client import GuardianClient
from ai.kg.store import KnowledgeGraphStore, UserRecord, default_storage_path
from ai.orchestrator.pipeline import OrchestratorPipeline

MCP_PROTOCOL_VERSION = "2024-11-05"

# Same bounds as the HTTP API's `QueryRequest`
MAX_QUERY_CHARS = 2000
MAX_REASON_CHARS = 2000
MAX_SCOPE_ID_CHARS = 128
MAX_JSONRPC_LINE_BYTES = 256 * 1024
MAX_REMEMBERED_REDEMPTION_TOKENS = 32


def _required_str(args: dict[str, Any], key: str, max_len: int) -> str:
    val = args.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ValueError(f"`{key}` must be a non-empty string.")
    if len(val) > max_len:
        raise ValueError(f"`{key}` exceeds {max_len} characters.")
    return val


def _optional_str(args: dict[str, Any], key: str, max_len: int = MAX_SCOPE_ID_CHARS) -> str | None:
    val = args.get(key)
    if val is None:
        return None
    if not isinstance(val, str):
        raise ValueError(f"`{key}` must be a string.")
    if len(val) > max_len:
        raise ValueError(f"`{key}` exceeds {max_len} characters.")
    return val


def validate_query_arguments(args: Any) -> dict[str, str | None]:
    """Validate `query_knowledge_graph` arguments before any conversion or orchestration."""
    if not isinstance(args, dict):
        raise ValueError("Tool arguments must be an object.")
    return {
        "query": _required_str(args, "query", MAX_QUERY_CHARS),
        "stated_reason": _required_str(args, "stated_reason", MAX_REASON_CHARS),
        "workspace_id": _optional_str(args, "workspace_id"),
        "customer_id": _optional_str(args, "customer_id"),
        "case_id": _optional_str(args, "case_id"),
        "session_id": _optional_str(args, "session_id"),
    }
DEFAULT_AI_SERVICE_URL = "http://127.0.0.1:8001"
DEFAULT_WORKBENCH_AI_URL = "http://127.0.0.1:8050"

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "list_workspaces",
        "description": (
            "List available local VaultGraph workspaces/sandboxes enabled for MCP access for the "
            "current user, including their description, sensitivity tier, and privacy mode."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "query_knowledge_graph",
        "description": (
            "Query the user's private VaultGraph Knowledge Graph. Raw files are never exposed; "
            "results are strictly scoped to the requested workspace/customer/case and evaluated "
            "by the local VaultGraph Guardian SLM and sandbox privacy policy before returning."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Specific factual question or entity lookup.",
                },
                "stated_reason": {
                    "type": "string",
                    "description": "Clear explanation of why this fact is required for the user's current task.",
                },
                "workspace_id": {
                    "type": "string",
                    "description": "Optional target workspace ID from list_workspaces().",
                },
                "customer_id": {
                    "type": "string",
                    "description": "Optional customer/client ID to hard-scope retrieval exclusively to that client.",
                },
                "case_id": {
                    "type": "string",
                    "description": "Optional case/matter ID to hard-scope retrieval exclusively to that case.",
                },
                "session_id": {
                    "type": "string",
                    "description": "Optional conversation session ID for consistent anonymization stand-ins.",
                },
            },
            "required": ["query", "stated_reason"],
            "additionalProperties": False,
        },
    },
]


class VaultGraphMCPDispatcher:
    """Executes VaultGraph MCP tools via HTTP proxy to `:8001` (default) or injected in-process orchestrator."""

    def __init__(
        self,
        orchestrator: OrchestratorPipeline | None = None,
        ai_service_url: str | None = None,
        agent_client: str | None = None,
        user_token: str | None = None,
        session_id: str | None = None,
    ) -> None:
        standalone = os.getenv("VAULTGRAPH_MCP_STANDALONE", "").strip().lower() in {"1", "true", "yes"}
        self._allow_workbench_fallback = False
        if orchestrator is not None:
            self.orchestrator: OrchestratorPipeline | None = orchestrator
            self.ai_service_url = ""
        elif ai_service_url is not None:
            self.ai_service_url = ai_service_url.rstrip("/")
            self.orchestrator = None
        elif standalone:
            self.ai_service_url = ""
            kg = KnowledgeGraphStore(storage_path=default_storage_path())
            self.orchestrator = OrchestratorPipeline(kg=kg, guardian=GuardianClient())
        else:
            env_url = os.getenv("VAULTGRAPH_AI_URL", "").strip()
            self.ai_service_url = (env_url or DEFAULT_AI_SERVICE_URL).rstrip("/")
            self.orchestrator = None
            self._allow_workbench_fallback = not bool(env_url)

        configured_client = (agent_client or os.getenv("VAULTGRAPH_MCP_CLIENT_NAME", "")).strip()
        self.agent_client = configured_client[:128] if configured_client else "mcp-client"
        self.user_token = (user_token if user_token is not None else os.getenv("VAULTGRAPH_USER_TOKEN", "")).strip()
        self.default_session_id = (session_id or f"mcp_{uuid.uuid4().hex[:10]}").strip()
        # Redemption capabilities issued to this client session; never shown to the Untrusted Agent
        self._redemption_tokens: deque[str] = deque(maxlen=MAX_REMEMBERED_REDEMPTION_TOKENS)
        self._http = httpx.Client(timeout=httpx.Timeout(30.0, connect=2.0))

    @property
    def redemption_tokens(self) -> list[str]:
        return list(self._redemption_tokens)

    def remember_redemption_tokens(self, tokens: list[str]) -> None:
        for tok in tokens:
            if isinstance(tok, str) and tok and tok not in self._redemption_tokens:
                self._redemption_tokens.append(tok)

    def _require_orchestrator(self) -> OrchestratorPipeline:
        if self.orchestrator is None:
            raise RuntimeError("No in-process orchestrator is configured for this MCP dispatcher.")
        return self.orchestrator

    def close(self) -> None:
        self._http.close()

    def _resolve_inprocess_user(self) -> UserRecord | None:
        orchestrator = self._require_orchestrator()
        req_auth = os.getenv("VAULTGRAPH_REQUIRE_USER_AUTH", "").strip().lower() in {"1", "true", "yes", "on"}
        if self.user_token:
            user = orchestrator.kg.authenticate_user_token(self.user_token)
            if user is None:
                raise PermissionError("Invalid or inactive VAULTGRAPH_USER_TOKEN.")
            return user
        if req_auth:
            raise PermissionError("User authentication is required (set VAULTGRAPH_USER_TOKEN).")
        return None

    def _proxy_json(self, method: str, path: str, *, timeout: float | None = None, **kwargs: Any) -> dict[str, Any]:
        req_kwargs = dict(kwargs)
        if timeout is not None:
            req_kwargs["timeout"] = timeout
        if self.user_token:
            headers = dict(req_kwargs.get("headers") or {})
            headers["X-VaultGraph-User-Token"] = self.user_token
            req_kwargs["headers"] = headers
        try:
            resp = self._http.request(method, f"{self.ai_service_url}{path}", **req_kwargs)
            resp.raise_for_status()
            return resp.json()
        except httpx.ConnectError as primary_exc:
            if self._allow_workbench_fallback:
                try:
                    wb_resp = self._http.request(method, f"{DEFAULT_WORKBENCH_AI_URL}{path}", **req_kwargs)
                    wb_resp.raise_for_status()
                    return wb_resp.json()
                except httpx.HTTPError:
                    pass
            raise RuntimeError(
                f"VaultGraph AI service unreachable at {self.ai_service_url} "
                f"(and dev workbench {DEFAULT_WORKBENCH_AI_URL}). "
                f"Start `python -m ai.api.app` or `python -m ai.test_app.app` ({primary_exc})."
            ) from primary_exc
        except httpx.HTTPError as exc:
            raise RuntimeError(
                f"VaultGraph AI service request failed at {self.ai_service_url}{path}: {exc}"
            ) from exc

    def list_workspaces(self) -> dict[str, Any]:
        if self.ai_service_url:
            return self._proxy_json("GET", "/ai/workspaces", params={"mcp_only": "true"}, timeout=5.0)
        orchestrator = self._require_orchestrator()
        orchestrator.kg.load()
        user = self._resolve_inprocess_user()
        return {"workspaces": orchestrator.kg.list_mcp_workspaces(user=user)}

    def query_knowledge_graph(
        self,
        query: str,
        stated_reason: str,
        workspace_id: str | None = None,
        customer_id: str | None = None,
        case_id: str | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        validate_query_arguments(
            {
                "query": query,
                "stated_reason": stated_reason,
                "workspace_id": workspace_id,
                "customer_id": customer_id,
                "case_id": case_id,
                "session_id": session_id,
            }
        )
        eff_session = (session_id or self.default_session_id).strip()
        if self.ai_service_url:
            raw = self._proxy_json(
                "POST",
                "/ai/query",
                json={
                    "query": query,
                    "stated_reason": stated_reason,
                    "workspace_id": workspace_id,
                    "customer_id": customer_id,
                    "case_id": case_id,
                    "session_id": eff_session,
                    "agent_client": self.agent_client,
                    "redemption_tokens": self.redemption_tokens,
                },
            )
        else:
            orchestrator = self._require_orchestrator()
            orchestrator.kg.load()
            user = self._resolve_inprocess_user()
            raw = orchestrator.query(
                query=query,
                stated_reason=stated_reason,
                workspace_id=workspace_id,
                agent_client=self.agent_client,
                customer_id=customer_id,
                case_id=case_id,
                session_id=eff_session,
                user=user,
                redemption_tokens=self.redemption_tokens,
            )

        self.remember_redemption_tokens(
            [str(p["redemption_token"]) for p in raw.get("pending_approvals", []) if p.get("redemption_token")]
        )

        # NEVER return denied raw facts, internal file paths, or `approval_id` capabilities to the Untrusted Agent
        sanitized_pending = [
            {
                "workspace_id": p.get("workspace_id"),
                "sensitivity": p.get("sensitivity"),
                "message": p.get(
                    "message",
                    "High-sensitivity fact requires user approval in VaultGraph GUI before disclosure.",
                ),
            }
            for p in raw.get("pending_approvals", [])
        ]
        return {
            "request_id": raw["request_id"],
            "session_id": raw.get("session_id", eff_session),
            "approved_facts": raw["answer_facts"],
            "pending_user_approvals": sanitized_pending,
            "redacted_count": sum(1 for ev in raw.get("evaluations", []) if ev["decision"] == "REDACT"),
            "blocked_or_filtered_count": sum(
                1 for ev in raw.get("evaluations", []) if ev["decision"] in {"DENY", "ASK_USER"}
            ),
        }

    def handle_jsonrpc(self, message: dict[str, Any]) -> dict[str, Any] | None:
        method = message.get("method")
        msg_id = message.get("id")
        params = message.get("params") or {}

        # JSON-RPC notifications have no `id` and expect no response
        if msg_id is None:
            return None

        if method == "initialize":
            client_info = params.get("clientInfo")
            if isinstance(client_info, dict):
                raw_name = str(client_info.get("name") or "").strip()
                if raw_name:
                    self.agent_client = raw_name[:128]
            requested_version = params.get("protocolVersion")
            negotiated_version = (
                requested_version.strip()
                if isinstance(requested_version, str) and requested_version.strip()
                else MCP_PROTOCOL_VERSION
            )
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "protocolVersion": negotiated_version,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "vaultgraph-mcp", "version": "0.2.0"},
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {}}

        if method == "resources/list":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {"resources": []}}

        if method == "prompts/list":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {"prompts": []}}

        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOL_DEFINITIONS}}

        if method == "tools/call":
            tool_name = params.get("name")
            args = params.get("arguments") or {}
            try:
                if tool_name == "list_workspaces":
                    payload = self.list_workspaces()
                elif tool_name == "query_knowledge_graph":
                    valid = validate_query_arguments(args)
                    payload = self.query_knowledge_graph(**valid)  # type: ignore[arg-type]
                else:
                    return {
                        "jsonrpc": "2.0",
                        "id": msg_id,
                        "error": {"code": -32601, "message": f"Unknown tool: {tool_name}"},
                    }

                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(payload, indent=2, ensure_ascii=False)}],
                        "isError": False,
                    },
                }
            except Exception as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [{"type": "text", "text": f"Tool execution error: {exc}"}],
                        "isError": True,
                    },
                }

        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }


def run_stdio_jsonrpc(dispatcher: VaultGraphMCPDispatcher) -> None:
    """Standard newline-delimited JSON-RPC 2.0 MCP stdio loop."""
    stdin = sys.stdin.buffer
    while True:
        # Bounded read: never buffer more than one maximum-size message per line
        chunk = stdin.readline(MAX_JSONRPC_LINE_BYTES + 1)
        if not chunk:
            break
        if len(chunk) > MAX_JSONRPC_LINE_BYTES and not chunk.endswith(b"\n"):
            # Discard the rest of the oversized line without accumulating it
            while True:
                rest = stdin.readline(MAX_JSONRPC_LINE_BYTES)
                if not rest or rest.endswith(b"\n"):
                    break
            err = {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Request too large"}}
            sys.stdout.write(json.dumps(err) + "\n")
            sys.stdout.flush()
            continue
        line = chunk.decode("utf-8", errors="replace").strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            err = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
            sys.stdout.write(json.dumps(err) + "\n")
            sys.stdout.flush()
            continue

        resp = dispatcher.handle_jsonrpc(msg)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


def run_mcp_server() -> None:
    dispatcher = VaultGraphMCPDispatcher()
    try:
        from mcp.server.fastmcp import FastMCP  # type: ignore[import-not-found]

        mcp = FastMCP("VaultGraph Local Privacy Gateway")

        @mcp.tool()
        def list_workspaces() -> str:
            """List local VaultGraph workspaces enabled for MCP."""
            return json.dumps(dispatcher.list_workspaces(), indent=2, ensure_ascii=False)

        @mcp.tool()
        def query_knowledge_graph(
            query: str,
            stated_reason: str,
            workspace_id: str | None = None,
            customer_id: str | None = None,
            case_id: str | None = None,
            session_id: str | None = None,
        ) -> str:
            """Query private VaultGraph facts gated by the local Distil Labs Guardian SLM."""
            res = dispatcher.query_knowledge_graph(
                query=query,
                stated_reason=stated_reason,
                workspace_id=workspace_id,
                customer_id=customer_id,
                case_id=case_id,
                session_id=session_id,
            )
            return json.dumps(res, indent=2, ensure_ascii=False)

        mcp.run()
    except ImportError:
        run_stdio_jsonrpc(dispatcher)


if __name__ == "__main__":
    run_mcp_server()
