"""Local-only routes for the Context Control frontend (`frontend/context-control/`).

Bridges the Context Control UI with the VaultGraph AI, Knowledge Graph, Distil Labs Guardian SLM,
and MCP pipeline:
  1. Static frontend served at `/context-control`
  2. Local multi-format document extraction at `POST /context-control/api/extract`
  3. Full Connected Workspace API at `/context-control/api/v1/*`:
     - Markdown context documents + combined `CONTEXT.md` export synced live into `KnowledgeGraphStore`
     - Context Library original file sync (`MCP + Local`, `Local only` -> `VAULT_ONLY`, `No AI access`)
     - Hybrid BM25 + 384d vector context resolution (`POST /context/resolve`) & search (`POST /search`)
     - Live MCP activity feed, sharing policy (`low`/`medium`/`high`), connector toggles, and
       one-click `ASK_USER` human approvals wired directly to `OrchestratorPipeline`
     - Live MCP / Distil Labs Guardian / Gemini 4 Untrusted Agent request tester (`POST /test-request`)
  4. Local AI runtime at `/context-control/api/runtime/*` (`/chat`, `/organize`, `/organize-context`,
     `/capture-chat`, `/transcribe`)
  5. Streamable HTTP MCP JSON-RPC 2.0 endpoint at `/mcp` (`GET` & `POST`)
"""
from __future__ import annotations

import copy
import json
import logging
import mimetypes
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Literal

import numpy as np
from fastapi import APIRouter, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from ai.agents.gemini_ua import (
    DEFAULT_GEMINI_MODEL,
    GEMINI_MODELS,
    GeminiAPIError,
    GeminiUnavailableError,
    GeminiUntrustedAgent,
    InProcessMCPClient,
    resolve_gemini_api_key,
    resolve_gemini_model,
)
from ai.agents.tavily_search import resolve_tavily_api_key
from ai.api.context_control_runtime import build_runtime_router
from ai.api.local_origins import (
    LOCAL_HOSTS,
    LOCAL_ORIGIN,
    is_allowed_origin,
    is_allowed_request_host,
    is_public_mode,
)
from ai.guardian.client import SensitivityType
from ai.kg.extractor import SUPPORTED_EXTENSIONS, read_document_text, sanitize_filename
from ai.kg.store import KnowledgeGraphStore
from ai.mcp_server.server import MCP_PROTOCOL_VERSION, VaultGraphMCPDispatcher
from ai.orchestrator.pipeline import OrchestratorPipeline

logger = logging.getLogger("vaultgraph.api")
CONTEXT_CONTROL_PATH = Path(__file__).resolve().parents[2] / "frontend" / "context-control"
EXTRACTION_FILE_LIMIT = 25_000_000
EXTRACTION_TEXT_LIMIT = 200_000


def _is_cloud_uploads_enabled() -> bool:
    """Return True when cloud-backed original file storage is enabled (e.g. GCP Cloud Run GCS mount)."""
    return os.getenv("VAULTGRAPH_CLOUD_UPLOADS", "").strip().lower() in {"1", "true", "yes", "on"}

ContextLevel = Literal["low", "medium", "high"]
LibrarySensitivity = Literal["public", "internal", "confidential", "secret"]
LibraryAccess = Literal["mcp", "local", "off"]

_LEVEL_TO_SENSITIVITY: dict[ContextLevel, SensitivityType] = {
    "low": "PUBLIC",
    "medium": "INTERNAL",
    "high": "CONFIDENTIAL",
}

_SENSITIVITY_TO_LEVEL: dict[str, ContextLevel] = {
    "PUBLIC": "low",
    "INTERNAL": "medium",
    "CONFIDENTIAL": "high",
    "SECRET": "high",
    "VAULT_ONLY": "high",
    "RESTRICTED": "high",
}

_LIB_SENS_TO_KG: dict[LibrarySensitivity, SensitivityType] = {
    "public": "PUBLIC",
    "internal": "INTERNAL",
    "confidential": "CONFIDENTIAL",
    "secret": "SECRET",
}

_COMMON_QUERY_WORDS = frozenset(
    "what which how this from with about current am are our the does could would please show list "
    "summarise summarize ask want know who have can into only also much then where".split()
)


def _utc_now_iso(offset_hours: float = 0.0) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=offset_hours)).isoformat().replace("+00:00", "Z")


def _default_starter_state() -> dict[str, Any]:
    docs = [
        {
            "id": "business",
            "title": "Business",
            "name": "BUSINESS.md",
            "icon": "briefcase",
            "color": "purple",
            "level": "low",
            "version": "v1",
            "updated": _utc_now_iso(-0.25),
            "reviewedAt": _utc_now_iso(-0.25),
            "freshness": "current",
            "description": "Business model, positioning and current goals.",
            "content": (
                "# Business\n\n"
                "## Positioning\n"
                "Studio Nord builds a context control layer for teams. It brings company knowledge into one "
                "workspace and shares task-relevant excerpts with agents.\n\n"
                "## Business model\n"
                "The team plan is billed per workspace. Its first customers are small product teams that work "
                "with multiple AI assistants.\n\n"
                "## Current goals\n"
                "- Onboard three pilot workspaces in December.\n"
                "- Reduce the time to the first approved MCP request to under five minutes.\n"
                "- Make each sharing decision traceable in the activity log.\n"
            ),
        },
        {
            "id": "product",
            "title": "Product",
            "name": "PRODUCT.md",
            "icon": "cube",
            "color": "blue",
            "level": "low",
            "version": "v1",
            "updated": _utc_now_iso(-2.0),
            "reviewedAt": _utc_now_iso(-2.0),
            "freshness": "current",
            "description": "Product vision, core features and the next milestone.",
            "content": (
                "# Product\n\n"
                "## Product vision\n"
                "Give teams a shared place to maintain company context and let agents request the parts "
                "relevant to a task.\n\n"
                "## Core features\n"
                "- A context library with editable Markdown files.\n"
                "- MCP requests with section-level context selection.\n"
                "- Sensitivity rules and an activity log for sharing decisions.\n\n"
                "## Next milestone\n"
                "The pilot release supports documented approvals per request and a full-context export.\n"
            ),
        },
        {
            "id": "investors",
            "title": "Investors",
            "name": "INVESTORS.md",
            "icon": "trend",
            "color": "peach",
            "level": "high",
            "version": "v1",
            "updated": _utc_now_iso(-24.0),
            "reviewedAt": _utc_now_iso(-24.0),
            "freshness": "current",
            "description": "Fundraising notes, investor conversations and metrics.",
            "content": (
                "# Investors\n\n"
                "## Funding\n"
                "Studio Nord is preparing a pre-seed round. The fundraising target is €1.2 million.\n\n"
                "## Investor conversations\n"
                "Two introductory meetings are ready. The briefing materials include a product walkthrough "
                "and feedback from the pilot programme.\n\n"
                "## Internal metrics\n"
                "The current runway is twelve months. The team reviews this figure monthly.\n"
            ),
        },
        {
            "id": "team",
            "title": "Team",
            "name": "TEAM.md",
            "icon": "users",
            "color": "green",
            "level": "medium",
            "version": "v1",
            "updated": _utc_now_iso(-48.0),
            "reviewedAt": _utc_now_iso(-48.0),
            "freshness": "current",
            "description": "Roles, ownership and how the team works together.",
            "content": (
                "# Team\n\n"
                "## Responsibilities\n"
                "- Lena Fischer leads product and design.\n"
                "- Mara Engel owns backend development and MCP.\n"
                "- Noah Weber supports pilot customers and handles support requests.\n\n"
                "## Collaboration\n"
                "Key decisions live in the relevant context file. The team reviews open changes every Tuesday.\n\n"
                "## Onboarding\n"
                "New teammates start with the Business, Product and Operations files.\n"
            ),
        },
        {
            "id": "brand",
            "title": "Brand & voice",
            "name": "BRAND.md",
            "icon": "palette",
            "color": "pink",
            "level": "low",
            "version": "v1",
            "updated": _utc_now_iso(-72.0),
            "reviewedAt": _utc_now_iso(-72.0),
            "freshness": "current",
            "description": "Brand values, writing style and communication examples.",
            "content": (
                "# Brand & voice\n\n"
                "## Writing style\n"
                "Write clearly, directly and naturally. Use short sentences and introduce technical terms "
                "where they help the reader.\n\n"
                "## Brand values\n"
                "- Transparency: make sharing decisions traceable.\n"
                "- Care: record where context came from and who owns it.\n"
                "- Simplicity: keep common tasks short and easy to follow.\n\n"
                "## Example\n"
                "“The agent received two sections” gives the reader the result in plain language.\n"
            ),
        },
        {
            "id": "operations",
            "title": "Operations",
            "name": "OPERATIONS.md",
            "icon": "workflow",
            "color": "slate",
            "level": "medium",
            "version": "v1",
            "updated": _utc_now_iso(-168.0),
            "reviewedAt": _utc_now_iso(-168.0),
            "freshness": "review",
            "description": "Internal workflows, approvals and operating policies.",
            "content": (
                "# Operations\n\n"
                "## MCP approvals\n"
                "The default policy automatically shares relevant excerpts labelled low or medium sensitivity. "
                "High-sensitivity excerpts require individual approval.\n\n"
                "## Context review\n"
                "File owners review changes before accepting them. The next review takes place during the "
                "weekly team meeting.\n\n"
                "## Support\n"
                "The team records pilot customer requests and prioritises them by urgency.\n"
            ),
        },
    ]
    ops_content = docs[5]["content"]
    suggestions = [
        {
            "id": "weekly",
            "docId": "operations",
            "title": "Clarify the context review schedule",
            "instruction": "Specify when the team reviews and publishes approved changes.",
            "version": "s1",
            "documentVersion": "v1",
            "original": ops_content,
            "proposed": ops_content.replace(
                "The next review takes place during the weekly team meeting.",
                "The team reviews changes during its Tuesday meeting and records approved updates in the context library.",
            ),
        }
    ]
    agents = [
        {"id": "claude", "name": "Claude", "color": "peach", "enabled": True, "version": "a1"},
        {"id": "chatgpt", "name": "ChatGPT", "color": "green", "enabled": True, "version": "a1"},
        {"id": "cursor", "name": "Cursor", "color": "blue", "enabled": True, "version": "a1"},
        {"id": "gemini", "name": "Gemini 4 UA", "color": "purple", "enabled": True, "version": "a1"},
    ]
    return {
        "initialized": True,
        "account_name": "VaultGraph Local",
        "policy": {"threshold": "medium", "version": "p1"},
        "checkedAt": _utc_now_iso(),
        "documents": docs,
        "suggestions": suggestions,
        "agents": agents,
        "library_files": {},
        "seq": 2,
    }


def _split_markdown_sections(doc: dict[str, Any]) -> list[dict[str, Any]]:
    """Split a Markdown document into heading-scoped sections matching `services.js` `sections()`."""
    parts: list[dict[str, Any]] = []
    fence = ""
    heading = str(doc["title"])
    lines: list[str] = []
    fence_re = re.compile(r"^ {0,3}(`{3,}|~{3,})")

    def flush() -> None:
        nonlocal lines
        text = "\n".join(lines).strip("\n")
        if text.strip():
            parts.append(
                {
                    "docId": str(doc["id"]),
                    "index": len(parts),
                    "name": str(doc["name"]),
                    "level": str(doc["level"]),
                    "heading": heading,
                    "text": text,
                }
            )
        lines = []

    for line in str(doc.get("content") or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if fence:
            lines.append(line)
            closing = fence_re.match(line)
            if closing and closing.group(1)[0] == fence[0] and len(closing.group(1)) >= len(fence) and line.strip() == closing.group(1):
                fence = ""
            continue
        m_fence = fence_re.match(line)
        m_title = None if m_fence else re.match(r"^ {0,3}#{1,6}[ \t]+(.+)$", line)
        if m_title:
            flush()
            heading = m_title.group(1).strip()
        else:
            if m_fence:
                fence = m_fence.group(1)
            lines.append(line)
    flush()
    return parts


def _strip_fact_prefix(text: str) -> str:
    cleaned = re.sub(r"^\[Triple\]\s*[^\n]*?->\s*[A-Z0-9_]+\s*->\s*.{1,95}?(?:\.{4}|\.)\s+", "", text).strip()
    return cleaned or text.strip()


class DocumentWriteRequest(BaseModel):
    title: str | None = Field(default=None, max_length=70)
    description: str | None = Field(default=None, max_length=130)
    level: ContextLevel | None = None
    content: str = Field(..., max_length=250_000)


class CollectionChangeItem(BaseModel):
    id: str = Field(..., min_length=1, max_length=120)
    version: str = Field(..., min_length=1, max_length=120)
    content: str = Field(..., min_length=1, max_length=250_000)


class CollectionWriteRequest(BaseModel):
    changes: list[CollectionChangeItem] = Field(..., min_length=1, max_length=50)


class SearchRequest(BaseModel):
    query: str = Field(default="", max_length=500)


class ContextResolveRequest(BaseModel):
    prompt: str = Field(..., min_length=1, max_length=4_000)
    docId: str | None = Field(default=None, max_length=120)


class ActivityDecisionRequest(BaseModel):
    decision: Literal["approved", "rejected"]


class PolicyUpdateRequest(BaseModel):
    threshold: ContextLevel


class AgentPatchRequest(BaseModel):
    enabled: bool


class SuggestionDecisionRequest(BaseModel):
    action: Literal["apply", "dismiss"]
    documentVersion: str = Field(..., min_length=1, max_length=120)


class LibraryFileSyncRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    folder: str = Field(default="", max_length=128)
    folderName: str = Field(default="", max_length=200)
    sensitivity: LibrarySensitivity = "internal"
    access: LibraryAccess = "mcp"
    trashed: bool = False
    content: str | None = Field(default=None, max_length=250_000)


class TestMCPRequest(BaseModel):
    prompt: str = Field(..., min_length=1, max_length=4_000)
    statedReason: str = Field(default="", max_length=2_000)
    agent: str = Field(default="claude", min_length=1, max_length=128)
    actor: str | None = Field(default=None, max_length=120)
    workspaceId: str | None = Field(default=None, max_length=128)
    offlineMode: bool | None = None


def _verify_local_request(request: Request, *, write: bool = False) -> None:
    origin = request.headers.get("origin")
    sec_site = (request.headers.get("sec-fetch-site") or "").lower()
    if not is_allowed_request_host(request):
        raise HTTPException(status_code=403, detail="Local Context Control access is required.")
    if origin and not is_allowed_origin(request, origin):
        raise HTTPException(status_code=403, detail="Cross-origin access is not permitted.")
    if sec_site == "cross-site":
        raise HTTPException(status_code=403, detail="Cross-site requests are not permitted.")
    if write:
        ctype = (request.headers.get("content-type") or "").lower()
        has_guard = bool(
            (origin and is_allowed_origin(request, origin))
            or request.headers.get("If-Match")
            or request.headers.get("X-Context-Control")
            or "application/json" in ctype
        )
        if not has_guard:
            raise HTTPException(status_code=403, detail="Write request requires local origin or JSON/ETag headers.")


def _parse_if_match(request: Request) -> str:
    raw = (request.headers.get("If-Match") or "").strip()
    if not raw:
        raise HTTPException(status_code=412, detail="Missing If-Match version header.")
    if raw.startswith("W/"):
        raw = raw[2:].strip()
    if len(raw) >= 2 and raw[0] == '"' and raw[-1] == '"':
        raw = raw[1:-1]
    if not raw:
        raise HTTPException(status_code=412, detail="Invalid If-Match version header.")
    return raw


class ContextControlBackend:
    """Thread-safe bridge mapping Context Control's workspace model onto VaultGraph's KG & Orchestrator."""

    def __init__(self, app: FastAPI) -> None:
        self.app = app
        self._lock = threading.RLock()
        self._state: dict[str, Any] | None = None

        kg: KnowledgeGraphStore = app.state.kg
        if kg.sqlite_backend is not None:
            persisted = kg.sqlite_backend.load_cc_state()
            if persisted and persisted.get("initialized"):
                self._state = persisted
                self._apply_runtime_hooks_unlocked()

    @property
    def kg(self) -> KnowledgeGraphStore:
        return self.app.state.kg

    @property
    def orchestrator(self) -> OrchestratorPipeline:
        return self.app.state.orchestrator

    def _next_rev(self, prefix: str) -> str:
        assert self._state is not None
        seq = int(self._state.get("seq", 1)) + 1
        self._state["seq"] = seq
        return f"{prefix}{seq}"

    def _persist_unlocked(self) -> None:
        if self._state is not None and self.kg.sqlite_backend is not None:
            self.kg.sqlite_backend.save_cc_state(self._state)

    def _apply_runtime_hooks_unlocked(self) -> None:
        if self._state is None:
            return
        threshold = self._state.get("policy", {}).get("threshold", "medium")
        if threshold in {"low", "medium", "high"}:
            self.orchestrator.sharing_threshold = threshold  # type: ignore[assignment]
        self.orchestrator.agent_access_check = self.check_agent_enabled

    def ensure_initialized(self) -> dict[str, Any]:
        with self._lock:
            if self._state is not None:
                return self._state
            if self.kg.sqlite_backend is not None:
                persisted = self.kg.sqlite_backend.load_cc_state()
                if persisted and persisted.get("initialized"):
                    self._state = persisted
                    self._apply_runtime_hooks_unlocked()
                    self._ensure_docs_indexed_unlocked()
                    return self._state

            self._state = _default_starter_state()
            self._apply_runtime_hooks_unlocked()
            self._ensure_docs_indexed_unlocked()
            self._persist_unlocked()
            return self._state

    def _doc_kg_file_id(self, doc_id: str) -> str:
        return f"cc_doc_{doc_id}"

    def _lib_kg_file_id(self, file_id: str) -> str:
        return f"cc_lib_{file_id}"

    def _ingest_context_doc_unlocked(self, doc: dict[str, Any]) -> None:
        doc_id = str(doc["id"])
        sens = _LEVEL_TO_SENSITIVITY[doc["level"]]
        self.kg.ensure_workspace(
            workspace_id=doc_id,
            default_sensitivity=sens,
            mcp_enabled=True,
            description=str(doc.get("description") or doc["title"]),
        )
        self.kg.ingest_text(
            file_id=self._doc_kg_file_id(doc_id),
            workspace_id=doc_id,
            filename=str(doc["name"]),
            text=str(doc["content"]),
            sensitivity=sens,
            mcp_enabled=True,
        )

    def _ensure_docs_indexed_unlocked(self) -> None:
        assert self._state is not None
        for doc in self._state["documents"]:
            kg_fid = self._doc_kg_file_id(doc["id"])
            if kg_fid not in self.kg.files:
                self._ingest_context_doc_unlocked(doc)

    def map_agent_identity(self, agent_client: str) -> tuple[str, str]:
        low = (agent_client or "").strip().lower()
        if "claude" in low:
            return "claude", "Claude"
        if "chatgpt" in low or "openai" in low:
            return "chatgpt", "ChatGPT"
        if "cursor" in low:
            return "cursor", "Cursor"
        if "gemini" in low:
            if ":" in agent_client:
                tier = agent_client.split(":", 1)[1].replace("gemini-4-", "").capitalize()
                return "gemini", f"Gemini 4 ({tier})"
            return "gemini", "Gemini 4 UA"
        return "unknown", (agent_client.strip() or "Unknown agent")

    def check_agent_enabled(self, agent_client: str) -> tuple[bool, str | None]:
        with self._lock:
            if self._state is None:
                return True, None
            agent_id, _ = self.map_agent_identity(agent_client)
            if agent_id == "unknown":
                if agent_client.strip().lower() == "unknown":
                    return False, "This MCP client is not active."
                return True, None
            for ag in self._state.get("agents", []):
                if ag["id"] == agent_id and not ag.get("enabled", True):
                    return False, f"MCP access for {ag['name']} is paused in Context Control Connections."
            return True, None

    def _public_doc(self, doc: dict[str, Any], *, include_content: bool = False) -> dict[str, Any]:
        keys = [
            "id",
            "title",
            "name",
            "description",
            "icon",
            "color",
            "level",
            "version",
            "updated",
            "reviewedAt",
            "freshness",
        ]
        out = {k: doc[k] for k in keys if doc.get(k) is not None}
        if include_content:
            out["content"] = doc["content"]
        return out

    def _mcp_endpoint(self, request: Request) -> str:
        forwarded_proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
        scheme = forwarded_proto if forwarded_proto in {"http", "https"} else (
            request.url.scheme if request.url.scheme in {"http", "https"} else "http"
        )
        forwarded_host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").split(",")[0].strip()
        if forwarded_host:
            return f"{scheme}://{forwarded_host}/mcp"
        host = request.url.hostname or "127.0.0.1"
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        port = f":{request.url.port}" if request.url.port else ""
        return f"{scheme}://{host}{port}/mcp"

    def _resolve_file_display(self, file_id: str) -> tuple[str, str]:
        """Return `(docId_for_excerpt, display_filename)` for a KG `file_id`."""
        state = self._state or {}
        if file_id.startswith("cc_doc_"):
            doc_id = file_id[len("cc_doc_") :]
            for d in state.get("documents", []):
                if d["id"] == doc_id:
                    return doc_id, str(d["name"])
            return doc_id, f"{doc_id.upper()}.md"
        if file_id.startswith("cc_lib_"):
            lib_id = file_id[len("cc_lib_") :]
            lib_meta = state.get("library_files", {}).get(lib_id)
            if lib_meta:
                return lib_id, str(lib_meta.get("name") or lib_id)
        frec = self.kg.files.get(file_id)
        if frec is not None:
            return file_id, frec.filename
        return file_id or "vault", file_id or "Vault policy"

    def _build_activity_entry(self, event: dict[str, Any], *, include_details: bool = False) -> dict[str, Any]:
        state = self.ensure_initialized()
        req_id = str(event["request_id"])
        raw_agent = str(event.get("agent_client") or "mcp-client")
        agent_id, agent_name = self.map_agent_identity(raw_agent)

        user_id = event.get("user_id")
        actor = "Vault Owner"
        if user_id:
            u_rec = self.kg.get_user(str(user_id))
            actor = u_rec.display_name if (u_rec and u_rec.display_name) else str(user_id)
        elif raw_agent.startswith("cc-test:"):
            parts = raw_agent.split(":", 2)
            actor = parts[2] if len(parts) == 3 and parts[2] else "Vault Owner"
        else:
            actor = "Local MCP"

        with self.orchestrator._lock:
            self.orchestrator._purge_expired_unlocked()
            approvals_by_id = {
                aid: apr
                for aid, apr in self.orchestrator.pending_approvals.items()
                if apr.request_id == req_id
            }

        shared_excerpts: list[dict[str, Any]] = []
        pending_excerpts: list[dict[str, Any]] = []
        withheld_by_file: dict[str, dict[str, int]] = {}
        reasons_seen: list[str] = []

        has_pending = False
        has_approved = False
        has_denied_approval = False

        results = event.get("results") or []
        for idx, ev in enumerate(results):
            file_id = str(ev.get("file_id") or "")
            doc_id, filename = self._resolve_file_display(file_id)
            sens = str(ev.get("sensitivity") or "INTERNAL")
            level = _SENSITIVITY_TO_LEVEL.get(sens, "high")
            apr_id = ev.get("approval_id")
            apr = approvals_by_id.get(str(apr_id)) if apr_id else None
            ev_reason = str(ev.get("reason") or "").strip()
            if ev_reason and ev_reason not in reasons_seen:
                reasons_seen.append(ev_reason)

            if apr is not None:
                fact_clean = _strip_fact_prefix(apr.candidate_fact)
                if apr.status == "APPROVED":
                    has_approved = True
                    shared_excerpts.append(
                        {
                            "docId": doc_id,
                            "index": len(shared_excerpts),
                            "name": filename,
                            "heading": f"Approved · {sens}",
                            "level": level,
                            "text": fact_clean,
                        }
                    )
                elif apr.status == "PENDING":
                    has_pending = True
                    pending_excerpts.append(
                        {
                            "docId": doc_id,
                            "index": len(pending_excerpts),
                            "name": filename,
                            "heading": f"Awaiting approval · {sens}",
                            "level": level,
                            "text": f"{fact_clean}\n\n*Guardian: {ev_reason}*" if ev_reason else fact_clean,
                        }
                    )
                    bucket = withheld_by_file.setdefault(filename, {"total": 0, "needsApproval": 0})
                    bucket["total"] += 1
                    bucket["needsApproval"] += 1
                else:
                    if apr.status == "DENIED":
                        has_denied_approval = True
                    pending_excerpts.append(
                        {
                            "docId": doc_id,
                            "index": len(pending_excerpts),
                            "name": filename,
                            "heading": f"{apr.status.capitalize()} · {sens}",
                            "level": level,
                            "text": f"{fact_clean}\n\n*Guardian: {ev_reason}*" if ev_reason else fact_clean,
                        }
                    )
                    bucket = withheld_by_file.setdefault(filename, {"total": 0, "needsApproval": 0})
                    bucket["total"] += 1
                    if apr.status == "DENIED":
                        bucket["needsApproval"] += 1
            elif ev.get("decision") in {"ALLOW", "REDACT"} and ev.get("safe_fact"):
                safe_clean = _strip_fact_prefix(str(ev["safe_fact"]))
                dec_label = "Guardian REDACT" if ev.get("decision") == "REDACT" else "Guardian ALLOW"
                text_body = f"{safe_clean}\n\n*{dec_label}: {ev_reason}*" if ev_reason else safe_clean
                shared_excerpts.append(
                    {
                        "docId": doc_id,
                        "index": len(shared_excerpts),
                        "name": filename,
                        "heading": f"{dec_label} · {sens}",
                        "level": level,
                        "text": text_body,
                    }
                )
            else:
                bucket = withheld_by_file.setdefault(filename, {"total": 0, "needsApproval": 0})
                bucket["total"] += 1

        if has_pending:
            status = "pending"
        elif has_approved:
            status = "approved"
        elif has_denied_approval:
            status = "rejected"
        elif shared_excerpts:
            status = "allowed"
        else:
            status = "blocked"

        if status not in {"pending", "rejected"}:
            pending_excerpts = []

        withheld_files = [
            {"name": fname, "total": counts["total"], "needsApproval": min(counts["needsApproval"], counts["total"])}
            for fname, counts in withheld_by_file.items()
            if counts["total"] > 0
        ]
        withheld_count = sum(item["total"] for item in withheld_files)
        threshold: ContextLevel = state["policy"]["threshold"]
        raw_ver = f"{req_id}-{status}-{len(shared_excerpts)}-{withheld_count}"
        safe_ver = re.sub(r"[^A-Za-z0-9._:-]", "-", raw_ver)[:120]

        summary: dict[str, Any] = {
            "id": req_id,
            "version": safe_ver,
            "agentId": agent_id,
            "agent": agent_name,
            "actor": actor,
            "prompt": str(event.get("query") or ""),
            "date": str(event.get("timestamp") or _utc_now_iso()),
            "status": status,
            "threshold": threshold,
            "sharedCount": len(shared_excerpts),
            "withheldCount": withheld_count,
        }
        if not include_details:
            return summary

        stated_reason = str(event.get("stated_reason") or "").strip()
        reason_parts: list[str] = []
        if stated_reason:
            reason_parts.append(f"Stated purpose: {stated_reason}.")
        if not results and status == "blocked":
            reason_parts.append("No matching facts were found in MCP-enabled workspaces.")
        elif reasons_seen and status in {"blocked", "pending", "rejected"}:
            reason_parts.append(reasons_seen[0])

        detail = {
            **summary,
            "shared": shared_excerpts,
            "pending": pending_excerpts,
            "withheldFiles": withheld_files,
        }
        if reason_parts:
            detail["reason"] = " ".join(reason_parts)
        return detail

    def get_snapshot(self, request: Request) -> dict[str, Any]:
        with self._lock:
            state = self.ensure_initialized()
            mcp_url = self._mcp_endpoint(request)
            now = datetime.now(timezone.utc)
            cutoff = now - timedelta(days=30)

            recent_events = self.orchestrator.get_recent_audit_events(limit=200)
            last_seen_by_agent: dict[str, str] = {}
            activity_list: list[dict[str, Any]] = []

            for ev in recent_events:
                ag_id, _ = self.map_agent_identity(str(ev.get("agent_client") or ""))
                ts_str = str(ev.get("timestamp") or "")
                if ag_id not in last_seen_by_agent and ts_str:
                    last_seen_by_agent[ag_id] = ts_str
                try:
                    ev_dt = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
                    if ev_dt.tzinfo is None:
                        ev_dt = ev_dt.replace(tzinfo=timezone.utc)
                    if ev_dt < cutoff:
                        continue
                except ValueError:
                    pass
                activity_list.append(self._build_activity_entry(ev, include_details=False))

            agents_out = []
            for ag in state["agents"]:
                item = {
                    "id": ag["id"],
                    "name": ag["name"],
                    "color": ag["color"],
                    "enabled": bool(ag["enabled"]),
                    "version": ag["version"],
                    "endpoint": mcp_url,
                }
                if ag["id"] in last_seen_by_agent:
                    item["lastSeenAt"] = last_seen_by_agent[ag["id"]]
                agents_out.append(item)

            suggestions_out = [
                {
                    "id": s["id"],
                    "docId": s["docId"],
                    "title": s["title"],
                    "instruction": s["instruction"],
                    "version": s["version"],
                }
                for s in state["suggestions"]
            ]

            return {
                "account": {
                    "id": "vaultgraph-local",
                    "name": state.get("account_name", "VaultGraph Local"),
                    "person": {"id": "owner", "name": "Vault Owner", "role": "Workspace admin"},
                    "mcpEndpoint": mcp_url,
                    "permissions": {
                        "writeDocuments": True,
                        "exportContext": True,
                        "viewActivity": True,
                        "managePolicy": True,
                        "reviewRequests": True,
                        "manageConnections": True,
                    },
                },
                "policy": dict(state["policy"]),
                "checkedAt": state.get("checkedAt") or _utc_now_iso(),
                "documents": [self._public_doc(d, include_content=False) for d in state["documents"]],
                "agents": agents_out,
                "suggestions": suggestions_out,
                "activity": activity_list,
            }

    def get_status(self) -> dict[str, Any]:
        probe = self.app.state.guardian.probe_server(timeout=0.35)
        gemini_client = getattr(self.app.state, "gemini_client", None)
        gemini_configured = (
            bool(gemini_client.is_configured) if gemini_client is not None else bool(resolve_gemini_api_key())
        )
        tavily_client = getattr(self.app.state, "tavily_client", None)
        tavily_configured = (
            bool(tavily_client.is_configured) if tavily_client is not None else bool(resolve_tavily_api_key())
        )
        offline_mode = os.getenv("VAULTGRAPH_OFFLINE_MODE", "").strip().lower() in {"1", "true", "yes", "on"}
        return {
            "guardianReachable": bool(probe["online"]),
            "guardianModel": probe["loaded_model"],
            "guardianFallbackMode": self.app.state.guardian.fallback_mode,
            "embedderBackend": self.kg.embedder.backend_name,
            "storageBackend": self.kg.storage_backend_name,
            "encryptedAtRest": self.kg.is_encrypted_at_rest,
            "cloudStorageEnabled": _is_cloud_uploads_enabled(),
            "cloudStorageBucket": (os.getenv("VAULTGRAPH_GCS_BUCKET") or "").strip(),
            "geminiConfigured": gemini_configured,
            "geminiDefaultModel": resolve_gemini_model(),
            "geminiModels": list(GEMINI_MODELS.values()),
            "tavilyConfigured": tavily_configured,
            "offlineMode": offline_mode,
            "workspaces": [ws.workspace_id for ws in self.kg.workspaces.values() if ws.mcp_enabled],
            "counts": {
                "workspaces": len(self.kg.workspaces),
                "files": len(self.kg.files),
                "nodes": len(self.kg.nodes),
                "edges": len(self.kg.edges),
                "chunks": len(self.kg.chunks),
                "pendingApprovals": len(self.orchestrator.list_pending_approvals()),
            },
        }

    def get_document(self, doc_id: str) -> dict[str, Any]:
        with self._lock:
            state = self.ensure_initialized()
            for doc in state["documents"]:
                if doc["id"] == doc_id:
                    return self._public_doc(doc, include_content=True)
            raise HTTPException(status_code=404, detail=f"Document not found: {doc_id}")

    def create_document(self, req: DocumentWriteRequest) -> dict[str, Any]:
        title = (req.title or "").strip()
        if not title:
            raise HTTPException(status_code=400, detail="Document title is required.")
        content = req.content.replace("\r\n", "\n").replace("\r", "\n")
        if not content.strip():
            content = f"# {title}\n"
        level: ContextLevel = req.level or "medium"
        desc = (req.description or "").strip()

        with self._lock:
            state = self.ensure_initialized()
            slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "context"
            existing_ids = {"master", *(d["id"] for d in state["documents"])}
            doc_id = slug
            suffix = 2
            while doc_id in existing_ids:
                doc_id = f"{slug}-{suffix}"
                suffix += 1

            base_name = re.sub(r"[^A-Z0-9]+", "-", title.upper()).strip("-") or "CONTEXT-FILE"
            existing_names = {"CONTEXT.md", *(d["name"].upper() for d in state["documents"])}
            filename = f"{base_name}.md"
            name_idx = 2
            while filename.upper() in existing_names:
                filename = f"{base_name}-{name_idx}.md"
                name_idx += 1

            now_iso = _utc_now_iso()
            rev = self._next_rev("v")
            new_doc = {
                "id": doc_id,
                "title": title,
                "name": filename,
                "icon": "file",
                "color": "purple",
                "level": level,
                "version": rev,
                "updated": now_iso,
                "reviewedAt": now_iso,
                "freshness": "current",
                "description": desc,
                "content": content,
            }
            state["documents"].insert(0, new_doc)
            self._ingest_context_doc_unlocked(new_doc)
            self._persist_unlocked()
            return self._public_doc(new_doc, include_content=True)

    def update_document(self, doc_id: str, expected_version: str, req: DocumentWriteRequest) -> dict[str, Any]:
        content = req.content.replace("\r\n", "\n").replace("\r", "\n")
        if not content.strip():
            raise HTTPException(status_code=400, detail="Document content cannot be empty.")
        with self._lock:
            state = self.ensure_initialized()
            doc = next((d for d in state["documents"] if d["id"] == doc_id), None)
            if doc is None:
                raise HTTPException(status_code=404, detail=f"Document not found: {doc_id}")
            if doc["version"] != expected_version:
                raise HTTPException(status_code=412, detail="Document version conflict.")

            if req.title is not None and req.title.strip():
                doc["title"] = req.title.strip()
            if req.description is not None:
                doc["description"] = req.description.strip()
            if req.level is not None:
                doc["level"] = req.level
            doc["content"] = content
            now_iso = _utc_now_iso()
            doc["updated"] = now_iso
            doc["reviewedAt"] = now_iso
            if not any(s["docId"] == doc_id for s in state["suggestions"]):
                doc["freshness"] = "current"
            doc["version"] = self._next_rev("v")
            self._ingest_context_doc_unlocked(doc)
            self._persist_unlocked()
            return self._public_doc(doc, include_content=True)

    def get_collection(self) -> list[dict[str, Any]]:
        with self._lock:
            state = self.ensure_initialized()
            return [self._public_doc(d, include_content=True) for d in state["documents"]]

    def save_collection(self, req: CollectionWriteRequest) -> None:
        with self._lock:
            state = self.ensure_initialized()
            docs_by_id = {d["id"]: d for d in state["documents"]}
            seen_ids: set[str] = set()
            for ch in req.changes:
                if ch.id in seen_ids or not ch.content.strip():
                    raise HTTPException(status_code=400, detail=f"Invalid batch change for {ch.id}.")
                seen_ids.add(ch.id)
                target = docs_by_id.get(ch.id)
                if target is None:
                    raise HTTPException(status_code=404, detail=f"Document not found: {ch.id}")
                if target["version"] != ch.version:
                    raise HTTPException(status_code=412, detail=f"Version conflict on {target['name']}.")

            now_iso = _utc_now_iso()
            for ch in req.changes:
                target = docs_by_id[ch.id]
                target["content"] = ch.content.replace("\r\n", "\n").replace("\r", "\n")
                target["updated"] = now_iso
                target["reviewedAt"] = now_iso
                target["version"] = self._next_rev("v")
                self._ingest_context_doc_unlocked(target)
            self._persist_unlocked()

    def export_markdown(self) -> str:
        with self._lock:
            state = self.ensure_initialized()
            name = state.get("account_name", "VaultGraph Local")
            parts = [f"# Full context · {name}"]
            for doc in state["documents"]:
                parts.append(f"<!-- {doc['name']} -->\n{str(doc['content']).strip()}")
            return "\n\n---\n\n".join(parts) + "\n"

    def search_documents(self, query: str) -> list[dict[str, Any]]:
        q = query.strip()
        with self._lock:
            state = self.ensure_initialized()
            docs = state["documents"]
            if not q:
                return [self._public_doc(d, include_content=False) for d in docs]

            tokens = [t for t in re.split(r"\s+", q.lower()) if t]
            q_vec = self.kg.embedder.encode_one(q)
            scored: list[tuple[float, int, dict[str, Any]]] = []

            for idx, doc in enumerate(docs):
                haystack = f"{doc['title']} {doc['name']} {doc['description']} {doc['content']}".lower()
                tok_hits = sum(1 for tok in tokens if tok in haystack)
                title_hits = sum(1 for tok in tokens if tok in f"{doc['title']} {doc['name']}".lower())
                d_vec = self.kg.embedder.encode_one(f"{doc['title']} {doc['description']} {doc['content'][:800]}")
                vec_sim = float(max(0.0, np.dot(q_vec, d_vec)))
                if tok_hits == len(tokens) or (len(tokens) > 1 and tok_hits >= len(tokens) - 1 and vec_sim >= 0.25):
                    score = tok_hits * 2.0 + title_hits * 1.5 + vec_sim
                    scored.append((score, idx, doc))

            scored.sort(key=lambda item: (-item[0], item[1]))
            return [self._public_doc(item[2], include_content=False) for item in scored]

    def resolve_context(self, prompt: str, doc_id: str | None) -> list[dict[str, Any]]:
        with self._lock:
            state = self.ensure_initialized()
            if doc_id:
                doc = next((d for d in state["documents"] if d["id"] == doc_id), None)
                if doc is None:
                    raise HTTPException(status_code=404, detail=f"Document not found: {doc_id}")
                candidate_docs = [doc]
            else:
                candidate_docs = list(state["documents"])

            all_sections: list[dict[str, Any]] = []
            for d in candidate_docs:
                all_sections.extend(_split_markdown_sections(d))
            if not all_sections:
                return []

            q_norm = prompt.lower()
            raw_terms = list(dict.fromkeys(re.findall(r"[a-z0-9äöüß]{3,}", q_norm)))
            terms = [w for w in raw_terms if w not in _COMMON_QUERY_WORDS]
            bm25_toks = set(KnowledgeGraphStore._tokenize_for_bm25(prompt))

            named_doc_ids: set[str] = set()
            if not doc_id:
                for d in candidate_docs:
                    stem = re.sub(r"\.md$", "", str(d["name"]), flags=re.I).lower()
                    title_low = str(d["title"]).lower()
                    for cand_name in (stem, title_low):
                        if cand_name and re.search(rf"(^|[^a-z0-9]){re.escape(cand_name)}", q_norm):
                            named_doc_ids.add(str(d["id"]))

            scoped_sections = (
                [s for s in all_sections if s["docId"] in named_doc_ids] if named_doc_ids else all_sections
            )

            q_vec = self.kg.embedder.encode_one(prompt)
            sec_texts = [f"{s['name']} {s['heading']}\n{s['text']}" for s in scoped_sections]
            sec_vecs = self.kg.embedder.encode(sec_texts)
            vec_scores = np.maximum(0.0, sec_vecs @ q_vec)

            ranked: list[tuple[float, float, int, dict[str, Any]]] = []
            for idx, sec in enumerate(scoped_sections):
                h_low = sec["heading"].lower()
                b_low = sec["text"].lower()
                s_toks = set(KnowledgeGraphStore._tokenize_for_bm25(f"{sec['heading']} {sec['text']}"))
                lex_score = sum((6.0 if t in h_low else 0.0) + (1.5 if t in b_low else 0.0) for t in terms)
                lex_score += len(bm25_toks & s_toks) * 2.0
                v_score = float(vec_scores[idx])
                combined = lex_score + (v_score * 3.0 if (lex_score > 0 or v_score >= 0.28) else 0.0)
                ranked.append((combined, lex_score, idx, sec))

            ranked.sort(key=lambda item: (-item[0], item[2]))
            if ranked and ranked[0][0] > 0.0:
                cutoff = max(0.8, ranked[0][0] * 0.45)
                chosen = [item[3] for item in ranked if item[0] >= cutoff][:4]
                return chosen

            if doc_id or named_doc_ids:
                return scoped_sections[:3]
            return []

    def get_activity_detail(self, activity_id: str) -> dict[str, Any]:
        with self._lock:
            self.ensure_initialized()
            for ev in self.orchestrator.get_recent_audit_events(limit=250):
                if ev.get("request_id") == activity_id:
                    return self._build_activity_entry(ev, include_details=True)
            raise HTTPException(status_code=404, detail=f"Activity not found: {activity_id}")

    def decide_activity(self, activity_id: str, expected_version: str, decision: Literal["approved", "rejected"]) -> None:
        with self._lock:
            detail = self.get_activity_detail(activity_id)
            if detail["version"] != expected_version:
                raise HTTPException(status_code=412, detail="Activity record has changed.")
            if detail["status"] != "pending":
                raise HTTPException(status_code=409, detail="Activity request is no longer pending.")

            approve = decision == "approved"
            pending_ids = [
                aid
                for aid, apr in self.orchestrator.pending_approvals.items()
                if apr.request_id == activity_id and apr.status == "PENDING"
            ]
            if not pending_ids:
                raise HTTPException(status_code=409, detail="Pending approval has expired.")

            hints_map: dict[str, list[dict[str, str]]] = getattr(self.app.state, "recent_approved_hints", {})
            for aid in pending_ids:
                try:
                    resolved = self.orchestrator.resolve_approval(aid, approve=approve)
                    if approve and str(resolved.get("agent_client", "")).startswith("gemini-ua:"):
                        hint_entry: dict[str, str] = {
                            "query": str(resolved["query"]),
                            "stated_reason": str(resolved["stated_reason"]),
                        }
                        if resolved.get("workspace_id"):
                            hint_entry["workspace_id"] = str(resolved["workspace_id"])
                        hints_map.setdefault(str(resolved["agent_client"]), []).append(hint_entry)
                except ValueError as exc:
                    raise HTTPException(status_code=409, detail=str(exc)) from exc

    def set_policy(self, expected_version: str, threshold: ContextLevel) -> None:
        with self._lock:
            state = self.ensure_initialized()
            if state["policy"]["version"] != expected_version:
                raise HTTPException(status_code=412, detail="Policy version conflict.")
            state["policy"]["threshold"] = threshold
            state["policy"]["version"] = self._next_rev("p")
            self._apply_runtime_hooks_unlocked()
            self._persist_unlocked()

    def set_agent(self, agent_id: str, expected_version: str, enabled: bool) -> None:
        with self._lock:
            state = self.ensure_initialized()
            target = next((ag for ag in state["agents"] if ag["id"] == agent_id), None)
            if target is None:
                raise HTTPException(status_code=404, detail=f"Agent not found: {agent_id}")
            if target["version"] != expected_version:
                raise HTTPException(status_code=412, detail="Agent version conflict.")
            target["enabled"] = bool(enabled)
            target["version"] = self._next_rev("a")
            self._persist_unlocked()

    def get_suggestion(self, suggestion_id: str) -> dict[str, Any]:
        with self._lock:
            state = self.ensure_initialized()
            sug = next((s for s in state["suggestions"] if s["id"] == suggestion_id), None)
            if sug is None:
                raise HTTPException(status_code=404, detail=f"Suggestion not found: {suggestion_id}")
            return copy.deepcopy(sug)

    def decide_suggestion(
        self,
        suggestion_id: str,
        expected_version: str,
        action: Literal["apply", "dismiss"],
        document_version: str,
    ) -> None:
        with self._lock:
            state = self.ensure_initialized()
            sug = next((s for s in state["suggestions"] if s["id"] == suggestion_id), None)
            if sug is None:
                raise HTTPException(status_code=404, detail=f"Suggestion not found: {suggestion_id}")
            if sug["version"] != expected_version:
                raise HTTPException(status_code=412, detail="Suggestion version conflict.")
            doc = next((d for d in state["documents"] if d["id"] == sug["docId"]), None)
            if doc is None:
                raise HTTPException(status_code=404, detail="Target document not found.")
            if action == "apply":
                if doc["version"] != document_version or doc["version"] != sug["documentVersion"]:
                    raise HTTPException(status_code=412, detail="Underlying document changed since this suggestion.")
                now_iso = _utc_now_iso()
                doc["content"] = str(sug["proposed"]).replace("\r\n", "\n")
                doc["updated"] = now_iso
                doc["reviewedAt"] = now_iso
                doc["version"] = self._next_rev("v")
            state["suggestions"] = [s for s in state["suggestions"] if s["id"] != suggestion_id]
            if not any(s["docId"] == doc["id"] for s in state["suggestions"]):
                doc["freshness"] = "current"
            if action == "apply":
                self._ingest_context_doc_unlocked(doc)
            self._persist_unlocked()

    def sync_sources(self) -> None:
        with self._lock:
            state = self.ensure_initialized()
            now_iso = _utc_now_iso()
            state["checkedAt"] = now_iso
            for doc in state["documents"]:
                self._ingest_context_doc_unlocked(doc)
                if not any(s["docId"] == doc["id"] for s in state["suggestions"]):
                    doc["freshness"] = "current"
                    doc["reviewedAt"] = now_iso
            self._persist_unlocked()

    def _library_blob_root(self) -> Path:
        base = self.kg.allowed_vault_root or Path(os.getenv("VAULTGRAPH_VAULT_ROOT", "./data/vault")).resolve()
        lib_dir = (base / "library").resolve()
        lib_dir.mkdir(parents=True, exist_ok=True)
        return lib_dir

    def _write_blob_meta(self, lib_dir: Path, clean_id: str, meta: dict[str, Any]) -> None:
        meta_path = (lib_dir / f"{clean_id}.meta.json").resolve()
        if not meta_path.is_relative_to(lib_dir):
            return
        meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")

    def _hydrate_cloud_library_files_unlocked(self, state: dict[str, Any]) -> None:
        if not _is_cloud_uploads_enabled():
            return
        lib_dir = self._library_blob_root()
        for meta_file in sorted(lib_dir.glob("*.meta.json")):
            try:
                parsed = json.loads(meta_file.read_text(encoding="utf-8"))
                if not isinstance(parsed, dict):
                    continue
                cid = str(parsed.get("id") or "").strip()
                blob_name = str(parsed.get("blobFilename") or "").strip()
                if not cid or not blob_name:
                    continue
                blob_path = (lib_dir / blob_name).resolve()
                if not blob_path.is_relative_to(lib_dir) or not blob_path.is_file():
                    continue
                if cid not in state["library_files"]:
                    state["library_files"][cid] = {
                        "id": cid,
                        "name": str(parsed.get("name") or blob_name),
                        "folder": str(parsed.get("folder") or ""),
                        "folderName": str(parsed.get("folderName") or "Inbox"),
                        "sensitivity": str(parsed.get("sensitivity") or "internal"),
                        "access": str(parsed.get("access") or "mcp"),
                        "trashed": bool(parsed.get("trashed", False)),
                        "size": int(parsed.get("size") or blob_path.stat().st_size),
                        "type": str(parsed.get("type") or mimetypes.guess_type(str(parsed.get("name") or ""))[0] or "application/octet-stream"),
                        "added": int(parsed.get("added") or int(blob_path.stat().st_mtime * 1000)),
                        "blobFilename": blob_name,
                        "storedInCloud": True,
                    }
            except Exception:
                continue

    def list_library_files(self) -> list[dict[str, Any]]:
        with self._lock:
            state = self.ensure_initialized()
            self._hydrate_cloud_library_files_unlocked(state)
            items: list[dict[str, Any]] = []
            for entry in state["library_files"].values():
                if not entry.get("storedInCloud"):
                    continue
                cid = str(entry["id"])
                kg_fid = self._lib_kg_file_id(cid)
                has_context = kg_fid in self.kg.files
                items.append(
                    {
                        "id": cid,
                        "name": str(entry.get("name") or cid),
                        "folder": str(entry.get("folder") or ""),
                        "folderName": str(entry.get("folderName") or "Inbox"),
                        "sensitivity": str(entry.get("sensitivity") or "internal"),
                        "access": str(entry.get("access") or "mcp"),
                        "trashed": bool(entry.get("trashed", False)),
                        "size": int(entry.get("size") or 0),
                        "type": str(entry.get("type") or "application/octet-stream"),
                        "added": int(entry.get("added") or 0),
                        "status": "indexed" if has_context else "stored",
                        "hasContext": has_context,
                        "storedInCloud": True,
                    }
                )
            items.sort(key=lambda x: (-x["added"], x["name"].lower()))
            return items

    def save_library_blob(
        self,
        file_id: str,
        *,
        filename: str,
        raw_bytes: bytes,
        mime_type: str,
        folder: str,
        folder_name: str,
        sensitivity: LibrarySensitivity,
        access: LibraryAccess,
    ) -> dict[str, Any]:
        if not _is_cloud_uploads_enabled():
            raise HTTPException(status_code=403, detail="Cloud file uploads are disabled in local mode.")
        clean_id = re.sub(r"[^A-Za-z0-9._:-]", "-", file_id.strip())[:100]
        if not clean_id:
            raise HTTPException(status_code=400, detail="Invalid library file ID.")
        try:
            safe_name = sanitize_filename(filename)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if len(raw_bytes) > EXTRACTION_FILE_LIMIT:
            raise HTTPException(status_code=413, detail="The original exceeds the 25 MB file limit.")

        lib_dir = self._library_blob_root()
        blob_name = f"{clean_id}_{safe_name}"
        dest_path = (lib_dir / blob_name).resolve()
        if not dest_path.is_relative_to(lib_dir):
            raise HTTPException(status_code=403, detail="Invalid destination path.")

        dest_path.write_bytes(raw_bytes)
        now_ms = int(time.time() * 1000)
        resolved_mime = (mime_type or "").split(";")[0].strip() or (
            mimetypes.guess_type(safe_name)[0] or "application/octet-stream"
        )

        with self._lock:
            state = self.ensure_initialized()
            existing = state["library_files"].get(clean_id, {})
            meta = {
                **existing,
                "id": clean_id,
                "name": safe_name,
                "folder": folder.strip(),
                "folderName": folder_name.strip() or existing.get("folderName") or "Inbox",
                "sensitivity": sensitivity,
                "access": access,
                "trashed": False,
                "size": len(raw_bytes),
                "type": resolved_mime,
                "added": int(existing.get("added") or now_ms),
                "blobFilename": blob_name,
                "storedInCloud": True,
            }
            state["library_files"][clean_id] = meta
            self._write_blob_meta(lib_dir, clean_id, meta)
            self._persist_unlocked()
            return {
                "id": clean_id,
                "name": safe_name,
                "size": len(raw_bytes),
                "type": resolved_mime,
                "storedInCloud": True,
            }

    def get_library_blob(self, file_id: str) -> tuple[Path, str, str]:
        if not _is_cloud_uploads_enabled():
            raise HTTPException(status_code=404, detail="Cloud file storage is not enabled.")
        clean_id = re.sub(r"[^A-Za-z0-9._:-]", "-", file_id.strip())[:100]
        if not clean_id:
            raise HTTPException(status_code=400, detail="Invalid library file ID.")
        lib_dir = self._library_blob_root()
        with self._lock:
            state = self.ensure_initialized()
            self._hydrate_cloud_library_files_unlocked(state)
            meta = state["library_files"].get(clean_id)
            if not meta or not meta.get("blobFilename"):
                raise HTTPException(status_code=404, detail=f"Cloud file not found: {clean_id}")
            blob_path = (lib_dir / str(meta["blobFilename"])).resolve()
            if not blob_path.is_relative_to(lib_dir) or not blob_path.is_file():
                raise HTTPException(status_code=404, detail=f"Cloud file blob missing: {clean_id}")
            return blob_path, str(meta.get("name") or blob_path.name), str(meta.get("type") or "application/octet-stream")

    def sync_library_file(self, file_id: str, req: LibraryFileSyncRequest) -> dict[str, Any]:
        clean_id = re.sub(r"[^A-Za-z0-9._:-]", "-", file_id.strip())[:100]
        if not clean_id:
            raise HTTPException(status_code=400, detail="Invalid library file ID.")
        try:
            safe_name = sanitize_filename(req.name)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        kg_fid = self._lib_kg_file_id(clean_id)
        ws_id = req.folder.strip() or "inbox"
        ws_desc = (req.folderName.strip() or (f"Context Library ({ws_id})" if ws_id != "inbox" else "Context Control Inbox"))

        with self._lock:
            state = self.ensure_initialized()
            existing = state["library_files"].get(clean_id, {})
            cloud_fields = (
                {
                    "size": existing.get("size", 0),
                    "type": existing.get("type", "application/octet-stream"),
                    "added": existing.get("added", int(time.time() * 1000)),
                    "blobFilename": existing.get("blobFilename", ""),
                    "storedInCloud": True,
                }
                if existing.get("storedInCloud")
                else {}
            )

            if req.trashed or req.access == "off":
                self.kg.delete_file(kg_fid)
                if cloud_fields:
                    meta = {
                        **existing,
                        **cloud_fields,
                        "id": clean_id,
                        "name": safe_name,
                        "folder": req.folder.strip(),
                        "folderName": ws_desc,
                        "sensitivity": req.sensitivity,
                        "access": req.access,
                        "trashed": bool(req.trashed),
                    }
                    state["library_files"][clean_id] = meta
                    if _is_cloud_uploads_enabled():
                        self._write_blob_meta(self._library_blob_root(), clean_id, meta)
                else:
                    state["library_files"].pop(clean_id, None)
                self._persist_unlocked()
                return {"status": "removed", "id": clean_id, "kgFileId": kg_fid}

            target_sens: SensitivityType = (
                "VAULT_ONLY" if req.access == "local" else _LIB_SENS_TO_KG[req.sensitivity]
            )
            mcp_enabled = req.access == "mcp"
            meta = {
                **cloud_fields,
                "id": clean_id,
                "name": safe_name,
                "folder": req.folder.strip(),
                "folderName": ws_desc,
                "sensitivity": req.sensitivity,
                "access": req.access,
                "trashed": False,
            }
            state["library_files"][clean_id] = meta
            if cloud_fields and _is_cloud_uploads_enabled():
                self._write_blob_meta(self._library_blob_root(), clean_id, meta)

            if req.content is not None and req.content.strip():
                self.kg.ensure_workspace(
                    workspace_id=ws_id,
                    default_sensitivity="INTERNAL" if target_sens == "VAULT_ONLY" else target_sens,
                    mcp_enabled=True,
                    description=ws_desc,
                )
                summary = self.kg.ingest_text(
                    file_id=kg_fid,
                    workspace_id=ws_id,
                    filename=safe_name,
                    text=req.content,
                    sensitivity=target_sens,
                    mcp_enabled=mcp_enabled,
                )
                self._persist_unlocked()
                return {**summary, "id": clean_id, "kgFileId": kg_fid, "access": req.access}

            if kg_fid in self.kg.files:
                self.kg.ensure_workspace(workspace_id=ws_id, description=ws_desc)
                frec = self.kg.files[kg_fid]
                frec.filename = safe_name
                self.kg.update_file_metadata(
                    file_id=kg_fid,
                    workspace_id=ws_id,
                    sensitivity=target_sens,
                    mcp_enabled=mcp_enabled,
                )
                self._persist_unlocked()
                return {"status": "updated", "id": clean_id, "kgFileId": kg_fid, "access": req.access}

            self._persist_unlocked()
            return {"status": "stored_metadata", "id": clean_id, "kgFileId": kg_fid, "access": req.access}

    def delete_library_file(self, file_id: str) -> dict[str, Any]:
        clean_id = re.sub(r"[^A-Za-z0-9._:-]", "-", file_id.strip())[:100]
        kg_fid = self._lib_kg_file_id(clean_id)
        with self._lock:
            state = self.ensure_initialized()
            existing = state["library_files"].pop(clean_id, None)
            removed = self.kg.delete_file(kg_fid)
            if existing and existing.get("blobFilename") and _is_cloud_uploads_enabled():
                lib_dir = self._library_blob_root()
                blob_path = (lib_dir / str(existing["blobFilename"])).resolve()
                if blob_path.is_relative_to(lib_dir):
                    blob_path.unlink(missing_ok=True)
                meta_path = (lib_dir / f"{clean_id}.meta.json").resolve()
                if meta_path.is_relative_to(lib_dir):
                    meta_path.unlink(missing_ok=True)
            self._persist_unlocked()
            return {"status": "deleted" if (removed or existing) else "absent", "id": clean_id}

    def run_test_request(self, req: TestMCPRequest) -> dict[str, Any]:
        self.ensure_initialized()
        prompt = req.prompt.strip()
        stated_reason = req.statedReason.strip() or "Answering user task via Context Control MCP gateway"
        ws_id = req.workspaceId.strip() if req.workspaceId and req.workspaceId.strip() else None
        actor = (req.actor or "").strip() or "Vault Owner"

        if req.agent.startswith("gemini:"):
            tier = req.agent.split(":", 1)[1].strip() or DEFAULT_GEMINI_MODEL
            try:
                resolved_model = resolve_gemini_model(tier)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

            agent_client_id = f"gemini-ua:{resolved_model}"
            hints_map: dict[str, list[dict[str, str]]] = getattr(self.app.state, "recent_approved_hints", {})
            hints = hints_map.pop(agent_client_id, None)

            before_ids = {ev["request_id"] for ev in self.orchestrator.get_recent_audit_events(limit=30)}
            dispatcher = VaultGraphMCPDispatcher(orchestrator=self.orchestrator, agent_client=agent_client_id)
            mcp_client = InProcessMCPClient(dispatcher, owns_dispatcher=True)
            try:
                with GeminiUntrustedAgent(
                    model=resolved_model,
                    mcp_client=mcp_client,
                    gemini_client=getattr(self.app.state, "gemini_client", None),
                    offline_mode=req.offlineMode,
                    fallback_to_offline=True,
                ) as agent:
                    run_res = agent.run(
                        prompt,
                        workspace_id=ws_id,
                        stated_reason_hint=stated_reason,
                        approved_query_hints=hints,
                    )
            except (GeminiUnavailableError, GeminiAPIError) as exc:
                raise HTTPException(status_code=502, detail=str(exc)) from exc
            finally:
                mcp_client.close()

            after_events = self.orchestrator.get_recent_audit_events(limit=30)
            matched_event = next((ev for ev in after_events if ev["request_id"] not in before_ids), None)
            if matched_event is None and after_events:
                matched_event = after_events[0]
            activity = self._build_activity_entry(matched_event, include_details=True) if matched_event else None
            return {
                "activity": activity,
                "agentRun": {
                    "answer": run_res.answer,
                    "model": run_res.model,
                    "executionMode": run_res.execution_mode,
                    "toolCallsCount": len(run_res.tool_calls),
                },
            }

        client_tag = req.agent.strip().lower()
        agent_client = "unknown" if client_tag == "unknown" else f"cc-test:{client_tag}:{actor}"
        raw = self.orchestrator.query(
            query=prompt,
            stated_reason=stated_reason,
            workspace_id=ws_id,
            agent_client=agent_client,
        )
        detail = self.get_activity_detail(raw["request_id"])
        return {"activity": detail, "agentRun": None}


async def extract_local_document(
    request: Request, response: Response, extension: str = Query(min_length=2, max_length=10)
) -> dict:
    origin = request.headers.get("origin")
    if (
        not is_allowed_request_host(request)
        or (origin and not is_allowed_origin(request, origin))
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


def _extract_mcp_user_token(request: Request, admin_token: str) -> str:
    hdr = request.headers.get("X-VaultGraph-User-Token", "").strip()
    if hdr:
        return hdr
    auth = request.headers.get("Authorization", "").strip()
    if auth.lower().startswith("bearer "):
        cand = auth[7:].strip()
        if cand and cand != admin_token:
            return cand
    return ""


def register_context_control(app: FastAPI) -> None:
    """Register Context Control API, local AI runtime, `/mcp` HTTP transport, and static UI mount."""
    cc_backend = ContextControlBackend(app)
    app.state.context_control = cc_backend

    app.add_api_route("/context-control/api/extract", extract_local_document, methods=["POST"])

    v1 = APIRouter(prefix="/context-control/api/v1", tags=["context-control-workspace"])

    @v1.get("/workspace")
    def get_workspace(request: Request, response: Response) -> dict[str, Any]:
        _verify_local_request(request)
        response.headers["Cache-Control"] = "no-store"
        return cc_backend.get_snapshot(request)

    @v1.get("/status")
    def get_ai_status(request: Request, response: Response) -> dict[str, Any]:
        _verify_local_request(request)
        response.headers["Cache-Control"] = "no-store"
        return cc_backend.get_status()

    @v1.get("/documents/collection")
    def get_documents_collection(request: Request, response: Response) -> list[dict[str, Any]]:
        _verify_local_request(request)
        response.headers["Cache-Control"] = "no-store"
        return cc_backend.get_collection()

    @v1.put("/documents/collection", status_code=204)
    def put_documents_collection(req: CollectionWriteRequest, request: Request) -> Response:
        _verify_local_request(request, write=True)
        cc_backend.save_collection(req)
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    @v1.get("/documents/{doc_id}")
    def get_document(doc_id: str, request: Request, response: Response) -> dict[str, Any]:
        _verify_local_request(request)
        response.headers["Cache-Control"] = "no-store"
        return cc_backend.get_document(doc_id)

    @v1.post("/documents", status_code=201)
    def post_document(req: DocumentWriteRequest, request: Request, response: Response) -> dict[str, Any]:
        _verify_local_request(request, write=True)
        response.headers["Cache-Control"] = "no-store"
        return cc_backend.create_document(req)

    @v1.put("/documents/{doc_id}")
    def put_document(doc_id: str, req: DocumentWriteRequest, request: Request, response: Response) -> dict[str, Any]:
        _verify_local_request(request, write=True)
        expected_version = _parse_if_match(request)
        response.headers["Cache-Control"] = "no-store"
        return cc_backend.update_document(doc_id, expected_version, req)

    @v1.get("/export")
    def export_context(request: Request) -> PlainTextResponse:
        _verify_local_request(request)
        md = cc_backend.export_markdown()
        return PlainTextResponse(
            content=md,
            media_type="text/markdown; charset=utf-8",
            headers={"Cache-Control": "no-store"},
        )

    @v1.post("/search")
    def search_workspace(req: SearchRequest, request: Request, response: Response) -> list[dict[str, Any]]:
        _verify_local_request(request, write=True)
        response.headers["Cache-Control"] = "no-store"
        return cc_backend.search_documents(req.query)

    @v1.post("/context/resolve")
    def resolve_chat_context(req: ContextResolveRequest, request: Request, response: Response) -> list[dict[str, Any]]:
        _verify_local_request(request, write=True)
        response.headers["Cache-Control"] = "no-store"
        return cc_backend.resolve_context(req.prompt, req.docId)

    @v1.get("/activity/{activity_id}")
    def get_activity(activity_id: str, request: Request, response: Response) -> dict[str, Any]:
        _verify_local_request(request)
        response.headers["Cache-Control"] = "no-store"
        return cc_backend.get_activity_detail(activity_id)

    @v1.post("/activity/{activity_id}/decision", status_code=204)
    def post_activity_decision(activity_id: str, req: ActivityDecisionRequest, request: Request) -> Response:
        _verify_local_request(request, write=True)
        expected_version = _parse_if_match(request)
        cc_backend.decide_activity(activity_id, expected_version, req.decision)
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    @v1.put("/policy", status_code=204)
    def put_policy(req: PolicyUpdateRequest, request: Request) -> Response:
        _verify_local_request(request, write=True)
        expected_version = _parse_if_match(request)
        cc_backend.set_policy(expected_version, req.threshold)
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    @v1.patch("/agents/{agent_id}", status_code=204)
    def patch_agent(agent_id: str, req: AgentPatchRequest, request: Request) -> Response:
        _verify_local_request(request, write=True)
        expected_version = _parse_if_match(request)
        cc_backend.set_agent(agent_id, expected_version, req.enabled)
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    @v1.get("/suggestions/{suggestion_id}")
    def get_suggestion(suggestion_id: str, request: Request, response: Response) -> dict[str, Any]:
        _verify_local_request(request)
        response.headers["Cache-Control"] = "no-store"
        return cc_backend.get_suggestion(suggestion_id)

    @v1.post("/suggestions/{suggestion_id}/decision", status_code=204)
    def post_suggestion_decision(suggestion_id: str, req: SuggestionDecisionRequest, request: Request) -> Response:
        _verify_local_request(request, write=True)
        expected_version = _parse_if_match(request)
        cc_backend.decide_suggestion(suggestion_id, expected_version, req.action, req.documentVersion)
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    @v1.post("/sync", status_code=204)
    def post_sync(request: Request) -> Response:
        _verify_local_request(request, write=True)
        cc_backend.sync_sources()
        return Response(status_code=204, headers={"Cache-Control": "no-store"})

    @v1.get("/library-files")
    def get_library_files(request: Request, response: Response) -> list[dict[str, Any]]:
        _verify_local_request(request)
        response.headers["Cache-Control"] = "no-store"
        return cc_backend.list_library_files()

    @v1.post("/library-files/{file_id}/blob")
    async def upload_library_blob(
        file_id: str,
        request: Request,
        response: Response,
        name: str = Query(..., min_length=1, max_length=255),
        folder: str = Query(default="", max_length=128),
        folderName: str = Query(default="", max_length=200),
        sensitivity: LibrarySensitivity = Query(default="internal"),
        access: LibraryAccess = Query(default="mcp"),
    ) -> dict[str, Any]:
        _verify_local_request(request, write=True)
        chunks: list[bytes] = []
        total = 0
        async for chunk in request.stream():
            total += len(chunk)
            if total > EXTRACTION_FILE_LIMIT:
                raise HTTPException(status_code=413, detail="The original exceeds the 25 MB file limit.")
            chunks.append(chunk)
        raw_bytes = b"".join(chunks)
        mime_type = request.headers.get("content-type") or "application/octet-stream"
        response.headers["Cache-Control"] = "no-store"
        return await run_in_threadpool(
            cc_backend.save_library_blob,
            file_id,
            filename=name,
            raw_bytes=raw_bytes,
            mime_type=mime_type,
            folder=folder,
            folder_name=folderName,
            sensitivity=sensitivity,
            access=access,
        )

    @v1.get("/library-files/{file_id}/blob")
    def download_library_blob(file_id: str, request: Request) -> FileResponse:
        _verify_local_request(request)
        blob_path, safe_name, mime_type = cc_backend.get_library_blob(file_id)
        return FileResponse(
            path=blob_path,
            media_type=mime_type,
            filename=safe_name,
            headers={"Cache-Control": "no-store"},
        )

    @v1.put("/library-files/{file_id}")
    def put_library_file(
        file_id: str,
        req: LibraryFileSyncRequest,
        request: Request,
        response: Response,
    ) -> dict[str, Any]:
        _verify_local_request(request, write=True)
        response.headers["Cache-Control"] = "no-store"
        return cc_backend.sync_library_file(file_id, req)

    @v1.delete("/library-files/{file_id}")
    def delete_library_file(file_id: str, request: Request, response: Response) -> dict[str, Any]:
        _verify_local_request(request, write=True)
        response.headers["Cache-Control"] = "no-store"
        return cc_backend.delete_library_file(file_id)

    @v1.post("/test-request")
    def post_test_request(req: TestMCPRequest, request: Request, response: Response) -> dict[str, Any]:
        _verify_local_request(request, write=True)
        response.headers["Cache-Control"] = "no-store"
        return cc_backend.run_test_request(req)

    app.include_router(v1)
    app.include_router(
        build_runtime_router(
            lambda: app.state.kg.embedder,
            lambda: getattr(app.state, "gemini_client", None),
            lambda: getattr(app.state, "tavily_client", None),
        )
    )

    def _mcp_cors_headers() -> dict[str, str]:
        if not is_public_mode():
            return {"Access-Control-Expose-Headers": "Mcp-Session-Id"}
        return {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Methods": "GET, POST, DELETE, OPTIONS",
            "Access-Control-Allow-Headers": (
                "Content-Type, Accept, Authorization, Mcp-Session-Id, "
                "Mcp-Protocol-Version, X-MCP-Client-Name, X-VaultGraph-User-Token"
            ),
            "Access-Control-Expose-Headers": "Mcp-Session-Id",
        }

    @app.options("/mcp", tags=["mcp"])
    def mcp_http_options(request: Request) -> Response:
        if not is_allowed_request_host(request):
            raise HTTPException(status_code=403, detail="Local MCP access is required.")
        return Response(status_code=204, headers=_mcp_cors_headers())

    @app.get("/mcp", tags=["mcp"])
    def mcp_http_info(request: Request) -> Any:
        if not is_allowed_request_host(request):
            raise HTTPException(status_code=403, detail="Local MCP access is required.")
        accept = (request.headers.get("accept") or "").lower()
        # Per MCP Streamable HTTP spec, return 405 if client requests unsolicited SSE stream
        # on a stateless server so Claude/ChatGPT don't block waiting for server-push events.
        if "text/event-stream" in accept and "application/json" not in accept and "text/html" not in accept:
            return Response(
                status_code=405,
                headers={"Allow": "POST, DELETE, OPTIONS", **_mcp_cors_headers()},
            )
        import json

        body = {
            "name": "vaultgraph-mcp",
            "protocolVersion": MCP_PROTOCOL_VERSION,
            "transport": "streamable-http",
            "stdioCommand": "python3 -m ai.mcp_server.server",
        }
        return Response(
            content=json.dumps(body, ensure_ascii=False),
            media_type="application/json",
            headers=_mcp_cors_headers(),
        )

    @app.delete("/mcp", tags=["mcp"])
    def mcp_http_delete(request: Request) -> Response:
        if not is_allowed_request_host(request):
            raise HTTPException(status_code=403, detail="Local MCP access is required.")
        return Response(status_code=204, headers=_mcp_cors_headers())

    @app.post("/mcp", tags=["mcp"])
    async def mcp_http_jsonrpc(request: Request) -> Response:
        if not is_allowed_request_host(request):
            raise HTTPException(status_code=403, detail="Local MCP access is required.")
        try:
            payload = await request.json()
        except Exception as exc:
            raise HTTPException(status_code=400, detail="Invalid JSON-RPC payload.") from exc

        import json
        import uuid

        client_hdr = (request.headers.get("X-MCP-Client-Name") or request.headers.get("User-Agent") or "mcp-http-client").strip()
        user_tok = _extract_mcp_user_token(request, app.state.admin_token)
        session_id = (request.headers.get("Mcp-Session-Id") or "").strip() or f"mcp_{uuid.uuid4().hex[:12]}"
        resp_headers = {"Mcp-Session-Id": session_id, **_mcp_cors_headers()}

        dispatcher = VaultGraphMCPDispatcher(
            orchestrator=app.state.orchestrator,
            agent_client=client_hdr[:128],
            user_token=user_tok,
            session_id=session_id,
        )
        try:
            if isinstance(payload, list):
                replies = [r for item in payload if isinstance(item, dict) and (r := dispatcher.handle_jsonrpc(item)) is not None]
                if not replies:
                    return Response(status_code=202, headers=resp_headers)
                return Response(
                    content=json.dumps(replies, ensure_ascii=False),
                    media_type="application/json",
                    headers=resp_headers,
                )
            if not isinstance(payload, dict):
                raise HTTPException(status_code=400, detail="JSON-RPC request must be an object or array.")
            reply = dispatcher.handle_jsonrpc(payload)
            if reply is None:
                return Response(status_code=202, headers=resp_headers)
            return Response(
                content=json.dumps(reply, ensure_ascii=False),
                media_type="application/json",
                headers=resp_headers,
            )
        finally:
            dispatcher.close()

    if CONTEXT_CONTROL_PATH.is_dir():
        app.mount("/context-control", StaticFiles(directory=CONTEXT_CONTROL_PATH, html=True), name="context-control")
