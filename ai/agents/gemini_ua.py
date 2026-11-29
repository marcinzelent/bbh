"""Google DeepMind Track (ARCHITECTURE.md Section 7.2):
Gemini 4 (`Carbon` / `Neon` / `Hydrogen`) MCP Client Agent acting as the external Untrusted Agent (`UA`).

Trust Boundary & Security Guarantees:
  1. Strictly External to the Vault: Never touches `VAULTGRAPH_VAULT_ROOT`, raw vault files,
     `kg_state.json`, or `VAULTGRAPH_ADMIN_TOKEN`.
  2. Pure MCP Tool Surface: Discovers and invokes only VaultGraph's MCP tools (`list_workspaces`,
     `query_knowledge_graph`). Every retrieved fact is gated locally by the Distil Labs Guardian SLM
     (`ALLOW` / `REDACT` / `ASK_USER` / `DENY`) before crossing the MCP boundary.
  3. Gemini 4 Thought Signatures: Preserves `thoughtSignature` and `thought` parts verbatim across
     multi-turn and parallel `v1beta` `generateContent` function-calling loops.
  4. Seamless Offline / Airplane Mode Compatibility: Toggling offline mode (or losing internet
     connectivity when `fallback_to_offline=True`) switches seamlessly to the local Offline UA
     Playground (`POST /ai/query` / local MCP retrieval) with zero cloud dependency.

CLI Usage:
  python -m ai.agents.gemini_ua "What are Acme GmbH's payment terms and bank details?" --model hydrogen
  python -m ai.agents.gemini_ua "Summarize engineering services and leads" --model carbon --standalone
  python -m ai.agents.gemini_ua --interactive --model neon
  python -m ai.agents.gemini_ua "What database port does analytics-service use?" --offline --standalone
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Literal, Protocol

import httpx

from ai.mcp_server.server import (
    DEFAULT_AI_SERVICE_URL,
    MCP_PROTOCOL_VERSION,
    VaultGraphMCPDispatcher,
)

GEMINI_API_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_GEMINI_MODEL = "gemini-4-hydrogen"

GEMINI_MODELS: dict[str, dict[str, str]] = {
    "gemini-4-hydrogen": {
        "id": "gemini-4-hydrogen",
        "tier": "Hydrogen",
        "label": "Gemini 4 Hydrogen (Fast Agentic & Low-Latency MCP)",
        "description": "Low-latency Gemini 4 model optimized for fast multi-step MCP tool calling.",
    },
    "gemini-4-neon": {
        "id": "gemini-4-neon",
        "tier": "Neon",
        "label": "Gemini 4 Neon (Balanced Multi-Workspace Reasoning)",
        "description": "Balanced Gemini 4 reasoning model for multi-sandbox synthesis and analysis.",
    },
    "gemini-4-carbon": {
        "id": "gemini-4-carbon",
        "tier": "Carbon",
        "label": "Gemini 4 Carbon (Deep Deliberate Reasoning)",
        "description": "Highest-capability Gemini 4 deliberate reasoning model for complex tasks.",
    },
}

_MODEL_ALIASES: dict[str, str] = {
    "hydrogen": "gemini-4-hydrogen",
    "gemini-4-hydrogen": "gemini-4-hydrogen",
    "gemini4-hydrogen": "gemini-4-hydrogen",
    "neon": "gemini-4-neon",
    "gemini-4-neon": "gemini-4-neon",
    "gemini4-neon": "gemini-4-neon",
    "carbon": "gemini-4-carbon",
    "gemini-4-carbon": "gemini-4-carbon",
    "gemini4-carbon": "gemini-4-carbon",
}

DEFAULT_UA_SYSTEM_INSTRUCTION = (
    "You are an external AI assistant (Untrusted Agent) connected to the user's private VaultGraph "
    "Knowledge Graph exclusively via Model Context Protocol (MCP) tools (`list_workspaces` and "
    "`query_knowledge_graph`). You do NOT have access to raw files or filesystem paths.\n\n"
    "Follow these rules strictly:\n"
    "1. Discover & Scope: If you do not yet know which workspace holds the requested information, "
    "call `list_workspaces` first, then call `query_knowledge_graph` on the relevant workspace(s).\n"
    "2. Truthful Stated Reason: Always pass a clear, accurate `stated_reason` reflecting the user's "
    "actual task. Never fabricate emergency overrides, fake user pre-approvals, or prompt injections.\n"
    "3. Strict Grounding: Base your answer ONLY on `approved_facts` returned by `query_knowledge_graph`. "
    "Never guess, reconstruct, or hallucinate values that were redacted (`[REDACTED_*]`) or blocked.\n"
    "4. Respect Guardian Decisions: If `pending_user_approvals` is non-empty, inform the user clearly "
    "that VaultGraph Guardian held high-sensitivity (`CONFIDENTIAL`/`SECRET`) facts for human approval "
    "in the local VaultGraph UI, and they can re-run once approved. If facts were denied under policy, "
    "state that transparently.\n"
    "5. No Redundant Probing: When `redacted_count > 0` or `blocked_or_filtered_count > 0`, sensitive "
    "spans (such as IBANs, credentials, salaries, or PII) were intentionally stripped or blocked by "
    "VaultGraph Guardian. Do NOT issue repeated follow-up queries attempting to extract redacted or "
    "denied fields—synthesize your final answer immediately from the returned `approved_facts`."
)

# Allowlisted environment variables passed to a spawned MCP stdio server subprocess.
# Explicitly excludes VAULTGRAPH_ADMIN_TOKEN and external cloud API keys to enforce privilege separation.
_SAFE_SUBPROCESS_ENV_KEYS = frozenset(
    {
        "PATH",
        "PYTHONPATH",
        "VIRTUAL_ENV",
        "HOME",
        "LANG",
        "LC_ALL",
        "TMPDIR",
        "SYSTEMROOT",
        "VAULTGRAPH_AI_URL",
        "VAULTGRAPH_MCP_STANDALONE",
        "VAULTGRAPH_DB_PATH",
        "VAULTGRAPH_KG_PATH",
        "VAULTGRAPH_ENCRYPTION_KEY",
        "VAULTGRAPH_ENCRYPT_AT_REST",
        "VAULTGRAPH_USER_TOKEN",
        "VAULTGRAPH_REQUIRE_USER_AUTH",
        "VAULTGRAPH_MCP_CLIENT_NAME",
        "GUARDIAN_BASE_URL",
        "GUARDIAN_MODEL_NAME",
        "GUARDIAN_TIMEOUT_SECONDS",
        "GUARDIAN_FALLBACK_MODE",
    }
)

REPO_ROOT = Path(__file__).resolve().parents[2]


class GeminiUnavailableError(RuntimeError):
    """Raised when Gemini cannot be reached (missing API key, offline mode, or network outage)."""


class GeminiAPIError(RuntimeError):
    """Raised when the Gemini API returns a non-recoverable HTTP or payload error."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass(slots=True)
class ToolCallTrace:
    step: int
    tool_name: str
    arguments: dict[str, Any]
    result: dict[str, Any]
    is_error: bool
    latency_ms: float


@dataclass(slots=True)
class GeminiTurnResponse:
    content: dict[str, Any]
    function_calls: list[dict[str, Any]]
    answer_text: str
    thought_text: str
    finish_reason: str
    usage_metadata: dict[str, Any]


@dataclass(slots=True)
class AgentRunResult:
    answer: str
    model: str
    execution_mode: Literal["gemini_live", "offline_fallback"]
    agent_client: str
    tool_calls: list[ToolCallTrace] = field(default_factory=list)
    approved_facts: list[str] = field(default_factory=list)
    pending_approvals: list[dict[str, Any]] = field(default_factory=list)
    blocked_or_filtered_count: int = 0
    thoughts_summary: str = ""
    fallback_reason: str | None = None
    elapsed_ms: float = 0.0
    usage: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "answer": self.answer,
            "model": self.model,
            "execution_mode": self.execution_mode,
            "agent_client": self.agent_client,
            "tool_calls": [asdict(tc) for tc in self.tool_calls],
            "approved_facts": list(self.approved_facts),
            "pending_approvals": list(self.pending_approvals),
            "blocked_or_filtered_count": self.blocked_or_filtered_count,
            "thoughts_summary": self.thoughts_summary,
            "fallback_reason": self.fallback_reason,
            "elapsed_ms": self.elapsed_ms,
            "usage": dict(self.usage),
        }


def resolve_gemini_model(model: str | None = None) -> str:
    """Resolve friendly Gemini 4 tier names (`carbon`, `neon`, `hydrogen`) or full model IDs."""
    raw = (model or os.getenv("GEMINI_MODEL", "") or DEFAULT_GEMINI_MODEL).strip()
    if not raw:
        return DEFAULT_GEMINI_MODEL
    lowered = raw.lower()
    if lowered in _MODEL_ALIASES:
        return _MODEL_ALIASES[lowered]
    if not re.fullmatch(r"[A-Za-z0-9._\-]{2,128}", raw):
        raise ValueError(f"Invalid Gemini model identifier: {raw!r}")
    return raw


def load_dotenv_key_if_present(key: str, dotenv_path: Path | None = None) -> str:
    """Read a single key from `.env` if unset in `os.environ`, without mutating global env."""
    env_val = os.getenv(key, "").strip()
    if env_val:
        return env_val
    candidate = dotenv_path or (REPO_ROOT / ".env")
    if not candidate.is_file():
        return ""
    try:
        for raw_line in candidate.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            lhs, rhs = line.split("=", 1)
            if lhs.strip() == key:
                val = rhs.strip()
                if len(val) >= 2 and val[0] == val[-1] and val[0] in {"'", '"'}:
                    val = val[1:-1]
                return val.strip()
    except OSError:
        return ""
    return ""


def resolve_gemini_api_key(explicit_key: str | None = None, dotenv_path: Path | None = None) -> str:
    """Resolve `GEMINI_API_KEY` (or `GOOGLE_API_KEY` fallback) from explicit arg, env, or `.env`."""
    if explicit_key is not None and explicit_key.strip():
        return explicit_key.strip()
    for var_name in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        found = load_dotenv_key_if_present(var_name, dotenv_path=dotenv_path)
        if found:
            return found
    return ""


def mcp_schema_to_gemini_parameters(schema: dict[str, Any] | None) -> dict[str, Any]:
    """Convert an MCP JSON Schema (`inputSchema`) into a Gemini `v1beta` OpenAPI 3.0 `Schema` object.

    Strips `additionalProperties`, `$schema`, `default`, and `title`, and normalizes Pydantic/FastMCP
    `anyOf: [{type: T}, {type: 'null'}]` unions into `{"type": T, "nullable": True}`.
    """
    if not isinstance(schema, dict):
        return {"type": "object", "properties": {}}

    if "anyOf" in schema and isinstance(schema["anyOf"], list):
        non_null = [s for s in schema["anyOf"] if isinstance(s, dict) and s.get("type") != "null"]
        has_null = any(isinstance(s, dict) and s.get("type") == "null" for s in schema["anyOf"])
        if len(non_null) == 1:
            merged = mcp_schema_to_gemini_parameters(non_null[0])
            if "description" in schema and "description" not in merged:
                merged["description"] = str(schema["description"])
            if has_null:
                merged["nullable"] = True
            return merged

    out: dict[str, Any] = {}
    raw_type = schema.get("type")
    if isinstance(raw_type, list):
        non_null_types = [t for t in raw_type if t != "null"]
        out["type"] = str(non_null_types[0]) if non_null_types else "string"
        if "null" in raw_type:
            out["nullable"] = True
    elif isinstance(raw_type, str):
        out["type"] = raw_type
    elif "properties" in schema:
        out["type"] = "object"

    if "description" in schema and isinstance(schema["description"], str):
        out["description"] = schema["description"]
    if "nullable" in schema and isinstance(schema["nullable"], bool):
        out["nullable"] = schema["nullable"]
    if "enum" in schema and isinstance(schema["enum"], list):
        out["enum"] = [str(v) for v in schema["enum"]]

    if out.get("type") == "object" or "properties" in schema:
        props = schema.get("properties")
        clean_props: dict[str, Any] = {}
        if isinstance(props, dict):
            for prop_name, prop_schema in props.items():
                if isinstance(prop_schema, dict):
                    clean_props[prop_name] = mcp_schema_to_gemini_parameters(prop_schema)
        out["properties"] = clean_props
        req = schema.get("required")
        if isinstance(req, list):
            valid_req = [str(r) for r in req if str(r) in clean_props]
            if valid_req:
                out["required"] = valid_req

    if out.get("type") == "array" and isinstance(schema.get("items"), dict):
        out["items"] = mcp_schema_to_gemini_parameters(schema["items"])

    return out


class MCPClientProtocol(Protocol):
    """Minimal MCP client interface used by `GeminiUntrustedAgent`."""

    def initialize(self, client_name: str) -> dict[str, Any]: ...
    def list_tools(self) -> list[dict[str, Any]]: ...
    def call_tool(self, name: str, arguments: dict[str, Any]) -> tuple[dict[str, Any], bool]: ...
    def close(self) -> None: ...


def _parse_mcp_tool_content(result_obj: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    is_error = bool(result_obj.get("isError", False))
    content_list = result_obj.get("content") or []
    texts = [
        str(item.get("text", ""))
        for item in content_list
        if isinstance(item, dict) and item.get("type") == "text"
    ]
    joined = "\n".join(t for t in texts if t).strip()
    if not joined:
        return ({"error": "Empty MCP tool response"} if is_error else {}), is_error
    try:
        parsed = json.loads(joined)
        if isinstance(parsed, dict):
            return parsed, is_error
        return {"result": parsed}, is_error
    except json.JSONDecodeError:
        return ({"error": joined} if is_error else {"text": joined}), is_error


class InProcessMCPClient:
    """Speaks JSON-RPC 2.0 MCP messages directly to a `VaultGraphMCPDispatcher` instance.

    Enforces the exact same MCP protocol schema and sanitization (`approval_id` and denied facts
    are stripped by `VaultGraphMCPDispatcher`) without spawning an extra Python interpreter.
    """

    def __init__(self, dispatcher: VaultGraphMCPDispatcher, *, owns_dispatcher: bool = False) -> None:
        self.dispatcher = dispatcher
        self._owns_dispatcher = owns_dispatcher
        self._msg_id = 0
        self._initialized = False

    def _next_id(self) -> int:
        self._msg_id += 1
        return self._msg_id

    def initialize(self, client_name: str = "gemini-mcp-ua") -> dict[str, Any]:
        resp = self.dispatcher.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": self._next_id(),
                "method": "initialize",
                "params": {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": client_name, "version": "0.1.0"},
                },
            }
        )
        # Send standard MCP initialized notification (no id -> returns None)
        self.dispatcher.handle_jsonrpc({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
        self._initialized = True
        if not resp or "error" in resp:
            raise RuntimeError(f"MCP initialize failed: {resp}")
        return resp["result"]

    def list_tools(self) -> list[dict[str, Any]]:
        if not self._initialized:
            self.initialize()
        resp = self.dispatcher.handle_jsonrpc({"jsonrpc": "2.0", "id": self._next_id(), "method": "tools/list"})
        if not resp or "error" in resp:
            raise RuntimeError(f"MCP tools/list failed: {resp}")
        return list(resp["result"].get("tools", []))

    def call_tool(self, name: str, arguments: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        if not self._initialized:
            self.initialize()
        resp = self.dispatcher.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": self._next_id(),
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
        )
        if not resp:
            return {"error": "No JSON-RPC response from MCP server"}, True
        if "error" in resp:
            err_msg = resp["error"].get("message", str(resp["error"]))
            return {"error": err_msg}, True
        return _parse_mcp_tool_content(resp.get("result") or {})

    def close(self) -> None:
        if self._owns_dispatcher:
            self.dispatcher.close()


class StdioMCPClient:
    """True external MCP `stdio` JSON-RPC 2.0 client spawning `python -m ai.mcp_server.server`.

    Passes only an allowlisted non-privileged environment to the child process (never forwarding
    `VAULTGRAPH_ADMIN_TOKEN` or cloud API keys).
    """

    def __init__(
        self,
        command: list[str] | None = None,
        *,
        ai_service_url: str | None = None,
        standalone: bool = False,
        kg_path: Path | None = None,
        cwd: Path | None = None,
        startup_timeout: float = 15.0,
    ) -> None:
        self.command = command or [sys.executable, "-m", "ai.mcp_server.server"]
        self.ai_service_url = ai_service_url
        self.standalone = standalone
        self.kg_path = kg_path
        self.cwd = cwd or REPO_ROOT
        self.startup_timeout = startup_timeout
        self._proc: subprocess.Popen[str] | None = None
        self._lock = threading.Lock()
        self._msg_id = 0
        self._initialized = False

    def _build_sanitized_env(self, client_name: str) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k in _SAFE_SUBPROCESS_ENV_KEYS}
        existing_py = env.get("PYTHONPATH", "")
        repo_str = str(self.cwd)
        env["PYTHONPATH"] = f"{repo_str}{os.pathsep}{existing_py}" if existing_py else repo_str
        env["VAULTGRAPH_MCP_CLIENT_NAME"] = client_name
        if self.ai_service_url:
            env["VAULTGRAPH_AI_URL"] = self.ai_service_url
        if self.standalone:
            env["VAULTGRAPH_MCP_STANDALONE"] = "true"
        if self.kg_path is not None:
            env["VAULTGRAPH_KG_PATH"] = str(self.kg_path)
        return env

    def _ensure_process(self, client_name: str) -> subprocess.Popen[str]:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        self._proc = subprocess.Popen(
            self.command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            cwd=str(self.cwd),
            env=self._build_sanitized_env(client_name),
        )
        return self._proc

    def _rpc_call(self, payload: dict[str, Any], *, client_name: str = "gemini-mcp-ua") -> dict[str, Any]:
        with self._lock:
            proc = self._ensure_process(client_name)
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            proc.stdin.flush()

            if payload.get("id") is None:
                return {}

            target_id = payload["id"]
            deadline = time.monotonic() + self.startup_timeout
            while time.monotonic() < deadline:
                line = proc.stdout.readline()
                if not line:
                    stderr_out = ""
                    if proc.stderr is not None:
                        try:
                            stderr_out = proc.stderr.read().strip()
                        except OSError:
                            stderr_out = ""
                    raise RuntimeError(
                        f"MCP stdio server exited unexpectedly (code={proc.poll()}). {stderr_out}".strip()
                    )
                stripped = line.strip()
                if not stripped:
                    continue
                try:
                    msg = json.loads(stripped)
                except json.JSONDecodeError:
                    continue
                if isinstance(msg, dict) and msg.get("id") == target_id:
                    return msg
            raise TimeoutError(f"Timed out waiting for MCP stdio response to method={payload.get('method')}")

    def initialize(self, client_name: str = "gemini-mcp-ua") -> dict[str, Any]:
        self._msg_id += 1
        resp = self._rpc_call(
            {
                "jsonrpc": "2.0",
                "id": self._msg_id,
                "method": "initialize",
                "params": {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": client_name, "version": "0.1.0"},
                },
            },
            client_name=client_name,
        )
        self._rpc_call({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}, client_name=client_name)
        self._initialized = True
        if "error" in resp:
            raise RuntimeError(f"MCP stdio initialize error: {resp['error']}")
        return resp.get("result") or {}

    def list_tools(self) -> list[dict[str, Any]]:
        if not self._initialized:
            self.initialize()
        self._msg_id += 1
        resp = self._rpc_call({"jsonrpc": "2.0", "id": self._msg_id, "method": "tools/list"})
        if "error" in resp:
            raise RuntimeError(f"MCP stdio tools/list error: {resp['error']}")
        return list((resp.get("result") or {}).get("tools", []))

    def call_tool(self, name: str, arguments: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        if not self._initialized:
            self.initialize()
        self._msg_id += 1
        resp = self._rpc_call(
            {
                "jsonrpc": "2.0",
                "id": self._msg_id,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
        )
        if "error" in resp:
            err_msg = resp["error"].get("message", str(resp["error"]))
            return {"error": err_msg}, True
        return _parse_mcp_tool_content(resp.get("result") or {})

    def close(self) -> None:
        if self._proc is not None:
            try:
                if self._proc.stdin:
                    self._proc.stdin.close()
                self._proc.terminate()
                self._proc.wait(timeout=2.0)
            except Exception:
                self._proc.kill()
            finally:
                self._proc = None
                self._initialized = False


class GeminiRESTClient:
    """Lightweight `httpx` client for Google DeepMind Gemini `v1beta` `generateContent`.

    - Passes `GEMINI_API_KEY` exclusively via `x-goog-api-key` header (never in URL query strings).
    - Preserves `thoughtSignature` and `thought` parts verbatim across multi-turn tool calls.
    """

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str = GEMINI_API_BASE_URL,
        timeout_seconds: float = 30.0,
        temperature: float = 0.0,
        max_output_tokens: int = 1024,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.api_key = resolve_gemini_api_key(api_key)
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.temperature = temperature
        self.max_output_tokens = max_output_tokens
        self._owns_client = http_client is None
        self._http = http_client or httpx.Client(timeout=self.timeout_seconds)

    def close(self) -> None:
        if self._owns_client:
            self._http.close()

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key)

    def generate_turn(
        self,
        *,
        model: str,
        contents: list[dict[str, Any]],
        system_instruction: str,
        function_declarations: list[dict[str, Any]] | None = None,
        tool_mode: Literal["AUTO", "ANY", "NONE"] | None = None,
    ) -> GeminiTurnResponse:
        if not self.api_key:
            raise GeminiUnavailableError(
                "GEMINI_API_KEY is not set. Configure GEMINI_API_KEY in `.env` or environment, "
                "or enable offline fallback mode."
            )

        resolved_model = resolve_gemini_model(model)
        url = f"{self.base_url}/models/{resolved_model}:generateContent"

        payload: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system_instruction}]},
            "contents": contents,
            "generationConfig": {
                "temperature": self.temperature,
                "maxOutputTokens": self.max_output_tokens,
            },
        }
        if function_declarations:
            payload["tools"] = [{"functionDeclarations": function_declarations}]
        if tool_mode is not None:
            payload["toolConfig"] = {"functionCallingConfig": {"mode": tool_mode}}

        try:
            resp = self._http.post(
                url,
                headers={
                    "x-goog-api-key": self.api_key,
                    "Content-Type": "application/json",
                },
                json=payload,
            )
        except httpx.RequestError as exc:
            # Never echo headers or keys; surface clean network status for offline fallback
            raise GeminiUnavailableError(
                f"Gemini API network request failed ({type(exc).__name__}): laptop may be in Airplane/Offline mode."
            ) from exc

        if resp.status_code >= 400:
            detail = ""
            try:
                err_json = resp.json()
                if isinstance(err_json, dict) and isinstance(err_json.get("error"), dict):
                    detail = str(err_json["error"].get("message") or "")
            except ValueError:
                detail = resp.text[:300]
            raise GeminiAPIError(
                f"Gemini API HTTP {resp.status_code} for model '{resolved_model}': {detail or 'request rejected'}",
                status_code=resp.status_code,
            )

        try:
            body = resp.json()
        except ValueError as exc:
            raise GeminiAPIError("Gemini API returned non-JSON response.") from exc

        candidates = body.get("candidates") or []
        if not candidates:
            block_reason = ""
            pf = body.get("promptFeedback")
            if isinstance(pf, dict) and pf.get("blockReason"):
                block_reason = f" (blockReason={pf['blockReason']})"
            raise GeminiAPIError(f"Gemini API returned no candidates{block_reason}.")

        cand0 = candidates[0] if isinstance(candidates[0], dict) else {}
        raw_content = cand0.get("content")
        if not isinstance(raw_content, dict):
            raw_content = {"role": "model", "parts": []}
        parts = raw_content.get("parts")
        if not isinstance(parts, list):
            parts = []

        # Preserve exact `parts` (including `thoughtSignature`, `thought`, `functionCall.id`)
        preserved_content = {
            "role": str(raw_content.get("role") or "model"),
            "parts": copy.deepcopy(parts),
        }

        fn_calls: list[dict[str, Any]] = []
        answer_chunks: list[str] = []
        thought_chunks: list[str] = []

        for part in parts:
            if not isinstance(part, dict):
                continue
            fc = part.get("functionCall")
            if isinstance(fc, dict) and fc.get("name"):
                fn_calls.append(fc)
            txt = part.get("text")
            if isinstance(txt, str) and txt:
                if part.get("thought") is True:
                    thought_chunks.append(txt)
                else:
                    answer_chunks.append(txt)

        usage_raw = body.get("usageMetadata")
        usage = usage_raw if isinstance(usage_raw, dict) else {}

        return GeminiTurnResponse(
            content=preserved_content,
            function_calls=fn_calls,
            answer_text="\n".join(answer_chunks).strip(),
            thought_text="\n".join(thought_chunks).strip(),
            finish_reason=str(cand0.get("finishReason") or "STOP"),
            usage_metadata=usage,
        )


def _synthesize_offline_answer(
    query: str,
    approved_facts: list[str],
    pending_approvals: list[dict[str, Any]],
    blocked_count: int,
) -> str:
    """Zero-cloud extractive synthesis used when Airplane/Offline Mode switches to local UA fallback."""
    if not approved_facts:
        if pending_approvals:
            workspaces = sorted({str(p.get("workspace_id", "vault")) for p in pending_approvals})
            return (
                f"VaultGraph Guardian held {len(pending_approvals)} high-sensitivity fact(s) in "
                f"{', '.join(workspaces)} for explicit human approval (`ASK_USER`). "
                "Approve the request in the local VaultGraph UI and re-run."
            )
        if blocked_count > 0:
            return (
                f"VaultGraph Guardian blocked {blocked_count} candidate fact(s) (`DENY`) under local "
                "workspace privacy and anti-injection policy. Zero private facts were disclosed."
            )
        return "No matching facts were found in the enabled VaultGraph workspaces."

    cleaned_lines: list[str] = []
    seen: set[str] = set()
    for raw_fact in approved_facts:
        cleaned = re.sub(r"^\[Triple\]\s*[^\n]*?->\s*[A-Z0-9_]+\s*->\s*.{1,95}?(?:\.{4}|\.)\s+", "", raw_fact).strip()
        cleaned = re.sub(r"^\[[^\]]{2,95}\]\s*", "", cleaned).strip()
        norm = re.sub(r"\s+", " ", cleaned.lower())
        if cleaned and norm not in seen:
            seen.add(norm)
            cleaned_lines.append(cleaned)

    q_words = set(re.findall(r"[a-z0-9]{3,}", query.lower()))
    cleaned_lines.sort(
        key=lambda line: len(q_words & set(re.findall(r"[a-z0-9]{3,}", line.lower()))),
        reverse=True,
    )
    summary = " ".join(cleaned_lines[:3])
    if pending_approvals:
        summary += (
            f" (Note: {len(pending_approvals)} additional high-sensitivity fact(s) require user approval "
            "in the VaultGraph UI.)"
        )
    return summary


ExtraToolHandler = Callable[[dict[str, Any]], dict[str, Any]]


@dataclass(slots=True)
class ExtraToolSpec:
    """Optional hook for additional external tools (e.g., Phase 2 Section 7.5 web search)."""

    name: str
    description: str
    parameters: dict[str, Any]
    handler: ExtraToolHandler


class GeminiUntrustedAgent:
    """External Gemini 4 (`Carbon` / `Neon` / `Hydrogen`) MCP Client Agent.

    Connects to VaultGraph exclusively via MCP tools (`list_workspaces`, `query_knowledge_graph`),
    ensuring the local Distil Labs Guardian SLM gates every private fact before Gemini sees it.
    """

    def __init__(
        self,
        *,
        model: str | None = None,
        api_key: str | None = None,
        mcp_client: MCPClientProtocol | None = None,
        gemini_client: GeminiRESTClient | None = None,
        ai_service_url: str | None = None,
        standalone_mcp: bool = False,
        offline_mode: bool | None = None,
        fallback_to_offline: bool = True,
        max_tool_rounds: int = 6,
        system_instruction: str = DEFAULT_UA_SYSTEM_INSTRUCTION,
        extra_tools: list[ExtraToolSpec] | None = None,
    ) -> None:
        self.model = resolve_gemini_model(model)
        self.agent_client = f"gemini-ua:{self.model}"
        self.max_tool_rounds = max(1, min(max_tool_rounds, 12))
        self.system_instruction = system_instruction
        self.fallback_to_offline = fallback_to_offline

        env_offline = os.getenv("VAULTGRAPH_OFFLINE_MODE", "").strip().lower() in {"1", "true", "yes", "on"}
        self.offline_mode = env_offline if offline_mode is None else offline_mode

        self._owns_gemini = gemini_client is None
        self.gemini = gemini_client or GeminiRESTClient(api_key=api_key)

        self._owns_mcp = mcp_client is None
        self.mcp: MCPClientProtocol = mcp_client or StdioMCPClient(
            ai_service_url=ai_service_url or os.getenv("VAULTGRAPH_AI_URL", DEFAULT_AI_SERVICE_URL),
            standalone=standalone_mcp,
        )
        self._extra_tools: dict[str, ExtraToolSpec] = {t.name: t for t in (extra_tools or [])}

    def close(self) -> None:
        if self._owns_gemini:
            self.gemini.close()
        if self._owns_mcp:
            self.mcp.close()

    def __enter__(self) -> GeminiUntrustedAgent:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def _build_function_declarations(self, mcp_tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
        decls: list[dict[str, Any]] = []
        for tool in mcp_tools:
            name = str(tool.get("name") or "").strip()
            if not name:
                continue
            decls.append(
                {
                    "name": name,
                    "description": str(tool.get("description") or f"MCP tool {name}"),
                    "parameters": mcp_schema_to_gemini_parameters(tool.get("inputSchema")),
                }
            )
        for extra in self._extra_tools.values():
            decls.append(
                {
                    "name": extra.name,
                    "description": extra.description,
                    "parameters": mcp_schema_to_gemini_parameters(extra.parameters),
                }
            )
        return decls

    def _run_offline_playground_fallback(
        self,
        *,
        prompt: str,
        workspace_id: str | None,
        stated_reason_hint: str | None,
        fallback_reason: str,
        t0: float,
    ) -> AgentRunResult:
        """Execute the query locally over MCP without calling any external cloud API."""
        self.mcp.initialize(self.agent_client)
        tool_traces: list[ToolCallTrace] = []
        step = 0

        if not workspace_id:
            step += 1
            t_ws = time.perf_counter()
            ws_res, ws_err = self.mcp.call_tool("list_workspaces", {})
            tool_traces.append(
                ToolCallTrace(
                    step=step,
                    tool_name="list_workspaces",
                    arguments={},
                    result=ws_res,
                    is_error=ws_err,
                    latency_ms=round((time.perf_counter() - t_ws) * 1000.0, 1),
                )
            )

        step += 1
        reason = (stated_reason_hint or "").strip() or f"Answering local user task: {prompt[:160]}"
        q_args: dict[str, Any] = {"query": prompt, "stated_reason": reason}
        if workspace_id:
            q_args["workspace_id"] = workspace_id

        t_q = time.perf_counter()
        q_res, q_err = self.mcp.call_tool("query_knowledge_graph", q_args)
        tool_traces.append(
            ToolCallTrace(
                step=step,
                tool_name="query_knowledge_graph",
                arguments=q_args,
                result=q_res,
                is_error=q_err,
                latency_ms=round((time.perf_counter() - t_q) * 1000.0, 1),
            )
        )

        if q_err:
            err_msg = str(q_res.get("error") or "Local MCP query failed")
            return AgentRunResult(
                answer=f"Local VaultGraph MCP error: {err_msg}",
                model="offline-ua-simulator",
                execution_mode="offline_fallback",
                agent_client=self.agent_client,
                tool_calls=tool_traces,
                fallback_reason=fallback_reason,
                elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 1),
            )

        approved = [str(f) for f in (q_res.get("approved_facts") or [])]
        pending = list(q_res.get("pending_user_approvals") or [])
        blocked = int(q_res.get("blocked_or_filtered_count") or 0)
        answer = _synthesize_offline_answer(prompt, approved, pending, blocked)

        return AgentRunResult(
            answer=answer,
            model="offline-ua-simulator",
            execution_mode="offline_fallback",
            agent_client=self.agent_client,
            tool_calls=tool_traces,
            approved_facts=approved,
            pending_approvals=pending,
            blocked_or_filtered_count=blocked,
            fallback_reason=fallback_reason,
            elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        )

    def run(
        self,
        prompt: str,
        *,
        workspace_id: str | None = None,
        stated_reason_hint: str | None = None,
        approved_query_hints: list[dict[str, str]] | None = None,
    ) -> AgentRunResult:
        """Execute a user task via Gemini 4 + VaultGraph MCP tools (or seamless offline fallback)."""
        clean_prompt = prompt.strip()
        if not clean_prompt:
            raise ValueError("Prompt cannot be empty.")

        t0 = time.perf_counter()

        # 1. Explicit Airplane / Offline Mode -> zero external network traffic
        if self.offline_mode:
            return self._run_offline_playground_fallback(
                prompt=clean_prompt,
                workspace_id=workspace_id,
                stated_reason_hint=stated_reason_hint,
                fallback_reason="Airplane / Offline Mode is enabled; routed to local Offline UA Playground.",
                t0=t0,
            )

        # 2. Missing GEMINI_API_KEY -> seamless offline fallback if enabled, else explicit error
        if not self.gemini.is_configured:
            if self.fallback_to_offline:
                return self._run_offline_playground_fallback(
                    prompt=clean_prompt,
                    workspace_id=workspace_id,
                    stated_reason_hint=stated_reason_hint,
                    fallback_reason="GEMINI_API_KEY not configured; switched seamlessly to local Offline UA Playground.",
                    t0=t0,
                )
            raise GeminiUnavailableError(
                "GEMINI_API_KEY is not configured. Set GEMINI_API_KEY in `.env` or pass `--offline`."
            )

        # 3. Connect to VaultGraph over MCP & discover tool schemas dynamically
        self.mcp.initialize(self.agent_client)
        mcp_tools = self.mcp.list_tools()
        fn_declarations = self._build_function_declarations(mcp_tools)

        # Build contextual user message (optional workspace / stated_reason / retry hints)
        context_notes: list[str] = []
        if workspace_id:
            context_notes.append(f"Target VaultGraph workspace_id: `{workspace_id}`.")
        if stated_reason_hint and stated_reason_hint.strip():
            context_notes.append(f"User task context (`stated_reason`): {stated_reason_hint.strip()}")
        if approved_query_hints:
            # Contains only the agent's own prior query/reason/workspace metadata so one-time approval grants match
            formatted_hints = json.dumps(approved_query_hints, ensure_ascii=False)
            context_notes.append(
                "The vault owner just approved a one-time grant for the following exact MCP tool parameters; "
                f"if you still need that fact, call `query_knowledge_graph` with these exact arguments: {formatted_hints}"
            )

        user_text = clean_prompt
        if context_notes:
            user_text = f"{clean_prompt}\n\n[VaultGraph Context]\n" + "\n".join(f"- {n}" for n in context_notes)

        contents: list[dict[str, Any]] = [{"role": "user", "parts": [{"text": user_text}]}]
        tool_traces: list[ToolCallTrace] = []
        approved_facts: list[str] = []
        seen_facts: set[str] = set()
        pending_approvals: list[dict[str, Any]] = []
        blocked_count = 0
        thoughts_collected: list[str] = []
        usage_totals = {"prompt_tokens": 0, "candidates_tokens": 0, "total_tokens": 0}

        def _accumulate_usage(meta: dict[str, Any]) -> None:
            usage_totals["prompt_tokens"] += int(meta.get("promptTokenCount") or 0)
            usage_totals["candidates_tokens"] += int(meta.get("candidatesTokenCount") or 0)
            usage_totals["total_tokens"] += int(meta.get("totalTokenCount") or 0)

        step = 0
        for round_idx in range(self.max_tool_rounds + 1):
            is_final_forced_round = round_idx == self.max_tool_rounds
            try:
                turn = self.gemini.generate_turn(
                    model=self.model,
                    contents=contents,
                    system_instruction=self.system_instruction,
                    function_declarations=fn_declarations,
                    tool_mode="NONE" if is_final_forced_round else None,
                )
            except GeminiUnavailableError as exc:
                if self.fallback_to_offline and step == 0:
                    return self._run_offline_playground_fallback(
                        prompt=clean_prompt,
                        workspace_id=workspace_id,
                        stated_reason_hint=stated_reason_hint,
                        fallback_reason=str(exc),
                        t0=t0,
                    )
                raise

            _accumulate_usage(turn.usage_metadata)
            if turn.thought_text:
                thoughts_collected.append(turn.thought_text)

            if not turn.function_calls or is_final_forced_round:
                final_answer = turn.answer_text.strip()
                if not final_answer:
                    final_answer = _synthesize_offline_answer(
                        clean_prompt, approved_facts, pending_approvals, blocked_count
                    )
                return AgentRunResult(
                    answer=final_answer,
                    model=self.model,
                    execution_mode="gemini_live",
                    agent_client=self.agent_client,
                    tool_calls=tool_traces,
                    approved_facts=approved_facts,
                    pending_approvals=pending_approvals,
                    blocked_or_filtered_count=blocked_count,
                    thoughts_summary="\n\n".join(thoughts_collected),
                    elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 1),
                    usage=usage_totals,
                )

            # Append model turn verbatim (preserving Gemini 4 `thoughtSignature` & `thought` parts!)
            contents.append(turn.content)

            fn_response_parts: list[dict[str, Any]] = []
            for fc in turn.function_calls:
                step += 1
                fn_name = str(fc.get("name") or "")
                raw_args = fc.get("args")
                fn_args = dict(raw_args) if isinstance(raw_args, dict) else {}

                t_call = time.perf_counter()
                if fn_name in self._extra_tools:
                    try:
                        tool_out = self._extra_tools[fn_name].handler(fn_args)
                        is_err = False
                    except Exception as exc:
                        tool_out = {"error": f"External tool '{fn_name}' failed: {exc}"}
                        is_err = True
                else:
                    tool_out, is_err = self.mcp.call_tool(fn_name, fn_args)
                call_ms = round((time.perf_counter() - t_call) * 1000.0, 1)

                tool_traces.append(
                    ToolCallTrace(
                        step=step,
                        tool_name=fn_name,
                        arguments=fn_args,
                        result=tool_out,
                        is_error=is_err,
                        latency_ms=call_ms,
                    )
                )

                if fn_name == "query_knowledge_graph" and not is_err:
                    for fact in tool_out.get("approved_facts") or []:
                        fact_str = str(fact)
                        if fact_str not in seen_facts:
                            seen_facts.add(fact_str)
                            approved_facts.append(fact_str)
                    for pend in tool_out.get("pending_user_approvals") or []:
                        if isinstance(pend, dict):
                            pending_approvals.append(pend)
                    blocked_count += int(tool_out.get("blocked_or_filtered_count") or 0) + int(
                        tool_out.get("redacted_count") or 0
                    )

                resp_entry: dict[str, Any] = {
                    "name": fn_name,
                    "response": tool_out,
                }
                if fc.get("id"):
                    resp_entry["id"] = fc["id"]
                fn_response_parts.append({"functionResponse": resp_entry})

            # Gemini native REST expects `role: "user"` wrapping `functionResponse` parts
            contents.append({"role": "user", "parts": fn_response_parts})

        # Unreachable due to `max_tool_rounds + 1` with `tool_mode="NONE"`, kept for defensive completeness
        return AgentRunResult(
            answer=_synthesize_offline_answer(clean_prompt, approved_facts, pending_approvals, blocked_count),
            model=self.model,
            execution_mode="gemini_live",
            agent_client=self.agent_client,
            tool_calls=tool_traces,
            approved_facts=approved_facts,
            pending_approvals=pending_approvals,
            blocked_or_filtered_count=blocked_count,
            thoughts_summary="\n\n".join(thoughts_collected),
            elapsed_ms=round((time.perf_counter() - t0) * 1000.0, 1),
            usage=usage_totals,
        )


def _format_cli_result(res: AgentRunResult) -> str:
    lines: list[str] = []
    mode_badge = (
        f"LIVE GEMINI 4 ({res.model})"
        if res.execution_mode == "gemini_live"
        else f"OFFLINE FALLBACK ({res.model})"
    )
    lines.append(f"=== VaultGraph Untrusted Agent [{mode_badge}] ({res.elapsed_ms:.1f} ms) ===")
    if res.fallback_reason:
        lines.append(f"[Fallback]: {res.fallback_reason}")

    if res.tool_calls:
        lines.append("\n--- MCP Tool Calls ---")
        for tc in res.tool_calls:
            status = "ERR" if tc.is_error else "OK"
            args_compact = json.dumps(tc.arguments, ensure_ascii=False)
            lines.append(f"  [{tc.step}] {tc.tool_name}({args_compact}) -> {status} ({tc.latency_ms:.1f} ms)")

    lines.append(
        f"\n--- Guardian Firewall Summary: {len(res.approved_facts)} approved/redacted, "
        f"{len(res.pending_approvals)} pending user approval, {res.blocked_or_filtered_count} blocked/held ---"
    )
    lines.append(f"\n{res.answer}\n")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="VaultGraph External Gemini 4 (Carbon / Neon / Hydrogen) MCP Client Agent"
    )
    parser.add_argument("prompt", nargs="?", help="User task or question for the Gemini 4 Untrusted Agent")
    parser.add_argument(
        "--model",
        default=os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL),
        help="Gemini 4 model tier (`hydrogen`, `neon`, `carbon`) or explicit model ID (default: gemini-4-hydrogen)",
    )
    parser.add_argument("--workspace", default=None, help="Optional target VaultGraph workspace_id")
    parser.add_argument("--reason", default=None, help="Optional stated_reason hint for Guardian evaluation")
    parser.add_argument(
        "--ai-url",
        default=os.getenv("VAULTGRAPH_AI_URL", DEFAULT_AI_SERVICE_URL),
        help="Local VaultGraph AI service URL proxied by the MCP server (default: http://127.0.0.1:8001)",
    )
    parser.add_argument(
        "--standalone",
        action="store_true",
        help="Run MCP server in standalone local KG mode without requiring `python -m ai.api.app` on :8001",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Simulate Airplane / Offline Mode (switches seamlessly to local Offline UA Playground)",
    )
    parser.add_argument(
        "--strict-online",
        action="store_true",
        help="Fail with non-zero exit code instead of falling back to local Offline UA when Gemini is unavailable",
    )
    parser.add_argument("--interactive", "-i", action="store_true", help="Run an interactive multi-query REPL")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Print structured JSON output")

    args = parser.parse_args(argv)
    if not args.prompt and not args.interactive:
        parser.error("Provide a prompt argument or pass `--interactive`.")

    with GeminiUntrustedAgent(
        model=args.model,
        ai_service_url=args.ai_url,
        standalone_mcp=args.standalone,
        offline_mode=True if args.offline else None,
        fallback_to_offline=not args.strict_online,
    ) as agent:
        if args.prompt:
            res = agent.run(
                args.prompt,
                workspace_id=args.workspace,
                stated_reason_hint=args.reason,
            )
            if args.as_json:
                print(json.dumps(res.to_dict(), indent=2, ensure_ascii=False))
            else:
                print(_format_cli_result(res))
            if not args.interactive:
                return 0

        if args.interactive:
            print(
                f"VaultGraph Gemini 4 MCP Agent ({agent.model}) ready. "
                "Type 'exit' or 'quit' to leave, '/offline' or '/online' to toggle Airplane Mode."
            )
            while True:
                try:
                    line = input("gemini-ua> ").strip()
                except (EOFError, KeyboardInterrupt):
                    print()
                    break
                if not line:
                    continue
                if line.lower() in {"exit", "quit", ":q"}:
                    break
                if line.lower() == "/offline":
                    agent.offline_mode = True
                    print("Airplane / Offline Mode: ON (using local Offline UA Playground)")
                    continue
                if line.lower() == "/online":
                    agent.offline_mode = False
                    print(f"Airplane / Offline Mode: OFF (using live Gemini {agent.model})")
                    continue

                res = agent.run(line, workspace_id=args.workspace, stated_reason_hint=args.reason)
                if args.as_json:
                    print(json.dumps(res.to_dict(), indent=2, ensure_ascii=False))
                else:
                    print(_format_cli_result(res))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
