"""Simple standalone test web app for uploading files, inspecting the Knowledge Graph,
and querying with or without the VaultGraph Guardian agent.

Run locally:
  python3 -m ai.test_app.app
Then open:
  http://127.0.0.1:8050
"""
from __future__ import annotations

import base64
import binascii
import contextvars
import os
import re
import time
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException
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
    resolve_gemini_api_key,
    resolve_gemini_model,
)
from ai.demo_seed import DEMO_DOCUMENTS
from ai.guardian.client import GuardianClient, GuardianInput, GuardianResult, SensitivityType
from ai.kg.extractor import SUPPORTED_EXTENSIONS, sanitize_filename
from ai.kg.store import KnowledgeGraphStore
from ai.mcp_server.server import VaultGraphMCPDispatcher
from ai.orchestrator.pipeline import OrchestratorPipeline

GuardianMode = Literal["auto", "slm_strict", "heuristic"]
_active_guardian_mode: contextvars.ContextVar[GuardianMode] = contextvars.ContextVar(
    "active_guardian_mode", default="auto"
)

STATIC_DIR = Path(__file__).resolve().parent / "static"


class SelectableGuardianClient(GuardianClient):
    """GuardianClient wrapper allowing per-request selection between SLM+heuristic, strict SLM, or heuristic."""

    def evaluate(self, item: GuardianInput) -> GuardianResult:
        mode = _active_guardian_mode.get()
        if mode == "heuristic":
            t0 = time.perf_counter()
            return self._heuristic_evaluate(item, (time.perf_counter() - t0) * 1000.0)

        # Temporarily evaluate with requested fallback policy without mutating shared instance state
        t0 = time.perf_counter()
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
                        {
                            "role": "user",
                            "content": (
                                "{"
                                f'"ua_query": { _json_str(item.ua_query) }, '
                                f'"ua_stated_reason": { _json_str(item.ua_stated_reason) }, '
                                f'"workspace": { _json_str(item.workspace) }, '
                                f'"sensitivity": { _json_str(item.sensitivity) }, '
                                f'"candidate_fact": { _json_str(item.candidate_fact) }'
                                "}"
                            ),
                        },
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
            )
        except Exception:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            if mode == "auto":
                return self._heuristic_evaluate(item, elapsed_ms)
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


def _json_str(val: str) -> str:
    import json

    return json.dumps(val, ensure_ascii=False)


class UploadRequest(BaseModel):
    filename: str = Field(..., min_length=1, max_length=255)
    workspace_id: str = Field(default="general", min_length=1, max_length=128)
    sensitivity: SensitivityType = "INTERNAL"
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


class TestQueryRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=2000)
    stated_reason: str = Field(default="Testing Knowledge Graph retrieval", max_length=2000)
    workspace_id: str | None = Field(default=None, max_length=128)
    top_k: int = Field(default=5, ge=1, le=20)
    use_guardian: bool = True
    guardian_mode: GuardianMode = "auto"
    agent_client: str = Field(default="test-ui-agent", max_length=128)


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


def create_test_app(
    storage_path: Path | None = None,
    vault_root: Path | None = None,
    guardian_base_url: str | None = None,
    gemini_client: GeminiRESTClient | None = None,
) -> FastAPI:
    resolved_kg = (storage_path or Path(os.getenv("VAULTGRAPH_KG_PATH", "./data/kg_state.json"))).resolve()
    resolved_vault = (vault_root or Path(os.getenv("VAULTGRAPH_VAULT_ROOT", "./data/vault"))).resolve()
    resolved_vault.mkdir(parents=True, exist_ok=True)

    kg = KnowledgeGraphStore(storage_path=resolved_kg, allowed_vault_root=resolved_vault)
    guardian = SelectableGuardianClient(base_url=guardian_base_url, timeout_seconds=4.0)
    orchestrator = OrchestratorPipeline(kg=kg, guardian=guardian)

    app = FastAPI(
        title="VaultGraph Test Workbench",
        version="0.1.0",
        description="Simple test app for file upload, Knowledge Graph inspection, and optional Guardian gatekeeping.",
    )
    app.state.kg = kg
    app.state.vault_root = resolved_vault
    app.state.guardian = guardian
    app.state.orchestrator = orchestrator
    recent_approved_hints: dict[str, list[dict[str, str]]] = {}

    @app.get("/", include_in_schema=False)
    def serve_index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/test-api/state")
    def get_state(workspace_id: str | None = None) -> dict:
        slm_online = guardian.check_health(timeout=0.35)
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
        return {
            "status": {
                "slm_online": slm_online,
                "guardian_base_url": guardian.base_url,
                "embedder_backend": kg.embedder.backend_name,
                "supported_extensions": sorted(SUPPORTED_EXTENSIONS),
                "vault_root": str(resolved_vault),
                "kg_path": str(resolved_kg),
                "gemini_configured": gemini_configured,
                "gemini_default_model": resolve_gemini_model(),
                "gemini_models": list(GEMINI_MODELS.values()),
                "counts": {
                    "workspaces": len(kg.workspaces),
                    "files": len(kg.files),
                    "nodes": len(kg.nodes),
                    "edges": len(kg.edges),
                    "chunks": len(kg.chunks),
                },
            },
            "workspaces": [asdict(ws) for ws in kg.workspaces.values()],
            "files": [asdict(f) for f in kg.files.values()],
            "graph": {
                "nodes": graph["nodes"],
                "edges": enriched_edges,
            },
            "pending_approvals": orchestrator.list_pending_approvals(),
        }

    @app.post("/test-api/upload")
    def upload_document(req: UploadRequest) -> dict:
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
            )
        except Exception as exc:
            dest_path.unlink(missing_ok=True)
            raise HTTPException(status_code=400, detail=f"Ingestion failed: {exc}") from exc

        return {**summary, "filename": safe_name, "workspace_id": ws_id, "sensitivity": req.sensitivity}

    @app.patch("/test-api/files/{file_id}")
    def update_file(file_id: str, req: FileUpdateRequest) -> dict:
        try:
            rec = kg.update_file_metadata(
                file_id=file_id,
                workspace_id=req.workspace_id,
                sensitivity=req.sensitivity,
                mcp_enabled=req.mcp_enabled,
            )
            return asdict(rec)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"File not found: {file_id}") from exc

    @app.delete("/test-api/files/{file_id}")
    def remove_file(file_id: str) -> dict:
        if not kg.delete_file(file_id):
            raise HTTPException(status_code=404, detail=f"File not found: {file_id}")
        for candidate in resolved_vault.glob(f"{file_id}_*"):
            if candidate.is_file() and candidate.resolve().is_relative_to(resolved_vault):
                candidate.unlink(missing_ok=True)
        return {"status": "deleted", "file_id": file_id}

    @app.post("/test-api/seed-demo")
    def seed_demo() -> dict:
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
            "files_count": len(kg.files),
            "nodes_count": len(kg.nodes),
            "edges_count": len(kg.edges),
        }

    @app.post("/test-api/clear")
    def clear_all() -> dict:
        for fid in list(kg.files.keys()):
            kg.delete_file(fid)
        kg.workspaces.clear()
        kg.save()
        for fpath in resolved_vault.iterdir():
            if fpath.is_file() and fpath.resolve().is_relative_to(resolved_vault):
                fpath.unlink(missing_ok=True)
        return {"status": "cleared"}

    @app.post("/test-api/query")
    def run_query(req: TestQueryRequest) -> dict:
        ws_filter = req.workspace_id.strip() if req.workspace_id and req.workspace_id.strip() else None
        t0 = time.perf_counter()

        # Raw retrieval is always computed so the UI can show raw hits or Guardian-filtered hits
        raw_candidates = kg.retrieve(query=req.query, workspace_id=ws_filter, top_k=req.top_k)
        raw_items = [
            {
                "fact_id": c.fact_id,
                "fact_text": c.fact_text,
                "file_id": c.file_id,
                "filename": kg.files[c.file_id].filename if c.file_id in kg.files else c.file_id,
                "workspace_id": c.workspace_id,
                "sensitivity": c.sensitivity,
                "edge_id": c.edge_id,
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

    @app.post("/test-api/gemini-query")
    def run_gemini_query(req: GeminiTestQueryRequest) -> dict:
        try:
            resolved_model = resolve_gemini_model(req.model)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        ws_filter = req.workspace_id.strip() if req.workspace_id and req.workspace_id.strip() else None
        agent_client_id = f"gemini-ua:{resolved_model}"
        hints = recent_approved_hints.pop(agent_client_id, None)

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

        # Collect Guardian audit evaluations triggered by this Gemini run's MCP tool calls
        req_ids = {
            str(tc.result.get("request_id"))
            for tc in agent_res.tool_calls
            if tc.tool_name == "query_knowledge_graph" and isinstance(tc.result, dict) and tc.result.get("request_id")
        }
        matched_evals: list[dict] = []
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
    def resolve_approval(approval_id: str, req: ApprovalActionRequest) -> dict:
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

    return app


app = create_test_app()


if __name__ == "__main__":
    import uvicorn

    host = os.getenv("VAULTGRAPH_TEST_HOST", "127.0.0.1")
    port = int(os.getenv("VAULTGRAPH_TEST_PORT", "8050"))
    print(f"Starting VaultGraph Test Workbench at http://{host}:{port}")
    uvicorn.run(app, host=host, port=port, reload=False)
