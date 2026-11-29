"""FastAPI HTTP service for VaultGraph AI, Knowledge Graph & Guardian (`:8001`).

Implements all internal service contracts defined in ARCHITECTURE.md Section 5:
  - POST   /ai/ingest                  (admin auth required; supports VAULT_ONLY, customer_id, case_id)
  - PATCH  /ai/files/{file_id}         (admin auth required; dynamic sensitivity & customer/case scoping)
  - DELETE /ai/files/{file_id}         (admin auth required)
  - GET    /ai/workspaces              (admin full view or user-scoped mcp_only view)
  - PATCH  /ai/workspaces/{id}         (admin auth required; privacy_mode, redact_categories, pseudonyms, scope)
  - GET    /ai/users                   (admin auth required)
  - POST   /ai/users                   (admin auth required; issues per-user MCP token + sandbox/customer ACLs)
  - PATCH  /ai/users/{user_id}         (admin auth required)
  - DELETE /ai/users/{user_id}         (admin auth required)
  - GET    /ai/graph                   (admin auth required; filterable by workspace_id, customer_id, case_id)
  - POST   /ai/query                   (enforces user ACLs, customer/case scope, VAULT_ONLY, and policies)
  - GET    /ai/audit-events            (admin auth required; persisted in encrypted SQLite)
  - POST   /ai/approvals/{approval_id} (admin auth required; persisted in encrypted SQLite)

Local-only Context Control routes (`/context-control`) live in `ai/api/context_control.py`.
"""
from __future__ import annotations

import logging
import os
import secrets
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse, RedirectResponse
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
from ai.agents.tavily_search import TavilySearchClient
from ai.api.context_control import register_context_control
from ai.api.local_origins import cors_origin_regex
from ai.guardian.client import GuardianClient, PrivacyModeType, SensitivityType
from ai.kg.store import KnowledgeGraphStore, UserRecord, UserRoleType, default_storage_path
from ai.mcp_server.server import VaultGraphMCPDispatcher
from ai.orchestrator.pipeline import OrchestratorPipeline

logger = logging.getLogger("vaultgraph.api")


class IngestRequest(BaseModel):
    file_id: str = Field(..., min_length=1, max_length=128)
    workspace_id: str = Field(..., min_length=1, max_length=128)
    filename: str = Field(..., min_length=1, max_length=255)
    sensitivity: SensitivityType | None = Field(
        default=None,
        description="Explicit per-file override. Omit to inherit the destination workspace's default_sensitivity.",
    )
    mcp_enabled: bool = True
    customer_id: str | None = Field(default=None, max_length=128)
    case_id: str | None = Field(default=None, max_length=128)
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
    customer_id: str | None = Field(default=None, max_length=128)
    clear_customer_id: bool = False
    case_id: str | None = Field(default=None, max_length=128)
    clear_case_id: bool = False


class WorkspacePatchRequest(BaseModel):
    default_sensitivity: SensitivityType | None = None
    mcp_enabled: bool | None = None
    description: str | None = Field(default=None, max_length=500)
    privacy_mode: PrivacyModeType | None = None
    redact_categories: list[str] | None = None
    use_pseudonyms: bool | None = None
    require_customer_scope: bool | None = None


class UserUpsertRequest(BaseModel):
    user_id: str = Field(..., min_length=1, max_length=128)
    display_name: str = Field(default="", max_length=200)
    role: UserRoleType = "member"
    allowed_workspaces: list[str] = Field(default_factory=lambda: ["*"])
    allowed_customers: list[str] = Field(default_factory=lambda: ["*"])
    active: bool = True
    api_key: str | None = Field(default=None, min_length=8, max_length=256)


class UserPatchRequest(BaseModel):
    display_name: str | None = Field(default=None, max_length=200)
    role: UserRoleType | None = None
    allowed_workspaces: list[str] | None = None
    allowed_customers: list[str] | None = None
    active: bool | None = None
    rotate_api_key: bool = False


class QueryRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=2000)
    stated_reason: str = Field(..., min_length=1, max_length=2000)
    workspace_id: str | None = Field(default=None, max_length=128)
    customer_id: str | None = Field(default=None, max_length=128)
    case_id: str | None = Field(default=None, max_length=128)
    session_id: str | None = Field(default=None, max_length=128)
    user_id: str | None = Field(
        default=None,
        max_length=128,
        description="Optional user_id forwarded by an admin-authenticated App Backend.",
    )
    top_k: int = Field(default=5, ge=1, le=20)
    agent_client: str = Field(default="offline-ua-simulator", max_length=128)
    redemption_tokens: list[Annotated[str, Field(min_length=1, max_length=128)]] = Field(
        default_factory=list,
        max_length=32,
        description="One-time tokens from earlier `pending_approvals` responses, used to redeem approved facts.",
    )


class ApprovalResolutionRequest(BaseModel):
    decision: Literal["APPROVE", "DENY"]


class GeminiAgentRequest(BaseModel):
    prompt: str = Field(..., min_length=1, max_length=4000)
    model: str = Field(default=DEFAULT_GEMINI_MODEL, min_length=2, max_length=128)
    workspace_id: str | None = Field(default=None, max_length=128)
    stated_reason: str | None = Field(default=None, max_length=2000)
    offline_mode: bool | None = None
    fallback_to_offline: bool = True


class ClickHouseVectorSearchRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=2000)
    workspace_id: str | None = Field(default=None, max_length=128)
    customer_id: str | None = Field(default=None, max_length=128)
    case_id: str | None = Field(default=None, max_length=128)
    top_k: int = Field(default=5, ge=1, le=25)
    include_raw_text: bool = False


class DistillationExportRequest(BaseModel):
    mode: Literal["traces", "train"] = "traces"
    workspace_id: str | None = Field(default=None, max_length=128)
    decisions: list[Literal["ALLOW", "REDACT", "ASK_USER", "DENY"]] | None = None
    include_human_feedback: bool = True
    scrub_raw_secrets: bool = False
    limit: int = Field(default=500, ge=1, le=5000)
    write_bundle: bool = False


def _extract_admin_candidate(request: Request) -> str:
    header_tok = request.headers.get("X-VaultGraph-Token", "").strip()
    if header_tok:
        return header_tok
    auth = request.headers.get("Authorization", "").strip()
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return ""


def _extract_user_token(request: Request, admin_token: str) -> str:
    user_hdr = request.headers.get("X-VaultGraph-User-Token", "").strip()
    if user_hdr:
        return user_hdr
    auth = request.headers.get("Authorization", "").strip()
    if auth.lower().startswith("bearer "):
        bearer = auth[7:].strip()
        if bearer and not secrets.compare_digest(bearer, admin_token):
            return bearer
    return ""


def _serialize_workspace(ws: Any) -> dict[str, Any]:
    return {
        "workspace_id": ws.workspace_id,
        "description": ws.description,
        "default_sensitivity": ws.default_sensitivity,
        "mcp_enabled": ws.mcp_enabled,
        "privacy_mode": ws.privacy_mode,
        "redact_categories": list(ws.redact_categories),
        "use_pseudonyms": ws.use_pseudonyms,
        "require_customer_scope": ws.require_customer_scope,
    }


def create_app(
    kg_store: KnowledgeGraphStore | None = None,
    guardian_client: GuardianClient | None = None,
    orchestrator: OrchestratorPipeline | None = None,
    admin_token: str | None = None,
    gemini_client: GeminiRESTClient | None = None,
    tavily_client: TavilySearchClient | None = None,
    *,
    require_user_auth: bool | None = None,
) -> FastAPI:
    kg_path = default_storage_path()
    vault_root_env = (os.getenv("VAULTGRAPH_VAULT_ROOT") or "").strip()
    allowed_root = Path(vault_root_env).resolve() if vault_root_env else None

    configured_token = (admin_token if admin_token is not None else os.getenv("VAULTGRAPH_ADMIN_TOKEN", "")).strip()
    token_auto_generated = not bool(configured_token)
    effective_admin_token = configured_token or secrets.token_urlsafe(32)

    effective_require_user_auth = (
        require_user_auth
        if require_user_auth is not None
        else os.getenv("VAULTGRAPH_REQUIRE_USER_AUTH", "").strip().lower() in {"1", "true", "yes", "on"}
    )

    enable_workbench = os.getenv("VAULTGRAPH_ENABLE_WORKBENCH", "").strip().lower() in {"1", "true", "yes", "on"}
    kg = kg_store or KnowledgeGraphStore(storage_path=kg_path, allowed_vault_root=allowed_root)
    if guardian_client is not None:
        guardian = guardian_client
    elif enable_workbench:
        from ai.test_app.app import SelectableGuardianClient

        guardian = SelectableGuardianClient()
    else:
        guardian = GuardianClient()
    orc = orchestrator or OrchestratorPipeline(kg=kg, guardian=guardian)

    app = FastAPI(
        title="VaultGraph AI & Knowledge Graph Service",
        version="0.2.0",
        description=(
            "100% local Knowledge Graph ingestion, hybrid retrieval, Distil Labs Guardian gatekeeping, "
            "per-sandbox anonymization policies, customer/case isolation, and encrypted SQLite storage."
        ),
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=cors_origin_regex(),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["*"],
        expose_headers=["Mcp-Session-Id"],
    )

    app.state.kg = kg
    app.state.guardian = guardian
    app.state.orchestrator = orc
    app.state.clickhouse = orc.clickhouse
    app.state.admin_token = effective_admin_token
    app.state.admin_token_auto_generated = token_auto_generated
    app.state.require_user_auth = effective_require_user_auth
    app.state.gemini_client = gemini_client
    app.state.tavily_client = tavily_client
    recent_approved_hints: dict[str, list[dict[str, str]]] = {}
    app.state.recent_approved_hints = recent_approved_hints

    @app.get("/", include_in_schema=False)
    def root_redirect() -> RedirectResponse:
        return RedirectResponse(url="/context-control/")

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> PlainTextResponse:
        return PlainTextResponse("ok\n")

    register_context_control(app)

    if enable_workbench:
        from ai.test_app.app import register_workbench_routes

        register_workbench_routes(
            app,
            kg=kg,
            vault_root=allowed_root or Path(os.getenv("VAULTGRAPH_VAULT_ROOT", "./data/vault")),
            guardian=guardian,
            orchestrator=orc,
            gemini_client=gemini_client,
            recent_approved_hints=recent_approved_hints,
            index_path="/workbench",
        )

    def is_admin(request: Request) -> bool:
        candidate = _extract_admin_candidate(request)
        return bool(candidate) and secrets.compare_digest(candidate, app.state.admin_token)

    def require_admin(request: Request) -> None:
        if not is_admin(request):
            raise HTTPException(
                status_code=401,
                detail="Admin authentication required (pass X-VaultGraph-Token or Authorization: Bearer <token>).",
                headers={"WWW-Authenticate": "Bearer"},
            )

    def resolve_request_user(request: Request, *, claimed_user_id: str | None = None) -> UserRecord | None:
        user_tok = _extract_user_token(request, app.state.admin_token)
        if user_tok:
            user = kg.authenticate_user_token(user_tok)
            if user is None:
                raise HTTPException(
                    status_code=401,
                    detail="Invalid or inactive user token.",
                    headers={"WWW-Authenticate": "Bearer"},
                )
            if claimed_user_id and claimed_user_id.strip() != user.user_id:
                raise HTTPException(status_code=403, detail="Token user_id does not match claimed user_id.")
            return user

        if claimed_user_id and claimed_user_id.strip():
            if not is_admin(request):
                raise HTTPException(
                    status_code=401,
                    detail="Claiming `user_id` without a user bearer token requires admin App Backend authentication.",
                    headers={"WWW-Authenticate": "Bearer"},
                )
            user = kg.get_user(claimed_user_id)
            if user is None or not user.active:
                raise HTTPException(status_code=403, detail=f"Unknown or inactive user_id: {claimed_user_id}")
            return user

        if app.state.require_user_auth and not is_admin(request):
            raise HTTPException(
                status_code=401,
                detail="User authentication required (pass X-VaultGraph-User-Token or Authorization: Bearer <user_key>).",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return None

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
            "storage_backend": kg.storage_backend_name,
            "encrypted_at_rest": kg.is_encrypted_at_rest,
            "clickhouse_enabled": orc.clickhouse.is_available,
            "clickhouse_version": orc.clickhouse.clickhouse_version,
            "guardian_base_url": guardian.base_url,
            "guardian_server_reachable": slm_reachable,
            "guardian_fallback_mode": guardian.fallback_mode,
            "vault_root_configured": kg.allowed_vault_root is not None,
            "admin_auth_enabled": True,
            "user_auth_required": app.state.require_user_auth,
            "warnings": warnings,
            "workspaces_count": len(kg.workspaces),
            "files_count": len(kg.files),
            "nodes_count": len(kg.nodes),
            "edges_count": len(kg.edges),
            "chunks_count": len(kg.chunks),
            "users_count": len(kg.users),
        }

    @app.get("/ai/workspaces")
    def list_workspaces(request: Request, mcp_only: bool = Query(default=False)) -> dict:
        if mcp_only:
            user = resolve_request_user(request)
            return {"workspaces": kg.list_mcp_workspaces(user=user)}
        require_admin(request)
        return {"workspaces": [_serialize_workspace(ws) for ws in kg.workspaces.values()]}

    @app.patch("/ai/workspaces/{workspace_id}", dependencies=[Depends(require_admin)])
    def update_workspace(workspace_id: str, req: WorkspacePatchRequest) -> dict:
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
            return _serialize_workspace(ws)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/ai/users", dependencies=[Depends(require_admin)])
    def list_users() -> dict:
        return {"users": kg.list_users()}

    @app.post("/ai/users", dependencies=[Depends(require_admin)])
    def create_or_update_user(req: UserUpsertRequest) -> dict:
        try:
            user, raw_token = kg.create_or_update_user(
                user_id=req.user_id,
                display_name=req.display_name,
                role=req.role,
                allowed_workspaces=req.allowed_workspaces,
                allowed_customers=req.allowed_customers,
                active=req.active,
                raw_api_key=req.api_key,
            )
            out = user.to_public_dict()
            if raw_token is not None:
                out["api_key"] = raw_token
            return out
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.patch("/ai/users/{user_id}", dependencies=[Depends(require_admin)])
    def patch_user(user_id: str, req: UserPatchRequest) -> dict:
        if kg.get_user(user_id) is None:
            raise HTTPException(status_code=404, detail=f"User not found: {user_id}")
        user, raw_token = kg.create_or_update_user(
            user_id=user_id,
            display_name=req.display_name,
            role=req.role,
            allowed_workspaces=req.allowed_workspaces,
            allowed_customers=req.allowed_customers,
            active=req.active,
            rotate_api_key=req.rotate_api_key,
        )
        out = user.to_public_dict()
        if raw_token is not None:
            out["api_key"] = raw_token
        return out

    @app.delete("/ai/users/{user_id}", dependencies=[Depends(require_admin)])
    def delete_user(user_id: str) -> dict:
        if not kg.delete_user(user_id):
            raise HTTPException(status_code=404, detail=f"User not found: {user_id}")
        return {"status": "deleted", "user_id": user_id}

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
                    customer_id=req.customer_id,
                    case_id=req.case_id,
                )
            if req.file_path is None:
                raise HTTPException(status_code=400, detail="Provide either `file_path` or inline `content`.")
            return kg.ingest_file(
                file_id=req.file_id,
                workspace_id=req.workspace_id,
                filename=req.filename,
                file_path=Path(req.file_path),
                sensitivity=req.sensitivity,
                mcp_enabled=req.mcp_enabled,
                customer_id=req.customer_id,
                case_id=req.case_id,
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
                customer_id=req.customer_id,
                clear_customer_id=req.clear_customer_id,
                case_id=req.case_id,
                clear_case_id=req.clear_case_id,
            )
            return {
                "status": "updated",
                "file_id": rec.file_id,
                "workspace_id": rec.workspace_id,
                "sensitivity": rec.sensitivity,
                "mcp_enabled": rec.mcp_enabled,
                "customer_id": rec.customer_id,
                "case_id": rec.case_id,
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
        customer_id: str | None = Query(default=None),
        case_id: str | None = Query(default=None),
        include_disabled: bool = Query(default=False),
        include_raw_facts: bool = Query(default=False),
    ) -> dict:
        return kg.get_graph_view(
            workspace_id=workspace_id,
            customer_id=customer_id,
            case_id=case_id,
            include_disabled=include_disabled,
            redact_sensitive=not include_raw_facts,
        )

    @app.post("/ai/query")
    def query_vault(req: QueryRequest, request: Request) -> dict:
        user = resolve_request_user(request, claimed_user_id=req.user_id)
        caller_is_admin = is_admin(request)
        authenticated = caller_is_admin or user is not None
        raw = orc.query(
            query=req.query,
            stated_reason=req.stated_reason,
            workspace_id=req.workspace_id,
            top_k=req.top_k,
            agent_client=req.agent_client,
            customer_id=req.customer_id,
            case_id=req.case_id,
            session_id=req.session_id,
            user=user,
            redemption_tokens=req.redemption_tokens,
            # Anonymous callers must present the capability issued to the original requester
            require_redemption_token=not authenticated,
            # `agent_client` is only a self-reported label unless the caller authenticated
            agent_verified=authenticated,
        )
        if caller_is_admin:
            return raw

        # Never leak capability `approval_id` or internal file/node provenance to unauthenticated/UA callers
        return {
            "request_id": raw["request_id"],
            "session_id": raw.get("session_id"),
            "answer_facts": raw["answer_facts"],
            "pending_approvals": [
                {
                    "workspace_id": p["workspace_id"],
                    "sensitivity": p["sensitivity"],
                    "expires_at": p.get("expires_at"),
                    # Requester-bound capability for redeeming the grant after approval (not `approval_id`)
                    "redemption_token": p.get("redemption_token"),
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

    @app.get("/ai/analytics/observability", dependencies=[Depends(require_admin)])
    def get_clickhouse_observability(
        workspace_id: str | None = Query(default=None, max_length=128),
        recent_limit: int = Query(default=20, ge=1, le=100),
    ) -> dict:
        return orc.clickhouse.get_firewall_observability(
            workspace_id=workspace_id,
            recent_limit=recent_limit,
        )

    @app.post("/ai/analytics/vector-search", dependencies=[Depends(require_admin)])
    def run_clickhouse_vector_search(req: ClickHouseVectorSearchRequest) -> dict:
        return orc.clickhouse.vector_search(
            query=req.query,
            kg=kg,
            workspace_id=req.workspace_id,
            top_k=req.top_k,
            customer_id=req.customer_id,
            case_id=req.case_id,
            include_raw_text=req.include_raw_text,
        )

    @app.get("/ai/analytics/distillation", dependencies=[Depends(require_admin)])
    def get_clickhouse_distillation_analytics() -> dict:
        return orc.clickhouse.analyze_distillation_artifacts()

    @app.post("/ai/analytics/distillation-export", dependencies=[Depends(require_admin)])
    def export_clickhouse_distillation(req: DistillationExportRequest) -> dict:
        return orc.clickhouse.export_distillation_dataset(
            mode=req.mode,
            workspace_id=req.workspace_id,
            decisions=list(req.decisions) if req.decisions else None,
            include_human_feedback=req.include_human_feedback,
            scrub_raw_secrets=req.scrub_raw_secrets,
            limit=req.limit,
            write_bundle=req.write_bundle,
        )

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    if app.state.admin_token_auto_generated:
        # Never log the token value: startup logs are often shipped to shared systems
        logger.warning(
            "VAULTGRAPH_ADMIN_TOKEN not set; admin endpoints use a random token that is not disclosed. "
            "Set VAULTGRAPH_ADMIN_TOKEN (from a secret store) to use them."
        )
    host = os.getenv("VAULTGRAPH_AI_HOST", "127.0.0.1")
    port = int(os.getenv("VAULTGRAPH_AI_PORT", os.getenv("PORT", "8001")))
    uvicorn.run(app, host=host, port=port, reload=False)
