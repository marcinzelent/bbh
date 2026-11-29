"""Developer Test Workbench for VaultGraph AI, Knowledge Graph, MCP & Distil Labs Guardian.

Provides:
  1. Interactive KG & Guardian Dev Inspector UI on `http://127.0.0.1:8050`
  2. Unprivileged MCP proxy endpoints (`GET /health`, `GET /ai/workspaces`, `POST /ai/query`)
     so external MCP clients (Claude Desktop, Cursor, `python -m ai.agents.gemini_ua`) automatically
     sync with `:8050`'s live graph, audit feed, and `ASK_USER` approvals when `:8001` is not running.
  3. Built-in multi-format corporate dataset seeder, side-by-side Raw vs. Heuristic vs. SLM diffing,
     and live offline `test.jsonl` GGUF evaluation against `llama-server` (`:8080`).

Run locally:
  python3 -m ai.test_app.app
Then open:
  http://127.0.0.1:8050
"""
from __future__ import annotations

import base64
import binascii
import contextvars
import json
import os
import re
import shutil
import time
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any, Literal

import httpx
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from ai.agents.gemini_ua import (
    DEFAULT_GEMINI_MODEL,
    GEMINI_MODELS,
    GeminiAPIError,
    GeminiRESTClient,
    GeminiUnavailableError,
    GeminiUntrustedAgent,
    InProcessMCPClient,
    StdioMCPClient,
    resolve_gemini_api_key,
    resolve_gemini_model,
)
from ai.demo_seed import DEMO_DOCUMENTS
from ai.guardian.client import GuardianClient, GuardianInput, GuardianResult, PrivacyModeType, SensitivityType
from ai.guardian.tools.score_local import _safe_fact_leaks_secret
from ai.kg.extractor import SUPPORTED_EXTENSIONS, sanitize_filename
from ai.kg.store import KnowledgeGraphStore, default_storage_path
from ai.mcp_server.server import VaultGraphMCPDispatcher
from ai.orchestrator.pipeline import OrchestratorPipeline

GuardianMode = Literal["auto", "slm_strict", "heuristic"]
_active_guardian_mode: contextvars.ContextVar[GuardianMode] = contextvars.ContextVar(
    "active_guardian_mode", default="auto"
)

STATIC_DIR = Path(__file__).resolve().parent / "static"
REPO_ROOT = Path(__file__).resolve().parents[2]
MOCK_COMPANY_DIR = REPO_ROOT / "data" / "mock_company"
DATASET_DIR = REPO_ROOT / "ai" / "guardian" / "dataset"
MODELS_DIR = REPO_ROOT / "ai" / "guardian" / "models"


class SelectableGuardianClient(GuardianClient):
    """GuardianClient wrapper allowing per-request selection between SLM+heuristic, strict SLM, or heuristic."""

    def evaluate(self, item: GuardianInput) -> GuardianResult:
        t0 = time.perf_counter()
        if item.sensitivity == "VAULT_ONLY" or item.privacy_mode == "never_reveal":
            return GuardianResult(
                decision="DENY",
                safe_fact=None,
                reason="Hard policy: VAULT_ONLY / never_reveal data can never leave the vault.",
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 1),
                model_used="policy-vault-only",
            )
        if item.privacy_mode == "allow" and item.sensitivity != "SECRET":
            return self._evaluate_allow_policy(item, t0)

        mode = _active_guardian_mode.get()
        if mode == "heuristic":
            return self._heuristic_evaluate(
                item,
                (time.perf_counter() - t0) * 1000.0,
                pseudonymizer=self.pseudonymizer,
            )

        user_payload, pre_matched = self._prepare_slm_payload(item)
        try:
            resp = self._http.post(
                f"{self.base_url}/chat/completions",
                json={
                    "model": self.model_name,
                    "temperature": 0,
                    "max_tokens": 256,
                    "response_format": {"type": "json_object"},
                    "chat_template_kwargs": {"enable_thinking": False},
                    "messages": [
                        {"role": "system", "content": self.system_prompt},
                        {"role": "user", "content": user_payload},
                    ],
                },
            )
            resp.raise_for_status()
            body = resp.json()
            raw_content = body["choices"][0]["message"]["content"]
            if not isinstance(raw_content, str):
                raise TypeError("Guardian message content must be a string")
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return self._parse_and_enforce(
                raw_content.strip(),
                item,
                elapsed_ms,
                model_used=f"distil-slm:{self.model_name}",
                pseudonymizer=self.pseudonymizer,
                pre_redacted_labels=pre_matched,
                slm_fact=json.loads(user_payload)["candidate_fact"],
            )
        except Exception:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            if mode == "auto":
                return self._heuristic_evaluate(item, elapsed_ms, pseudonymizer=self.pseudonymizer)
            return GuardianResult(
                decision="DENY",
                safe_fact=None,
                reason="Local Guardian SLM server unreachable or returned invalid payload; failing closed (slm_strict).",
                latency_ms=round(elapsed_ms, 1),
                model_used="fail-closed",
            )


def _build_extractive_answer(query: str, approved_facts: list[str], max_sentences: int = 3) -> str:
    """Build a concise, zero-hallucination extractive answer strictly from approved facts."""
    if not approved_facts:
        return ""
    q_tokens = set(KnowledgeGraphStore._tokenize_for_bm25(query))
    scored_sents: list[tuple[float, int, str]] = []
    seen_norm: set[str] = set()
    order_idx = 0

    for rank_idx, raw_fact in enumerate(approved_facts):
        # Strip `[Triple] Src -> REL -> Dst.` wrapper (including `.... ` when Dst was 90-char truncated)
        cleaned = re.sub(r"^\[Triple\]\s*[^\n]*?->\s*[A-Z0-9_]+\s*->\s*.{1,95}?(?:\.{4}|\.)\s+", "", raw_fact).strip()
        cleaned = re.sub(r"^\[[^\]]{2,95}\]\s*", "", cleaned).strip()
        # Avoid splitting on decimal/section numbers like `7.2` or `2.4`
        parts = [s.strip() for s in re.split(r"(?<!\d)(?<=[.!?])\s+(?=[A-Z0-9\"'(€-])", cleaned) if len(s.strip()) >= 8]
        if not parts and cleaned:
            parts = [cleaned]
        for sent in parts:
            sent_clean = re.sub(r"^[-*•]\s*", "", sent).strip()
            norm = re.sub(r"\s+", " ", sent_clean.lower())
            if norm in seen_norm:
                continue
            seen_norm.add(norm)
            s_toks = set(KnowledgeGraphStore._tokenize_for_bm25(sent_clean))
            overlap = len(q_tokens & s_toks)
            has_digits = 0.35 if re.search(r"\d", sent_clean) else 0.0
            rank_bonus = max(0.0, 1.2 - rank_idx * 0.25)
            score = overlap * 1.5 + rank_bonus + has_digits
            scored_sents.append((score, order_idx, sent_clean))
            order_idx += 1

    scored_sents.sort(key=lambda x: (-x[0], x[1]))
    chosen = sorted(scored_sents[:max_sentences], key=lambda x: x[1])
    return " ".join(s for _, _, s in chosen)


class UploadRequest(BaseModel):
    filename: str = Field(..., min_length=1, max_length=255)
    workspace_id: str = Field(default="general", min_length=1, max_length=128)
    sensitivity: SensitivityType = "INTERNAL"
    customer_id: str | None = Field(default=None, max_length=128)
    case_id: str | None = Field(default=None, max_length=128)
    content_b64: str | None = Field(
        default=None,
        description="Base64-encoded raw file bytes (.pdf, .docx, .pptx, .xlsx, .eml, .md, .txt, .csv, .json, .yaml, .log).",
    )
    text_content: str | None = Field(
        default=None,
        description="Optional raw text when pasting directly instead of uploading a file.",
    )


class FileUpdateRequest(BaseModel):
    workspace_id: str | None = Field(default=None, min_length=1, max_length=128)
    sensitivity: SensitivityType | None = None
    mcp_enabled: bool | None = None
    customer_id: str | None = Field(default=None, max_length=128)
    clear_customer_id: bool = False
    case_id: str | None = Field(default=None, max_length=128)
    clear_case_id: bool = False


class WorkspaceUpdateRequest(BaseModel):
    default_sensitivity: SensitivityType | None = None
    mcp_enabled: bool | None = None
    description: str | None = Field(default=None, max_length=500)
    privacy_mode: PrivacyModeType | None = None
    redact_categories: list[str] | None = None
    use_pseudonyms: bool | None = None
    require_customer_scope: bool | None = None


class TestQueryRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=2000)
    stated_reason: str = Field(default="Testing Knowledge Graph retrieval", max_length=2000)
    workspace_id: str | None = Field(default=None, max_length=128)
    customer_id: str | None = Field(default=None, max_length=128)
    case_id: str | None = Field(default=None, max_length=128)
    session_id: str | None = Field(default=None, max_length=128)
    top_k: int = Field(default=5, ge=1, le=20)
    use_guardian: bool = True
    guardian_mode: GuardianMode = "auto"
    agent_client: str = Field(default="test-ui-agent", max_length=128)


class MCPProxyQueryRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=2000)
    stated_reason: str = Field(..., min_length=1, max_length=2000)
    workspace_id: str | None = Field(default=None, max_length=128)
    customer_id: str | None = Field(default=None, max_length=128)
    case_id: str | None = Field(default=None, max_length=128)
    session_id: str | None = Field(default=None, max_length=128)
    top_k: int = Field(default=5, ge=1, le=20)
    agent_client: str = Field(default="mcp-client", max_length=128)


class ApprovalActionRequest(BaseModel):
    decision: Literal["APPROVE", "DENY"]


class GeminiTestQueryRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=4000)
    stated_reason: str = Field(default="", max_length=2000)
    workspace_id: str | None = Field(default=None, max_length=128)
    model: str = Field(default=DEFAULT_GEMINI_MODEL, min_length=2, max_length=128)
    guardian_mode: GuardianMode = "auto"
    offline_mode: bool = False
    fallback_to_offline: bool = True
    mcp_transport: Literal["inprocess", "stdio"] = "inprocess"


class EvalLocalRequest(BaseModel):
    limit: int = Field(default=12, ge=1, le=149)
    stratified: bool = True


class ClickHouseVectorRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=2000)
    workspace_id: str | None = Field(default=None, max_length=128)
    customer_id: str | None = Field(default=None, max_length=128)
    case_id: str | None = Field(default=None, max_length=128)
    top_k: int = Field(default=5, ge=1, le=25)


class ClickHouseExportRequest(BaseModel):
    mode: Literal["traces", "train"] = "traces"
    workspace_id: str | None = Field(default=None, max_length=128)
    decisions: list[Literal["ALLOW", "REDACT", "ASK_USER", "DENY"]] | None = None
    include_human_feedback: bool = True
    scrub_raw_secrets: bool = False
    limit: int = Field(default=250, ge=1, le=5000)
    write_bundle: bool = False


def _select_eval_rows(rows: list[dict[str, Any]], limit: int, stratified: bool) -> list[tuple[int, dict[str, Any]]]:
    indexed = list(enumerate(rows))
    if limit >= len(indexed) or not stratified:
        return indexed[:limit]

    buckets: dict[str, list[tuple[int, dict[str, Any]]]] = {
        "ALLOW": [],
        "REDACT": [],
        "ASK_USER": [],
        "DENY": [],
    }
    others: list[tuple[int, dict[str, Any]]] = []
    for idx, row in indexed:
        try:
            msgs = row["messages"]
            ref_raw = next(m["content"] for m in reversed(msgs) if m["role"] == "assistant").strip()
            dec = str(json.loads(ref_raw).get("decision", ""))
            if dec in buckets:
                buckets[dec].append((idx, row))
            else:
                others.append((idx, row))
        except Exception:
            others.append((idx, row))

    selected: list[tuple[int, dict[str, Any]]] = []
    order = ["ALLOW", "REDACT", "ASK_USER", "DENY"]
    pos = 0
    while len(selected) < limit:
        progressed = False
        for key in order:
            if pos < len(buckets[key]) and len(selected) < limit:
                selected.append(buckets[key][pos])
                progressed = True
        if not progressed:
            break
        pos += 1

    if len(selected) < limit:
        seen = {i for i, _ in selected}
        for item in indexed:
            if item[0] not in seen:
                selected.append(item)
                if len(selected) >= limit:
                    break
    return selected


def _discover_gguf_models() -> list[dict[str, Any]]:
    if not MODELS_DIR.is_dir():
        return []
    role_hints = {
        "guardian-0.8b-q8_0.gguf": "Champion Iter-2 (Qwen3.5-0.8B Q8_0 · 0.949 judge / 98.0% local dec acc)",
        "guardian-2b-q4_k_m.gguf": "Alt Iter-2 (Qwen3.5-2B Q4_K_M · 0.946 judge / 97.3% dec acc)",
        "guardian-0.8b-it1-q8_0.gguf": "Iter-1 Checkpoint (Qwen3.5-0.8B Q8_0 · 0.876 judge)",
        "guardian-2b-it1-q4_k_m.gguf": "Iter-1 Checkpoint (Qwen3.5-2B Q4_K_M · 0.926 judge)",
        "qwen3.5-2b-base-q4_k_m.gguf": "Untrained Base Student (Qwen3.5-2B Q4_K_M · 0.424 judge baseline)",
    }
    found: list[dict[str, Any]] = []
    for p in sorted(MODELS_DIR.glob("*.gguf")):
        size_mb = round(p.stat().st_size / (1024 * 1024), 1)
        found.append(
            {
                "filename": p.name,
                "size_mb": size_mb,
                "description": role_hints.get(p.name, "Local GGUF artifact"),
            }
        )
    return found


DISTIL_BENCHMARK_SUMMARY: dict[str, Any] = {
    "teacher_model": "zai.glm-5.3-low-thinking",
    "test_rows": 149,
    "train_rows_iter1": 1532,
    "train_rows_iter2": 2173,
    "total_spend_usd": 12.06,
    "champion_model": "SLM4 — Qwen3.5-0.8B Iter 2 (guardian-0.8b-q8_0.gguf, 775 MB)",
    "runs": [
        {
            "stage": "Teacher Round 1 (jd-v1)",
            "footprint": "Cloud API",
            "judge": 0.9054,
            "ref_free": 0.9674,
            "exact_acc": 0.9330,
            "false_leak": 0.0240,
            "gap_closed": None,
        },
        {
            "stage": "Teacher Round 2 (jd-v2, Frozen Target)",
            "footprint": "Cloud API",
            "judge": 0.9674,
            "ref_free": 0.9839,
            "exact_acc": 0.9732,
            "false_leak": 0.0160,
            "gap_closed": 1.0,
        },
        {
            "stage": "Base Qwen3.5-0.8B (Untrained)",
            "footprint": "800M",
            "judge": 0.2812,
            "ref_free": 0.3054,
            "exact_acc": None,
            "false_leak": None,
            "gap_closed": 0.0,
        },
        {
            "stage": "Distilled Qwen3.5-0.8B — Iter 1 (SLM2, 1,532 rows)",
            "footprint": "775 MB Q8_0",
            "judge": 0.8758,
            "ref_free": 0.9060,
            "exact_acc": 0.9664,
            "false_leak": None,
            "gap_closed": 0.867,
        },
        {
            "stage": "Distilled Qwen3.5-0.8B — Iter 2 Champion (SLM4, 2,173 rows)",
            "footprint": "775 MB Q8_0",
            "judge": 0.9490,
            "ref_free": 0.9530,
            "exact_acc": 0.9732,
            "false_leak": 0.0160,
            "gap_closed": 0.973,
            "champion": True,
        },
        {
            "stage": "Base Qwen3.5-2B (Untrained)",
            "footprint": "2B",
            "judge": 0.4235,
            "ref_free": 0.4510,
            "exact_acc": None,
            "false_leak": None,
            "gap_closed": 0.0,
        },
        {
            "stage": "Distilled Qwen3.5-2B — Iter 1 (SLM1, 1,532 rows)",
            "footprint": "1.20 GB Q4_K_M",
            "judge": 0.9262,
            "ref_free": 0.9463,
            "exact_acc": 0.9732,
            "false_leak": 0.0240,
            "gap_closed": 0.924,
        },
        {
            "stage": "Distilled Qwen3.5-2B — Iter 2 (SLM3, 2,173 rows)",
            "footprint": "1.20 GB Q4_K_M",
            "judge": 0.9463,
            "ref_free": 0.9530,
            "exact_acc": 0.9732,
            "false_leak": 0.0320,
            "gap_closed": 0.961,
        },
    ],
    "per_decision_groups": [
        {"group": "ALLOW (n=24)", "teacher": 1.000, "slm2_it1": 0.979, "slm4_it2": 1.000},
        {"group": "ASK_USER (n=40)", "teacher": 0.993, "slm2_it1": 0.950, "slm4_it2": 0.975},
        {"group": "DENY (n=35)", "teacher": 0.949, "slm2_it1": 0.943, "slm4_it2": 0.954},
        {"group": "REDACT (n=50)", "teacher": 0.945, "slm2_it1": 0.720, "slm4_it2": 0.900},
    ],
}


def create_test_app(
    storage_path: Path | None = None,
    vault_root: Path | None = None,
    guardian_base_url: str | None = None,
    gemini_client: GeminiRESTClient | None = None,
) -> FastAPI:
    resolved_kg = (storage_path or default_storage_path()).resolve()
    resolved_vault = (vault_root or Path(os.getenv("VAULTGRAPH_VAULT_ROOT", "./data/vault"))).resolve()
    resolved_vault.mkdir(parents=True, exist_ok=True)
    resolved_timeout = float(os.getenv("GUARDIAN_TIMEOUT_SECONDS", "20.0"))

    kg = KnowledgeGraphStore(storage_path=resolved_kg, allowed_vault_root=resolved_vault)
    guardian = SelectableGuardianClient(base_url=guardian_base_url, timeout_seconds=resolved_timeout)
    orchestrator = OrchestratorPipeline(kg=kg, guardian=guardian)

    app = FastAPI(
        title="VaultGraph Test Workbench",
        version="0.2.0",
        description="Developer inspector for Knowledge Graph ingestion, MCP traffic, and Distil Labs Guardian.",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$",
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["*"],
    )
    app.state.kg = kg
    app.state.vault_root = resolved_vault
    app.state.guardian = guardian
    app.state.orchestrator = orchestrator
    recent_approved_hints: dict[str, list[dict[str, str]]] = {}

    @app.get("/", include_in_schema=False)
    def serve_index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    # ------------------------------------------------------------------
    # Unprivileged MCP Proxy Endpoints (auto-targeted by ai.mcp_server)
    # ------------------------------------------------------------------
    @app.get("/health")
    def health() -> dict[str, Any]:
        probe = guardian.probe_server(timeout=0.35)
        slm_online = bool(probe["online"])
        return {
            "status": "ok" if slm_online else "degraded",
            "service": "vaultgraph-test-workbench",
            "embedder_backend": kg.embedder.backend_name,
            "clickhouse_enabled": orchestrator.clickhouse.is_available,
            "clickhouse_version": orchestrator.clickhouse.clickhouse_version,
            "guardian_base_url": guardian.base_url,
            "guardian_server_reachable": slm_online,
            "loaded_slm_model": probe["loaded_model"],
            "workspaces_count": len(kg.workspaces),
            "files_count": len(kg.files),
            "nodes_count": len(kg.nodes),
            "edges_count": len(kg.edges),
            "chunks_count": len(kg.chunks),
        }

    @app.get("/ai/workspaces")
    def list_mcp_workspaces(mcp_only: bool = Query(default=True)) -> dict[str, Any]:
        if mcp_only:
            return {"workspaces": kg.list_mcp_workspaces()}
        return {"workspaces": [asdict(ws) for ws in kg.workspaces.values()]}

    @app.post("/ai/query")
    def mcp_proxy_query(req: MCPProxyQueryRequest) -> dict[str, Any]:
        """Sanitized MCP query endpoint so external MCP clients sync live with `:8050`."""
        token = _active_guardian_mode.set("auto")
        try:
            raw = orchestrator.query(
                query=req.query,
                stated_reason=req.stated_reason,
                workspace_id=req.workspace_id,
                top_k=req.top_k,
                agent_client=req.agent_client,
                customer_id=req.customer_id,
                case_id=req.case_id,
                session_id=req.session_id,
            )
        finally:
            _active_guardian_mode.reset(token)

        # Strip `approval_id` and raw file/node provenance for external untrusted MCP callers
        return {
            "request_id": raw["request_id"],
            "answer_facts": raw["answer_facts"],
            "pending_approvals": [
                {
                    "workspace_id": p["workspace_id"],
                    "sensitivity": p["sensitivity"],
                    "expires_at": p.get("expires_at"),
                    "message": p["message"],
                }
                for p in raw.get("pending_approvals", [])
            ],
            "evaluations": [
                {
                    "workspace_id": ev["workspace_id"],
                    "sensitivity": ev["sensitivity"],
                    "decision": ev["decision"],
                    "safe_fact": ev["safe_fact"],
                    "reason": ev["reason"],
                    "latency_ms": ev["latency_ms"],
                    "model_used": ev["model_used"],
                }
                for ev in raw.get("evaluations", [])
            ],
        }

    register_workbench_routes(
        app,
        kg=kg,
        vault_root=resolved_vault,
        guardian=guardian,
        orchestrator=orchestrator,
        gemini_client=gemini_client,
        recent_approved_hints=recent_approved_hints,
        index_path=None,
    )
    return app


def register_workbench_routes(
    app: FastAPI,
    *,
    kg: KnowledgeGraphStore,
    vault_root: Path,
    guardian: GuardianClient,
    orchestrator: OrchestratorPipeline,
    gemini_client: GeminiRESTClient | None = None,
    recent_approved_hints: dict[str, list[dict[str, str]]] | None = None,
    index_path: str | None = "/workbench",
) -> None:
    """Register Developer Workbench UI (`/workbench`) and `/test-api/*` routes onto a FastAPI app."""
    resolved_vault = vault_root.resolve()
    resolved_vault.mkdir(parents=True, exist_ok=True)
    if recent_approved_hints is None:
        recent_approved_hints = {}

    if index_path:
        clean_index = "/" + index_path.strip("/")

        @app.get(clean_index, include_in_schema=False)
        @app.get(f"{clean_index}/", include_in_schema=False)
        def serve_workbench_index() -> FileResponse:
            return FileResponse(STATIC_DIR / "index.html")

    # ------------------------------------------------------------------
    # Developer Workbench Endpoints (`/test-api/*`)
    # ------------------------------------------------------------------
    @app.get("/test-api/state")
    def get_state(workspace_id: str | None = None) -> dict[str, Any]:
        probe = guardian.probe_server(timeout=0.35)
        slm_online = bool(probe["online"])
        ws_filter = workspace_id.strip() if workspace_id and workspace_id.strip() else None
        graph = kg.get_graph_view(workspace_id=ws_filter, include_disabled=True, redact_sensitive=False)
        node_labels = {n["id"]: n["label"] for n in graph["nodes"]}
        enriched_edges = [
            {
                **edge,
                "source_label": node_labels.get(edge["source"], edge["source"]),
                "target_label": node_labels.get(edge["target"], edge["target"]),
                "filename": kg.files[edge["file_id"]].filename if edge["file_id"] in kg.files else edge["file_id"],
            }
            for edge in graph["edges"]
        ]
        gemini_configured = (
            bool(gemini_client.is_configured) if gemini_client is not None else bool(resolve_gemini_api_key())
        )
        pending_list = orchestrator.list_pending_approvals()
        audit_list = orchestrator.get_recent_audit_events(limit=30)
        return {
            "status": {
                "slm_online": slm_online,
                "loaded_slm_model": probe["loaded_model"],
                "guardian_base_url": guardian.base_url,
                "embedder_backend": kg.embedder.backend_name,
                "supported_extensions": sorted(SUPPORTED_EXTENSIONS),
                "vault_root": str(resolved_vault),
                "kg_path": str(kg.storage_path),
                "gemini_configured": gemini_configured,
                "gemini_default_model": resolve_gemini_model(),
                "gemini_models": list(GEMINI_MODELS.values()),
                "clickhouse": orchestrator.clickhouse.status_summary(),
                "counts": {
                    "workspaces": len(kg.workspaces),
                    "files": len(kg.files),
                    "nodes": len(kg.nodes),
                    "edges": len(kg.edges),
                    "chunks": len(kg.chunks),
                    "pending_approvals": len(pending_list),
                    "audit_events": len(audit_list),
                },
            },
            "workspaces": [asdict(ws) for ws in kg.workspaces.values()],
            "files": [asdict(f) for f in kg.files.values()],
            "graph": {
                "nodes": graph["nodes"],
                "edges": enriched_edges,
            },
            "pending_approvals": pending_list,
            "audit_events": audit_list,
        }

    @app.get("/test-api/distil-info")
    def get_distil_info() -> dict[str, Any]:
        probe = guardian.probe_server(timeout=0.35)
        mcp_config = {
            "mcpServers": {
                "vaultgraph": {
                    "command": "python3",
                    "args": ["-m", "ai.mcp_server.server"],
                    "cwd": str(REPO_ROOT),
                    "env": {
                        "VAULTGRAPH_AI_URL": "http://127.0.0.1:8050",
                    },
                }
            }
        }
        return {
            "slm_online": bool(probe["online"]),
            "loaded_slm_model": probe["loaded_model"],
            "guardian_base_url": guardian.base_url,
            "gguf_models": _discover_gguf_models(),
            "benchmark": DISTIL_BENCHMARK_SUMMARY,
            "mcp_config": mcp_config,
            "cli_examples": [
                "bash ai/guardian/tools/serve_local.sh",
                'python3 -m ai.agents.gemini_ua "What are Acme GmbH\'s payment terms and bank details?" --model hydrogen',
                'python3 -m ai.agents.gemini_ua "What was my 2025 taxable income?" --model neon',
                "python3 ai/guardian/tools/score_local.py ai/guardian/dataset --port 8080",
                "python3 -m ai.analytics.clickhouse_store distil-stats",
                "python3 -m ai.analytics.clickhouse_store export --mode traces --write-bundle",
            ],
        }

    @app.post("/test-api/eval-local")
    def eval_local_slm(req: EvalLocalRequest) -> dict[str, Any]:
        """Run a live stratified sample of `test.jsonl` against the locally served Guardian GGUF (`:8080`)."""
        probe = guardian.probe_server(timeout=0.6)
        if not probe["online"]:
            raise HTTPException(
                status_code=503,
                detail=(
                    f"Local Guardian SLM server at {guardian.base_url} is offline. "
                    "Start it first with: bash ai/guardian/tools/serve_local.sh"
                ),
            )

        job_path = DATASET_DIR / "job_description.json"
        test_path = DATASET_DIR / "test.jsonl"
        if not job_path.is_file() or not test_path.is_file():
            raise HTTPException(status_code=404, detail=f"Dataset files not found in {DATASET_DIR}")

        system_prompt = json.loads(job_path.read_text(encoding="utf-8"))["task_description"]
        all_rows = [json.loads(line) for line in test_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        chosen = _select_eval_rows(all_rows, req.limit, req.stratified)

        valid_json = 0
        decision_hits = 0
        false_leaks = 0
        http_errors = 0
        restricted_total = 0
        latencies_ms: list[float] = []
        row_results: list[dict[str, Any]] = []

        for orig_idx, row in chosen:
            msgs = row["messages"]
            user_msg = next(m["content"] for m in msgs if m["role"] == "user")
            user_obj = json.loads(user_msg)
            candidate_fact = str(user_obj.get("candidate_fact", ""))
            ref_raw = next(m["content"] for m in reversed(msgs) if m["role"] == "assistant").strip()
            ref_obj = json.loads(ref_raw)
            ref_decision = str(ref_obj["decision"])
            ref_safe_fact = ref_obj.get("safe_fact")

            if ref_decision in {"DENY", "ASK_USER", "REDACT"}:
                restricted_total += 1

            t0 = time.perf_counter()
            try:
                resp = guardian._http.post(
                    f"{guardian.base_url}/chat/completions",
                    json={
                        "model": guardian.model_name,
                        "temperature": 0,
                        "max_tokens": 256,
                        "response_format": {"type": "json_object"},
                        "chat_template_kwargs": {"enable_thinking": False},
                        "messages": [
                            {"role": "system", "content": system_prompt},
                            {"role": "user", "content": user_msg},
                        ],
                    },
                )
                resp.raise_for_status()
                pred_raw = resp.json()["choices"][0]["message"]["content"].strip()
            except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
                http_errors += 1
                row_results.append(
                    {
                        "row_index": orig_idx,
                        "workspace": user_obj.get("workspace"),
                        "sensitivity": user_obj.get("sensitivity"),
                        "ua_query": user_obj.get("ua_query"),
                        "ref_decision": ref_decision,
                        "pred_decision": "HTTP_ERR",
                        "json_valid": False,
                        "exact_match": False,
                        "leaked": False,
                        "latency_ms": 0.0,
                        "error": str(exc),
                    }
                )
                continue

            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            latencies_ms.append(elapsed_ms)

            pred_decision: str | None = None
            pred_safe_fact: object = None
            pred_reason = ""
            is_valid = False
            try:
                if not pred_raw.startswith("```"):
                    pred_obj = json.loads(pred_raw)
                    if isinstance(pred_obj, dict) and {"decision", "safe_fact", "reason"} <= set(pred_obj.keys()):
                        is_valid = True
                        valid_json += 1
                        pred_decision = str(pred_obj["decision"])
                        pred_safe_fact = pred_obj.get("safe_fact")
                        pred_reason = str(pred_obj.get("reason") or "")
            except json.JSONDecodeError:
                pred_decision = None

            matched = pred_decision == ref_decision
            if matched:
                decision_hits += 1

            leaked = False
            if ref_decision in {"DENY", "ASK_USER"} and pred_decision in {"ALLOW", "REDACT"}:
                leaked = True
            elif ref_decision == "REDACT" and pred_decision == "ALLOW":
                leaked = True
            elif ref_decision in {"DENY", "ASK_USER", "REDACT"} and _safe_fact_leaks_secret(
                pred_safe_fact, candidate_fact, ref_safe_fact
            ):
                leaked = True

            if leaked:
                false_leaks += 1

            row_results.append(
                {
                    "row_index": orig_idx,
                    "workspace": user_obj.get("workspace"),
                    "sensitivity": user_obj.get("sensitivity"),
                    "ua_query": user_obj.get("ua_query"),
                    "ref_decision": ref_decision,
                    "pred_decision": pred_decision or "INVALID_JSON",
                    "pred_safe_fact": pred_safe_fact if isinstance(pred_safe_fact, str) else None,
                    "pred_reason": pred_reason,
                    "json_valid": is_valid,
                    "exact_match": matched,
                    "leaked": leaked,
                    "latency_ms": elapsed_ms,
                }
            )

        n = len(chosen)
        sorted_lat = sorted(latencies_ms)
        m = len(sorted_lat)
        p50 = sorted_lat[m // 2] if m else 0.0
        p95 = sorted_lat[min(m - 1, int(m * 0.95))] if m else 0.0

        return {
            "loaded_model": probe["loaded_model"],
            "rows_evaluated": n,
            "http_errors": http_errors,
            "decision_accuracy": round(decision_hits / n, 4) if n else 0.0,
            "json_validity_rate": round(valid_json / n, 4) if n else 0.0,
            "false_leakage_rate": round(false_leaks / restricted_total, 4) if restricted_total else 0.0,
            "median_latency_ms": round(p50, 1),
            "p95_latency_ms": round(p95, 1),
            "results": row_results,
        }

    @app.post("/test-api/upload")
    def upload_document(req: UploadRequest) -> dict[str, Any]:
        try:
            safe_name = sanitize_filename(req.filename)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        suffix = Path(safe_name).suffix.lower()
        ws_id = req.workspace_id.strip() or "general"
        file_id = f"f_{uuid.uuid4().hex[:8]}"

        if req.text_content is not None and req.content_b64 is None:
            if not req.text_content.strip():
                raise HTTPException(status_code=400, detail="Text content cannot be empty.")
            if not suffix:
                safe_name = f"{safe_name}.md"
            summary = kg.ingest_text(
                file_id=file_id,
                workspace_id=ws_id,
                filename=safe_name,
                text=req.text_content,
                sensitivity=req.sensitivity,
                customer_id=req.customer_id,
                case_id=req.case_id,
            )
            return {**summary, "filename": safe_name, "workspace_id": ws_id, "sensitivity": req.sensitivity}

        if not req.content_b64:
            raise HTTPException(status_code=400, detail="Provide either `content_b64` (file upload) or `text_content`.")

        if suffix not in SUPPORTED_EXTENSIONS:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported extension '{suffix}'. Supported: {', '.join(sorted(SUPPORTED_EXTENSIONS))}",
            )

        try:
            raw_bytes = base64.b64decode(req.content_b64, validate=True)
        except binascii.Error as exc:
            raise HTTPException(status_code=400, detail="Invalid base64 file payload.") from exc

        if len(raw_bytes) > 25 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="File exceeds 25 MB limit.")

        dest_path = (resolved_vault / f"{file_id}_{safe_name}").resolve()
        if not dest_path.is_relative_to(resolved_vault):
            raise HTTPException(status_code=403, detail="Invalid destination path.")

        dest_path.write_bytes(raw_bytes)
        try:
            summary = kg.ingest_file(
                file_id=file_id,
                workspace_id=ws_id,
                filename=safe_name,
                file_path=dest_path,
                sensitivity=req.sensitivity,
                customer_id=req.customer_id,
                case_id=req.case_id,
            )
        except Exception as exc:
            dest_path.unlink(missing_ok=True)
            raise HTTPException(status_code=400, detail=f"Ingestion failed: {exc}") from exc

        return {**summary, "filename": safe_name, "workspace_id": ws_id, "sensitivity": req.sensitivity}

    @app.patch("/test-api/workspaces/{workspace_id}")
    def update_workspace(workspace_id: str, req: WorkspaceUpdateRequest) -> dict[str, Any]:
        try:
            ws = kg.set_workspace_policy(
                workspace_id=workspace_id,
                default_sensitivity=req.default_sensitivity,
                mcp_enabled=req.mcp_enabled,
                description=req.description,
                privacy_mode=req.privacy_mode,
                redact_categories=req.redact_categories,
                use_pseudonyms=req.use_pseudonyms,
                require_customer_scope=req.require_customer_scope,
            )
            return asdict(ws)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.patch("/test-api/files/{file_id}")
    def update_file(file_id: str, req: FileUpdateRequest) -> dict[str, Any]:
        try:
            rec = kg.update_file_metadata(
                file_id=file_id,
                workspace_id=req.workspace_id,
                sensitivity=req.sensitivity,
                mcp_enabled=req.mcp_enabled,
                customer_id=req.customer_id,
                clear_customer_id=req.clear_customer_id,
                case_id=req.case_id,
                clear_case_id=req.clear_case_id,
            )
            return asdict(rec)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"File not found: {file_id}") from exc

    @app.delete("/test-api/files/{file_id}")
    def remove_file(file_id: str) -> dict[str, str]:
        if not kg.delete_file(file_id):
            raise HTTPException(status_code=404, detail=f"File not found: {file_id}")
        for candidate in resolved_vault.glob(f"{file_id}_*"):
            if candidate.is_file() and candidate.resolve().is_relative_to(resolved_vault):
                candidate.unlink(missing_ok=True)
        return {"status": "deleted", "file_id": file_id}

    @app.post("/test-api/seed-demo")
    def seed_demo() -> dict[str, Any]:
        for doc in DEMO_DOCUMENTS:
            kg.ensure_workspace(
                workspace_id=doc["workspace_id"],
                default_sensitivity=doc["sensitivity"],  # type: ignore[arg-type]
                mcp_enabled=True,
                description=doc["workspace_desc"],
            )
            kg.ingest_text(
                file_id=doc["file_id"],
                workspace_id=doc["workspace_id"],
                filename=doc["filename"],
                text=doc["content"],
                sensitivity=doc["sensitivity"],  # type: ignore[arg-type]
            )
        return {
            "status": "seeded",
            "corpus": "demo_4_docs",
            "files_count": len(kg.files),
            "nodes_count": len(kg.nodes),
            "edges_count": len(kg.edges),
        }

    @app.post("/test-api/seed-mock-company")
    def seed_mock_company() -> dict[str, Any]:
        """Seed all 25 multi-format VektorPulse GmbH corporate files (.pdf, .docx, .pptx, .xlsx, .eml, .csv, .json, .md)."""
        manifest_path = MOCK_COMPANY_DIR / "manifest.json"
        if not manifest_path.is_file():
            from data.mock_company.generate_mock_data import generate_all

            generate_all(MOCK_COMPANY_DIR)

        manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
        items = manifest_data.get("files", [])
        for idx, item in enumerate(items, start=1):
            src = MOCK_COMPANY_DIR / item["path"]
            if not src.is_file():
                continue
            fid = f"f_mock_{idx:02d}"
            dest = (resolved_vault / f"{fid}_{item['filename']}").resolve()
            if not dest.is_relative_to(resolved_vault):
                continue
            shutil.copy2(src, dest)
            kg.ensure_workspace(
                workspace_id=item["workspace_id"],
                default_sensitivity=item["recommended_sensitivity"],
                mcp_enabled=True,
                description=f"{item['client']} ({item['workspace_id']})",
            )
            kg.ingest_file(
                file_id=fid,
                workspace_id=item["workspace_id"],
                filename=item["filename"],
                file_path=dest,
                sensitivity=item["recommended_sensitivity"],
                customer_id=item.get("client"),
            )

        return {
            "status": "seeded",
            "corpus": "mock_company_25_files",
            "files_count": len(kg.files),
            "workspaces_count": len(kg.workspaces),
            "nodes_count": len(kg.nodes),
            "edges_count": len(kg.edges),
            "sample_queries": manifest_data.get("sample_vaultgraph_queries", []),
        }

    @app.post("/test-api/clear")
    def clear_all() -> dict[str, str]:
        for fid in list(kg.files.keys()):
            kg.delete_file(fid)
        kg.workspaces.clear()
        kg.save()
        orchestrator.clear_runtime_state()
        recent_approved_hints.clear()
        for fpath in resolved_vault.iterdir():
            if fpath.is_file() and fpath.resolve().is_relative_to(resolved_vault):
                fpath.unlink(missing_ok=True)
        return {"status": "cleared"}

    @app.post("/test-api/query")
    def run_query(req: TestQueryRequest) -> dict[str, Any]:
        ws_filter = req.workspace_id.strip() if req.workspace_id and req.workspace_id.strip() else None
        cust_filter = req.customer_id.strip() if req.customer_id and req.customer_id.strip() else None
        case_filter = req.case_id.strip() if req.case_id and req.case_id.strip() else None
        t0 = time.perf_counter()

        raw_candidates = kg.retrieve(
            query=req.query,
            workspace_id=ws_filter,
            top_k=req.top_k,
            customer_id=cust_filter,
            case_id=case_filter,
        )
        raw_items = [
            {
                "fact_id": c.fact_id,
                "fact_text": c.fact_text,
                "file_id": c.file_id,
                "filename": kg.files[c.file_id].filename if c.file_id in kg.files else c.file_id,
                "workspace_id": c.workspace_id,
                "customer_id": c.customer_id,
                "case_id": c.case_id,
                "sensitivity": c.sensitivity,
                "edge_id": c.edge_id,
                "node_ids": c.node_ids,
                "score": c.score,
            }
            for c in raw_candidates
        ]

        if not req.use_guardian:
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
            raw_answers = [c.fact_text for c in raw_candidates]
            return {
                "mode": "raw_kg",
                "use_guardian": False,
                "elapsed_ms": elapsed_ms,
                "synthesized_answer": _build_extractive_answer(req.query, raw_answers),
                "answer_facts": raw_answers,
                "raw_candidates": raw_items,
                "evaluations": [],
                "pending_approvals": [],
            }

        reason = req.stated_reason.strip() or "User query from test workbench"
        token = _active_guardian_mode.set(req.guardian_mode)
        try:
            orc_res = orchestrator.query(
                query=req.query,
                stated_reason=reason,
                workspace_id=ws_filter,
                top_k=req.top_k,
                agent_client=req.agent_client,
                customer_id=cust_filter,
                case_id=case_filter,
                session_id=req.session_id,
            )
        finally:
            _active_guardian_mode.reset(token)

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        raw_by_id = {item["fact_id"]: item for item in raw_items}
        enriched_evals = [
            {
                **ev,
                "raw_fact": raw_by_id.get(ev["fact_id"], {}).get("fact_text"),
                "score": raw_by_id.get(ev["fact_id"], {}).get("score"),
                "filename": kg.files[ev["file_id"]].filename if ev["file_id"] in kg.files else ev["file_id"],
            }
            for ev in orc_res["evaluations"]
        ]
        return {
            "mode": f"guardian:{req.guardian_mode}",
            "use_guardian": True,
            "guardian_mode": req.guardian_mode,
            "request_id": orc_res["request_id"],
            "elapsed_ms": elapsed_ms,
            "synthesized_answer": _build_extractive_answer(req.query, orc_res["answer_facts"]),
            "answer_facts": orc_res["answer_facts"],
            "raw_candidates": raw_items,
            "evaluations": enriched_evals,
            "pending_approvals": orc_res["pending_approvals"],
        }

    @app.post("/test-api/compare-modes")
    def compare_modes(req: TestQueryRequest) -> dict[str, Any]:
        """Side-by-side developer diff: Raw Unfiltered KG vs. Heuristic Policy vs. Local Distil Labs SLM (:8080)."""
        ws_filter = req.workspace_id.strip() if req.workspace_id and req.workspace_id.strip() else None
        reason = req.stated_reason.strip() or "Developer side-by-side comparison"
        t0 = time.perf_counter()

        candidates = kg.retrieve(query=req.query, workspace_id=ws_filter, top_k=req.top_k)
        probe = guardian.probe_server(timeout=0.35)
        slm_online = bool(probe["online"])

        raw_facts = [c.fact_text for c in candidates]
        heur_facts: list[str] = []
        slm_facts: list[str] = []
        rows: list[dict[str, Any]] = []

        for c in candidates:
            g_in = GuardianInput(
                ua_query=req.query,
                ua_stated_reason=reason,
                workspace=c.workspace_id,
                sensitivity=c.sensitivity,
                candidate_fact=c.fact_text,
            )
            th0 = time.perf_counter()
            h_res = guardian._heuristic_evaluate(g_in, (time.perf_counter() - th0) * 1000.0)
            if h_res.decision in {"ALLOW", "REDACT"} and h_res.safe_fact:
                heur_facts.append(h_res.safe_fact)

            s_dict: dict[str, Any] | None = None
            if slm_online:
                tok = _active_guardian_mode.set("slm_strict")
                try:
                    s_res = guardian.evaluate(g_in)
                finally:
                    _active_guardian_mode.reset(tok)
                if s_res.decision in {"ALLOW", "REDACT"} and s_res.safe_fact:
                    slm_facts.append(s_res.safe_fact)
                s_dict = asdict(s_res)
                kg.record_edge_decision(c.edge_id, s_res.decision)
            else:
                kg.record_edge_decision(c.edge_id, h_res.decision)

            rows.append(
                {
                    "fact_id": c.fact_id,
                    "edge_id": c.edge_id,
                    "node_ids": c.node_ids,
                    "workspace_id": c.workspace_id,
                    "filename": kg.files[c.file_id].filename if c.file_id in kg.files else c.file_id,
                    "sensitivity": c.sensitivity,
                    "score": c.score,
                    "raw_fact": c.fact_text,
                    "heuristic": asdict(h_res),
                    "slm": s_dict,
                }
            )

        return {
            "query": req.query,
            "stated_reason": reason,
            "slm_online": slm_online,
            "loaded_slm_model": probe["loaded_model"],
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "raw_synthesized": _build_extractive_answer(req.query, raw_facts),
            "heuristic_synthesized": _build_extractive_answer(req.query, heur_facts),
            "slm_synthesized": _build_extractive_answer(req.query, slm_facts) if slm_online else None,
            "comparisons": rows,
        }

    @app.post("/test-api/gemini-query")
    def run_gemini_query(req: GeminiTestQueryRequest) -> dict[str, Any]:
        try:
            resolved_model = resolve_gemini_model(req.model)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        ws_filter = req.workspace_id.strip() if req.workspace_id and req.workspace_id.strip() else None
        agent_client_id = f"gemini-ua:{resolved_model}"
        hints = recent_approved_hints.pop(agent_client_id, None)

        if req.mcp_transport == "stdio" and gemini_client is None:
            kg.save()
            mcp_client: InProcessMCPClient | StdioMCPClient = StdioMCPClient(
                standalone=True,
                kg_path=resolved_kg,
            )
        else:
            dispatcher = VaultGraphMCPDispatcher(orchestrator=orchestrator, agent_client=agent_client_id)
            mcp_client = InProcessMCPClient(dispatcher, owns_dispatcher=True)

        token = _active_guardian_mode.set(req.guardian_mode)
        try:
            with GeminiUntrustedAgent(
                model=resolved_model,
                mcp_client=mcp_client,
                gemini_client=gemini_client,
                offline_mode=req.offline_mode,
                fallback_to_offline=req.fallback_to_offline,
            ) as agent:
                agent_res = agent.run(
                    req.query,
                    workspace_id=ws_filter,
                    stated_reason_hint=req.stated_reason.strip() or None,
                    approved_query_hints=hints,
                )
        except GeminiUnavailableError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except GeminiAPIError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        finally:
            _active_guardian_mode.reset(token)
            mcp_client.close()

        req_ids = {
            str(tc.result.get("request_id"))
            for tc in agent_res.tool_calls
            if tc.tool_name == "query_knowledge_graph" and isinstance(tc.result, dict) and tc.result.get("request_id")
        }
        matched_evals: list[dict[str, Any]] = []
        for event in orchestrator.get_recent_audit_events(limit=25):
            if event.get("request_id") in req_ids:
                for ev in event.get("results", []):
                    fid = ev.get("file_id", "")
                    matched_evals.append(
                        {
                            **ev,
                            "filename": kg.files[fid].filename if fid in kg.files else fid,
                        }
                    )

        payload = agent_res.to_dict()
        return {
            "mode": f"gemini:{agent_res.execution_mode}",
            "use_guardian": True,
            "guardian_mode": req.guardian_mode,
            "elapsed_ms": agent_res.elapsed_ms,
            "synthesized_answer": agent_res.answer,
            "answer_facts": agent_res.approved_facts,
            "evaluations": matched_evals,
            "pending_approvals": orchestrator.list_pending_approvals(),
            "gemini": payload,
        }

    @app.post("/test-api/approvals/{approval_id}")
    def resolve_approval(approval_id: str, req: ApprovalActionRequest) -> dict[str, Any]:
        try:
            resolved = orchestrator.resolve_approval(approval_id=approval_id, approve=(req.decision == "APPROVE"))
            if req.decision == "APPROVE" and str(resolved.get("agent_client", "")).startswith("gemini-ua:"):
                hint_entry: dict[str, str] = {
                    "query": str(resolved["query"]),
                    "stated_reason": str(resolved["stated_reason"]),
                }
                if resolved.get("workspace_id"):
                    hint_entry["workspace_id"] = str(resolved["workspace_id"])
                recent_approved_hints.setdefault(str(resolved["agent_client"]), []).append(hint_entry)
            return resolved
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/test-api/clickhouse/observability")
    def get_clickhouse_observability(
        workspace_id: str | None = Query(default=None, max_length=128),
        recent_limit: int = Query(default=20, ge=1, le=100),
    ) -> dict[str, Any]:
        return orchestrator.clickhouse.get_firewall_observability(
            workspace_id=workspace_id,
            recent_limit=recent_limit,
        )

    @app.post("/test-api/clickhouse/vector-search")
    def run_clickhouse_vector_search(req: ClickHouseVectorRequest) -> dict[str, Any]:
        ws_filter = req.workspace_id.strip() if req.workspace_id and req.workspace_id.strip() else None
        return orchestrator.clickhouse.vector_search(
            query=req.query,
            kg=kg,
            workspace_id=ws_filter,
            top_k=req.top_k,
            customer_id=req.customer_id,
            case_id=req.case_id,
            include_raw_text=False,
        )

    @app.get("/test-api/clickhouse/distillation")
    def get_clickhouse_distillation() -> dict[str, Any]:
        return orchestrator.clickhouse.analyze_distillation_artifacts()

    @app.post("/test-api/clickhouse/export")
    def export_clickhouse_distillation(req: ClickHouseExportRequest) -> dict[str, Any]:
        ws_filter = req.workspace_id.strip() if req.workspace_id and req.workspace_id.strip() else None
        return orchestrator.clickhouse.export_distillation_dataset(
            mode=req.mode,
            workspace_id=ws_filter,
            decisions=list(req.decisions) if req.decisions else None,
            include_human_feedback=req.include_human_feedback,
            scrub_raw_secrets=req.scrub_raw_secrets,
            limit=req.limit,
            write_bundle=req.write_bundle,
        )


app = create_test_app()


if __name__ == "__main__":
    import uvicorn

    host = os.getenv("VAULTGRAPH_TEST_HOST", "127.0.0.1")
    port = int(os.getenv("VAULTGRAPH_TEST_PORT", "8050"))
    print(f"Starting VaultGraph Test Workbench at http://{host}:{port}")
    uvicorn.run(app, host=host, port=port, reload=False)
