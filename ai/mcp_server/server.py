"""VaultGraph MCP Server (`list_workspaces` & `query_knowledge_graph`).

Supports:
1. Official `mcp` Python SDK (`FastMCP`) when installed (`uv sync --extra mcp`).
2. Built-in zero-dependency MCP JSON-RPC 2.0 `stdio` transport so Claude Desktop, Cursor, or any
   local MCP client works immediately out of the box without extra dependencies.

Architecture note (single-writer / single-approval store):
  By default, the MCP server proxies over localhost HTTP to the running `ai.api.app` service
  (`VAULTGRAPH_AI_URL`, default `http://127.0.0.1:8001`) so `kg_state.json`, live GUI graph
  highlights, and `ASK_USER` approvals share one authoritative process.
  Read-only standalone in-process mode is only used when an explicit `orchestrator` instance is
  injected (e.g. unit tests) or `VAULTGRAPH_MCP_STANDALONE=true` is set.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import httpx

from ai.guardian.client import GuardianClient
from ai.kg.store import KnowledgeGraphStore
from ai.orchestrator.pipeline import OrchestratorPipeline

MCP_PROTOCOL_VERSION = "2024-11-05"
DEFAULT_AI_SERVICE_URL = "http://127.0.0.1:8001"
DEFAULT_WORKBENCH_AI_URL = "http://127.0.0.1:8050"

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "list_workspaces",
        "description": (
            "List available local VaultGraph workspaces/sandboxes enabled for MCP access, "
            "including their high-level description and default sensitivity tier."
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
            "each candidate fact is evaluated locally by the VaultGraph Guardian SLM for relevance "
            "and sensitivity before being returned, redacted, or escalated for user approval."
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
            kg_path = Path(os.getenv("VAULTGRAPH_KG_PATH", "./data/kg_state.json"))
            kg = KnowledgeGraphStore(storage_path=kg_path)
            self.orchestrator = OrchestratorPipeline(kg=kg, guardian=GuardianClient())
        else:
            env_url = os.getenv("VAULTGRAPH_AI_URL", "").strip()
            self.ai_service_url = (env_url or DEFAULT_AI_SERVICE_URL).rstrip("/")
            self.orchestrator = None
            self._allow_workbench_fallback = not bool(env_url)

        configured_client = (agent_client or os.getenv("VAULTGRAPH_MCP_CLIENT_NAME", "")).strip()
        self.agent_client = configured_client[:128] if configured_client else "mcp-client"
        self._http = httpx.Client(timeout=httpx.Timeout(30.0, connect=2.0))

    def close(self) -> None:
        self._http.close()

    def _proxy_json(self, method: str, path: str, *, timeout: float | None = None, **kwargs: Any) -> dict[str, Any]:
        req_kwargs = dict(kwargs)
        if timeout is not None:
            req_kwargs["timeout"] = timeout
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
                f"VaultGraph AI service unreachable at {self.ai_service_url}. "
                f"Start `python -m ai.api.app` or set VAULTGRAPH_AI_URL ({exc})."
            ) from exc

    def list_workspaces(self) -> dict[str, Any]:
        if self.ai_service_url:
            return self._proxy_json("GET", "/ai/workspaces", params={"mcp_only": "true"}, timeout=5.0)
        assert self.orchestrator is not None
        self.orchestrator.kg.load()
        return {"workspaces": self.orchestrator.kg.list_mcp_workspaces()}

    def query_knowledge_graph(
        self,
        query: str,
        stated_reason: str,
        workspace_id: str | None = None,
    ) -> dict[str, Any]:
        if self.ai_service_url:
            raw = self._proxy_json(
                "POST",
                "/ai/query",
                json={
                    "query": query,
                    "stated_reason": stated_reason,
                    "workspace_id": workspace_id,
                    "agent_client": self.agent_client,
                },
            )
        else:
            assert self.orchestrator is not None
            self.orchestrator.kg.load()
            raw = self.orchestrator.query(
                query=query,
                stated_reason=stated_reason,
                workspace_id=workspace_id,
                agent_client=self.agent_client,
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
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "vaultgraph-mcp", "version": "0.1.0"},
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {}}

        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOL_DEFINITIONS}}

        if method == "tools/call":
            tool_name = params.get("name")
            args = params.get("arguments") or {}
            try:
                if tool_name == "list_workspaces":
                    payload = self.list_workspaces()
                elif tool_name == "query_knowledge_graph":
                    if not args.get("query") or not args.get("stated_reason"):
                        raise ValueError("Both `query` and `stated_reason` are required.")
                    payload = self.query_knowledge_graph(
                        query=str(args["query"]),
                        stated_reason=str(args["stated_reason"]),
                        workspace_id=args.get("workspace_id"),
                    )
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
    for raw_line in sys.stdin:
        line = raw_line.strip()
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
        def query_knowledge_graph(query: str, stated_reason: str, workspace_id: str | None = None) -> str:
            """Query private VaultGraph facts gated by the local Distil Labs Guardian SLM."""
            res = dispatcher.query_knowledge_graph(
                query=query,
                stated_reason=stated_reason,
                workspace_id=workspace_id,
            )
            return json.dumps(res, indent=2, ensure_ascii=False)

        mcp.run()
    except ImportError:
        run_stdio_jsonrpc(dispatcher)


if __name__ == "__main__":
    run_mcp_server()
