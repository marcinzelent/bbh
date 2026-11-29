"""FastAPI HTTP service for VaultGraph AI, Knowledge Graph & Guardian (`:8001`).

Implements all internal service contracts defined in ARCHITECTURE.md Section 5:
  - POST   /ai/ingest                  (admin auth required)
  - PATCH  /ai/files/{file_id}         (admin auth required)
  - DELETE /ai/files/{file_id}         (admin auth required)
  - GET    /ai/graph                   (admin auth required)
  - POST   /ai/query                   (public/MCP safe; strips approval_id unless admin-authenticated)
  - GET    /ai/audit-events            (admin auth required)
  - POST   /ai/approvals/{approval_id} (admin auth required)
"""
from __future__ import annotations

import logging
import os
import re
import secrets
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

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
from ai.guardian.client import GuardianClient, SensitivityType
from ai.kg.extractor import SUPPORTED_EXTENSIONS, read_document_text
from ai.kg.store import KnowledgeGraphStore
from ai.mcp_server.server import VaultGraphMCPDispatcher
from ai.orchestrator.pipeline import OrchestratorPipeline

logger = logging.getLogger("vaultgraph.api")
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
LOCAL_ORIGIN = r"^https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$"
CONTEXT_CONTROL_PATH = Path(__file__).resolve().parents[2] / "frontend" / "context-control"
EXTRACTION_FILE_LIMIT = 25_000_000
EXTRACTION_TEXT_LIMIT = 200_000


async def extract_local_document(
    request: Request, response: Response, extension: str = Query(min_length=2, max_length=10)
) -> dict:
    origin = request.headers.get("origin")
    if (
        request.url.hostname not in LOCAL_HOSTS
        or (origin and not re.fullmatch(LOCAL_ORIGIN, origin))
        or request.headers.get("X-Context-Control") != "extract"
    ):
        raise HTTPException(status_code=403, detail="Local Context Control access is required.")
    suffix = extension.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        raise HTTPException(status_code=415, detail="This file format cannot be indexed.")
    try:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            document = root / ("document" + suffix)
            size = 0
            with document.open("wb") as target:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > EXTRACTION_FILE_LIMIT:
                        raise HTTPException(status_code=413, detail="The original exceeds the 25 MB file limit.")
                    target.write(chunk)
            content = (await run_in_threadpool(read_document_text, document, root)).strip()
    except HTTPException:
        raise
    except Exception as exc:
        logger.info("Local document extraction failed for %s (%s)", suffix, type(exc).__name__)
        raise HTTPException(status_code=422, detail="The local parser could not extract readable text from this file.") from exc
    if len(content) > EXTRACTION_TEXT_LIMIT:
        content = content[:EXTRACTION_TEXT_LIMIT] + "\n\n[Extract limited to the first 200,000 characters]"
    response.headers["Cache-Control"] = "no-store"
    return {"content": content}


class IngestRequest(BaseModel):
    file_id: str = Field(..., min_length=1, max_length=128)
    workspace_id: str = Field(..., min_length=1, max_length=128)
    filename: str = Field(..., min_length=1, max_length=255)
    sensitivity: SensitivityType = "INTERNAL"
    mcp_enabled: bool = True
    file_path: str | None = Field(
        default=None,
        description="Absolute/relative path inside VAULTGRAPH_VAULT_ROOT. Omit if passing inline `content`.",
    )
    content: str | None = Field(
        default=None,
        description="Optional inline text content (convenient when App Backend streams parsed text directly).",
    )


class FilePatchRequest(BaseModel):
    workspace_id: str | None = Field(default=None, min_length=1, max_length=128)
    sensitivity: SensitivityType | None = None
    mcp_enabled: bool | None = None


class WorkspacePatchRequest(BaseModel):
    default_sensitivity: SensitivityType | None = None
    mcp_enabled: bool | None = None
    description: str | None = Field(default=None, max_length=500)


class QueryRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=2000)
    stated_reason: str = Field(..., min_length=1, max_length=2000)
    workspace_id: str | None = Field(default=None, max_length=128)
    top_k: int = Field(default=5, ge=1, le=20)
    agent_client: str = Field(default="offline-ua-simulator", max_length=128)


class ApprovalResolutionRequest(BaseModel):
    decision: Literal["APPROVE", "DENY"]


class GeminiAgentRequest(BaseModel):
    prompt: str = Field(..., min_length=1, max_length=4000)
    model: str = Field(default=DEFAULT_GEMINI_MODEL, min_length=2, max_length=128)
    workspace_id: str | None = Field(default=None, max_length=128)
    stated_reason: str | None = Field(default=None, max_length=2000)
    offline_mode: bool | None = None
    fallback_to_offline: bool = True


def _extract_token(request: Request) -> str:
    header_tok = request.headers.get("X-VaultGraph-Token", "").strip()
    if header_tok:
        return header_tok
    auth = request.headers.get("Authorization", "").strip()
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return ""


def create_app(
    kg_store: KnowledgeGraphStore | None = None,
    guardian_client: GuardianClient | None = None,
    orchestrator: OrchestratorPipeline | None = None,
    admin_token: str | None = None,
    gemini_client: GeminiRESTClient | None = None,
) -> FastAPI:
    kg_path = Path(os.getenv("VAULTGRAPH_KG_PATH", "./data/kg_state.json"))
    vault_root_env = (os.getenv("VAULTGRAPH_VAULT_ROOT") or "").strip()
    allowed_root = Path(vault_root_env).resolve() if vault_root_env else None

    configured_token = (admin_token if admin_token is not None else os.getenv("VAULTGRAPH_ADMIN_TOKEN", "")).strip()
    token_auto_generated = not bool(configured_token)
    effective_admin_token = configured_token or secrets.token_urlsafe(32)

    kg = kg_store or KnowledgeGraphStore(storage_path=kg_path, allowed_vault_root=allowed_root)
    guardian = guardian_client or GuardianClient()
    orc = orchestrator or OrchestratorPipeline(kg=kg, guardian=guardian)

    app = FastAPI(
        title="VaultGraph AI & Knowledge Graph Service",
        version="0.1.0",
        description="100% local Knowledge Graph ingestion, hybrid retrieval, and Distil Labs Guardian gatekeeping.",
    )

    # Restrict CORS to local UI origins only
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=LOCAL_ORIGIN,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["*"],
    )

    app.state.kg = kg
    app.state.guardian = guardian
    app.state.orchestrator = orc
    app.state.admin_token = effective_admin_token
    app.state.admin_token_auto_generated = token_auto_generated
    recent_approved_hints: dict[str, list[dict[str, str]]] = {}

    # Extraction returns text to the local browser. Only the existing admin ingestion endpoint writes to the graph.
    app.add_api_route("/context-control/api/extract", extract_local_document, methods=["POST"])
    if CONTEXT_CONTROL_PATH.is_dir():
        app.mount("/context-control", StaticFiles(directory=CONTEXT_CONTROL_PATH, html=True), name="context-control")

    def is_admin(request: Request) -> bool:
        candidate = _extract_token(request)
        return bool(candidate) and secrets.compare_digest(candidate, app.state.admin_token)

    def require_admin(request: Request) -> None:
        if not is_admin(request):
            raise HTTPException(
                status_code=401,
                detail="Admin authentication required (pass X-VaultGraph-Token or Authorization: Bearer <token>).",
                headers={"WWW-Authenticate": "Bearer"},
            )

    @app.get("/health")
    def health() -> dict:
        slm_reachable = guardian.check_health(timeout=0.5)
        warnings: list[str] = []
        if not slm_reachable:
            warnings.append(
                f"Guardian SLM server at {guardian.base_url} is unreachable (active fallback: {guardian.fallback_mode})."
            )
        if guardian.fallback_mode != "deny":
            warnings.append(
                f"GUARDIAN_FALLBACK_MODE='{guardian.fallback_mode}' is active; use 'deny' for fail-closed production."
            )
        if kg.allowed_vault_root is None:
            warnings.append("VAULTGRAPH_VAULT_ROOT is unset; file_path ingestion is blocked until configured.")

        return {
            "status": "ok" if (slm_reachable and guardian.fallback_mode == "deny") else "degraded",
            "embedder_backend": kg.embedder.backend_name,
            "guardian_base_url": guardian.base_url,
            "guardian_server_reachable": slm_reachable,
            "guardian_fallback_mode": guardian.fallback_mode,
            "vault_root_configured": kg.allowed_vault_root is not None,
            "admin_auth_enabled": True,
            "warnings": warnings,
            "workspaces_count": len(kg.workspaces),
            "files_count": len(kg.files),
            "nodes_count": len(kg.nodes),
            "edges_count": len(kg.edges),
            "chunks_count": len(kg.chunks),
        }

    @app.get("/ai/workspaces")
    def list_workspaces(request: Request, mcp_only: bool = Query(default=False)) -> dict:
        if mcp_only:
            return {"workspaces": kg.list_mcp_workspaces()}
        require_admin(request)
        return {
            "workspaces": [
                {
                    "workspace_id": ws.workspace_id,
                    "description": ws.description,
                    "default_sensitivity": ws.default_sensitivity,
                    "mcp_enabled": ws.mcp_enabled,
                }
                for ws in kg.workspaces.values()
            ]
        }

    @app.patch("/ai/workspaces/{workspace_id}", dependencies=[Depends(require_admin)])
    def update_workspace(workspace_id: str, req: WorkspacePatchRequest) -> dict:
        ws = kg.set_workspace_policy(
            workspace_id=workspace_id,
            default_sensitivity=req.default_sensitivity,
            mcp_enabled=req.mcp_enabled,
            description=req.description,
        )
        return {
            "workspace_id": ws.workspace_id,
            "description": ws.description,
            "default_sensitivity": ws.default_sensitivity,
            "mcp_enabled": ws.mcp_enabled,
        }

    @app.post("/ai/ingest", dependencies=[Depends(require_admin)])
    def ingest_document(req: IngestRequest) -> dict:
        if req.content is None and not req.file_path:
            raise HTTPException(status_code=400, detail="Provide either `file_path` or inline `content`.")
        try:
            if req.content is not None:
                return kg.ingest_text(
                    file_id=req.file_id,
                    workspace_id=req.workspace_id,
                    filename=req.filename,
                    text=req.content,
                    sensitivity=req.sensitivity,
                    mcp_enabled=req.mcp_enabled,
                )
            assert req.file_path is not None
            return kg.ingest_file(
                file_id=req.file_id,
                workspace_id=req.workspace_id,
                filename=req.filename,
                file_path=Path(req.file_path),
                sensitivity=req.sensitivity,
                mcp_enabled=req.mcp_enabled,
            )
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.patch("/ai/files/{file_id}", dependencies=[Depends(require_admin)])
    def patch_file(file_id: str, req: FilePatchRequest) -> dict:
        try:
            rec = kg.update_file_metadata(
                file_id=file_id,
                workspace_id=req.workspace_id,
                sensitivity=req.sensitivity,
                mcp_enabled=req.mcp_enabled,
            )
            return {
                "status": "updated",
                "file_id": rec.file_id,
                "workspace_id": rec.workspace_id,
                "sensitivity": rec.sensitivity,
                "mcp_enabled": rec.mcp_enabled,
            }
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=f"File not found: {file_id}") from exc

    @app.delete("/ai/files/{file_id}", dependencies=[Depends(require_admin)])
    def delete_file(file_id: str) -> dict:
        removed = kg.delete_file(file_id)
        if not removed:
            raise HTTPException(status_code=404, detail=f"File not found: {file_id}")
        return {"status": "deleted", "file_id": file_id}

    @app.get("/ai/graph", dependencies=[Depends(require_admin)])
    def get_graph(
        workspace_id: str | None = Query(default=None),
        include_disabled: bool = Query(default=False),
        include_raw_facts: bool = Query(default=False),
    ) -> dict:
        return kg.get_graph_view(
            workspace_id=workspace_id,
            include_disabled=include_disabled,
            redact_sensitive=not include_raw_facts,
        )

    @app.post("/ai/query")
    def query_vault(req: QueryRequest, request: Request) -> dict:
        raw = orc.query(
            query=req.query,
            stated_reason=req.stated_reason,
            workspace_id=req.workspace_id,
            top_k=req.top_k,
            agent_client=req.agent_client,
        )
        if is_admin(request):
            return raw

        # Never leak capability `approval_id` or internal file/node provenance to unauthenticated callers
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

    @app.get("/ai/audit-events", dependencies=[Depends(require_admin)])
    def get_audit_events(limit: int = Query(default=50, ge=1, le=250)) -> dict:
        return {
            "events": orc.get_recent_audit_events(limit=limit),
            "pending_approvals": orc.list_pending_approvals(),
        }

    @app.post("/ai/approvals/{approval_id}", dependencies=[Depends(require_admin)])
    def resolve_approval(approval_id: str, req: ApprovalResolutionRequest) -> dict:
        try:
            resolved = orc.resolve_approval(approval_id=approval_id, approve=(req.decision == "APPROVE"))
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
            raise HTTPException(status_code=404, detail=f"Approval request not found: {approval_id}") from exc
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/ai/agent/status")
    def get_gemini_agent_status() -> dict:
        configured = bool(gemini_client.is_configured) if gemini_client is not None else bool(resolve_gemini_api_key())
        offline_env = os.getenv("VAULTGRAPH_OFFLINE_MODE", "").strip().lower() in {"1", "true", "yes", "on"}
        return {
            "gemini_configured": configured,
            "default_model": resolve_gemini_model(),
            "offline_mode_env": offline_env,
            "models": list(GEMINI_MODELS.values()),
        }

    @app.post("/ai/agent/gemini", dependencies=[Depends(require_admin)])
    def run_gemini_agent(req: GeminiAgentRequest) -> dict:
        try:
            resolved_model = resolve_gemini_model(req.model)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        agent_client_id = f"gemini-ua:{resolved_model}"
        hints = recent_approved_hints.pop(agent_client_id, None)

        # Strictly unprivileged MCP dispatcher: Gemini never receives admin_token, approval_id, or raw files
        dispatcher = VaultGraphMCPDispatcher(orchestrator=orc, agent_client=agent_client_id)
        mcp_client = InProcessMCPClient(dispatcher, owns_dispatcher=True)
        try:
            with GeminiUntrustedAgent(
                model=resolved_model,
                mcp_client=mcp_client,
                gemini_client=gemini_client,
                offline_mode=req.offline_mode,
                fallback_to_offline=req.fallback_to_offline,
            ) as agent:
                result = agent.run(
                    req.prompt,
                    workspace_id=req.workspace_id,
                    stated_reason_hint=req.stated_reason,
                    approved_query_hints=hints,
                )
            return result.to_dict()
        except GeminiUnavailableError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except GeminiAPIError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        finally:
            mcp_client.close()

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    if app.state.admin_token_auto_generated:
        logger.warning(
            "VAULTGRAPH_ADMIN_TOKEN not set; generated ephemeral admin token for this process: %s",
            app.state.admin_token,
        )
    host = os.getenv("VAULTGRAPH_AI_HOST", "127.0.0.1")
    port = int(os.getenv("VAULTGRAPH_AI_PORT", "8001"))
    uvicorn.run(app, host=host, port=port, reload=False)
