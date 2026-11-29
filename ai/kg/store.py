"""Anti-bleed local Knowledge Graph store, hybrid (BM25 + subgraph + vector) retriever,
and SQLite / AES-256-GCM encrypted-at-rest persistence.

Key security invariants:
1. Sensitivity (`PUBLIC`, `INTERNAL`, `CONFIDENTIAL`, `SECRET`, `VAULT_ONLY`), `mcp_enabled`,
   per-sandbox privacy policies (`standard`, `anonymize`, `never_reveal`, `allow`), and
   `customer_id` / `case_id` scoping live dynamically on `FileRecord` / `WorkspaceRecord`.
2. `VAULT_ONLY` files and `never_reveal` workspaces are excluded *before* retrieval scoring so
   they never reach the Guardian SLM or trigger `ASK_USER`.
3. `customer_id` and `case_id` act as hard pre-retrieval filters (and `require_customer_scope`
   blocks unscoped queries from touching client-tagged files), eliminating cross-client bleed.
4. Per-user sandbox and customer ACLs (`UserRecord`) are enforced before retrieval.
5. Precomputed token lists, an inverted posting index, and contiguous `float32` embedding matrices
   replace per-request full-corpus re-tokenization and Python dot-product loops.
"""
from __future__ import annotations

import hmac
import json
import math
import os
import re
import secrets
import tempfile
import threading
import uuid
from collections import Counter
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

import numpy as np

from ai.guardian.anonymizer import normalize_redact_categories
from ai.guardian.client import PrivacyModeType, SensitivityType, scrub_sensitive_spans
from ai.kg.embedder import EMBED_DIM, LocalEmbedder
from ai.kg.extractor import chunk_text, extract_nodes_and_triples, read_document_text, sanitize_filename
from ai.storage.crypto import VaultCipher, VaultDecryptionError, hash_api_token, resolve_or_create_cipher
from ai.storage.sqlite_store import SQLiteVaultBackend

_QUERY_STOPWORDS = frozenset(
    {
        "what", "when", "where", "which", "who", "whom", "whose", "why", "how",
        "the", "for", "and", "are", "was", "were", "with", "from", "into", "onto",
        "that", "this", "these", "those", "does", "did", "can", "will", "would",
        "about", "many", "much", "there", "their", "have", "has", "had", "is", "in",
        "on", "at", "to", "of", "by", "an", "as", "or", "be", "it",
    }
)

UserRoleType = Literal["admin", "member", "viewer"]


def _clean_optional_scope(val: str | None) -> str | None:
    if val is None:
        return None
    stripped = val.strip()
    return stripped if stripped else None


def _norm_scope_id(val: str | None) -> str | None:
    cleaned = _clean_optional_scope(val)
    return cleaned.lower() if cleaned is not None else None


def _canonical_workspace_id(val: str) -> str:
    """Canonical form used for every stored and compared workspace ID."""
    ws_id = (val or "").strip()
    if not ws_id:
        raise ValueError("workspace_id must not be empty.")
    return ws_id


def _is_sqlite_path(path: Path | None) -> bool:
    return path is not None and path.suffix.lower() in {".db", ".sqlite", ".sqlite3"}


def default_storage_path() -> Path:
    """Resolve storage path from `VAULTGRAPH_DB_PATH` or `VAULTGRAPH_KG_PATH`, defaulting to SQLite."""
    db_env = os.getenv("VAULTGRAPH_DB_PATH", "").strip()
    if db_env:
        return Path(db_env)
    kg_env = os.getenv("VAULTGRAPH_KG_PATH", "").strip()
    if kg_env:
        return Path(kg_env)
    return Path("./data/vaultgraph.db")


@dataclass(slots=True)
class WorkspaceRecord:
    workspace_id: str
    description: str = ""
    default_sensitivity: SensitivityType = "INTERNAL"
    mcp_enabled: bool = True
    privacy_mode: PrivacyModeType = "standard"
    redact_categories: list[str] = field(default_factory=list)
    use_pseudonyms: bool = False
    require_customer_scope: bool = False


@dataclass(slots=True)
class FileRecord:
    file_id: str
    filename: str
    workspace_id: str
    sensitivity: SensitivityType
    mcp_enabled: bool = True
    customer_id: str | None = None
    case_id: str | None = None
    # True when `sensitivity` follows the workspace default rather than an explicit per-file override
    sensitivity_inherited: bool = False


@dataclass(slots=True)
class NodeRecord:
    id: str
    label: str
    type: str


@dataclass(slots=True)
class EdgeRecord:
    id: str
    source: str
    target: str
    relation: str
    fact_text: str
    file_id: str
    last_decision: str | None = None
    vector: list[float] = field(default_factory=list)


@dataclass(slots=True)
class ChunkRecord:
    id: str
    text: str
    file_id: str
    vector: list[float] = field(default_factory=list)


@dataclass(slots=True)
class UserRecord:
    user_id: str
    display_name: str = ""
    role: UserRoleType = "member"
    api_key_hash: str = ""
    allowed_workspaces: list[str] = field(default_factory=lambda: ["*"])
    allowed_customers: list[str] = field(default_factory=lambda: ["*"])
    active: bool = True

    def can_access_workspace(self, workspace_id: str) -> bool:
        if not self.active:
            return False
        if "*" in self.allowed_workspaces:
            return True
        return workspace_id in self.allowed_workspaces

    def can_access_customer(self, customer_id: str | None) -> bool:
        if not self.active:
            return False
        if "*" in self.allowed_customers:
            return True
        norm_c = _norm_scope_id(customer_id)
        if norm_c is None:
            return False
        allowed_norm = {_norm_scope_id(x) for x in self.allowed_customers if _norm_scope_id(x)}
        return norm_c in allowed_norm

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "user_id": self.user_id,
            "display_name": self.display_name,
            "role": self.role,
            "allowed_workspaces": list(self.allowed_workspaces),
            "allowed_customers": list(self.allowed_customers),
            "active": self.active,
        }


@dataclass(slots=True)
class CandidateFact:
    fact_id: str
    fact_text: str
    file_id: str
    workspace_id: str
    sensitivity: SensitivityType
    edge_id: str | None
    node_ids: list[str]
    score: float
    customer_id: str | None = None
    case_id: str | None = None


class KnowledgeGraphStore:
    def __init__(
        self,
        storage_path: Path | None = None,
        embedder: LocalEmbedder | None = None,
        allowed_vault_root: Path | None = None,
        *,
        encryption_key: str | bytes | None = None,
        encrypt_at_rest: bool | None = None,
    ) -> None:
        self.storage_path = storage_path
        self.embedder = embedder or LocalEmbedder()
        self.allowed_vault_root = allowed_vault_root
        self._encryption_key = encryption_key
        self._encrypt_at_rest = encrypt_at_rest
        self._lock = threading.RLock()

        self.sqlite_backend: SQLiteVaultBackend | None = None
        self._json_cipher: VaultCipher | None = None
        self._json_salt_b64: str | None = None

        self.workspaces: dict[str, WorkspaceRecord] = {}
        self.files: dict[str, FileRecord] = {}
        self.nodes: dict[str, NodeRecord] = {}
        self._label_to_node_id: dict[str, str] = {}
        self.edges: dict[str, EdgeRecord] = {}
        self.chunks: dict[str, ChunkRecord] = {}
        self.users: dict[str, UserRecord] = {}

        # Precomputed hybrid search index (eliminates O(N) re-tokenization and Python vector loops)
        self._edge_tokens: dict[str, list[str]] = {}
        self._chunk_tokens: dict[str, list[str]] = {}
        self._inverted_edges: dict[str, set[str]] = {}
        self._inverted_chunks: dict[str, set[str]] = {}
        self._edge_id_to_row: dict[str, int] = {}
        self._edge_matrix: np.ndarray = np.zeros((0, EMBED_DIM), dtype=np.float32)
        self._chunk_id_to_row: dict[str, int] = {}
        self._chunk_matrix: np.ndarray = np.zeros((0, EMBED_DIM), dtype=np.float32)

        if self.storage_path is not None and _is_sqlite_path(self.storage_path):
            self.sqlite_backend = SQLiteVaultBackend(
                self.storage_path,
                encryption_key=encryption_key,
                encrypt_at_rest=encrypt_at_rest,
            )
            self.load()
        else:
            if self.storage_path and self.storage_path.exists():
                self.load()
            else:
                self._json_cipher, self._json_salt_b64 = resolve_or_create_cipher(
                    self.storage_path,
                    encryption_key=encryption_key,
                    encrypt_at_rest=encrypt_at_rest,
                )

    @property
    def storage_backend_name(self) -> str:
        if self.sqlite_backend is not None:
            return "sqlite-encrypted" if self.sqlite_backend.is_encrypted else "sqlite"
        if self.storage_path is not None:
            return "json-encrypted" if self._json_cipher is not None else "json"
        return "memory"

    @property
    def is_encrypted_at_rest(self) -> bool:
        if self.sqlite_backend is not None:
            return self.sqlite_backend.is_encrypted
        return self._json_cipher is not None

    @property
    def active_cipher(self) -> VaultCipher | None:
        if self.sqlite_backend is not None:
            return self.sqlite_backend.cipher
        return self._json_cipher

    def close(self) -> None:
        if self.sqlite_backend is not None:
            self.sqlite_backend.close()

    # ------------------------------------------------------------------
    # Workspace & Policy Management
    # ------------------------------------------------------------------
    def ensure_workspace(
        self,
        workspace_id: str,
        default_sensitivity: SensitivityType = "INTERNAL",
        mcp_enabled: bool = True,
        description: str = "",
        *,
        privacy_mode: PrivacyModeType | None = None,
        redact_categories: list[str] | None = None,
        use_pseudonyms: bool | None = None,
        require_customer_scope: bool | None = None,
    ) -> WorkspaceRecord:
        with self._lock:
            ws_id = _canonical_workspace_id(workspace_id)
            norm_cats = normalize_redact_categories(redact_categories) if redact_categories is not None else None
            if ws_id not in self.workspaces:
                eff_mode: PrivacyModeType = privacy_mode or (
                    "never_reveal" if default_sensitivity == "VAULT_ONLY" else "standard"
                )
                self.workspaces[ws_id] = WorkspaceRecord(
                    workspace_id=ws_id,
                    description=description or f"Workspace '{ws_id}'",
                    default_sensitivity=default_sensitivity,
                    mcp_enabled=mcp_enabled,
                    privacy_mode=eff_mode,
                    redact_categories=norm_cats or [],
                    use_pseudonyms=bool(use_pseudonyms) if use_pseudonyms is not None else (eff_mode == "anonymize"),
                    require_customer_scope=bool(require_customer_scope),
                )
            else:
                ws = self.workspaces[ws_id]
                if description:
                    ws.description = description
                if privacy_mode is not None:
                    ws.privacy_mode = privacy_mode
                if norm_cats is not None:
                    ws.redact_categories = norm_cats
                if use_pseudonyms is not None:
                    ws.use_pseudonyms = use_pseudonyms
                if require_customer_scope is not None:
                    ws.require_customer_scope = require_customer_scope
            return self.workspaces[ws_id]

    def set_workspace_policy(
        self,
        workspace_id: str,
        default_sensitivity: SensitivityType | None = None,
        mcp_enabled: bool | None = None,
        description: str | None = None,
        *,
        privacy_mode: PrivacyModeType | None = None,
        redact_categories: list[str] | None = None,
        use_pseudonyms: bool | None = None,
        require_customer_scope: bool | None = None,
    ) -> WorkspaceRecord:
        with self._lock:
            ws = self.ensure_workspace(workspace_id)
            if default_sensitivity is not None:
                ws.default_sensitivity = default_sensitivity
                # Files without an explicit override follow the new workspace default
                for frec in self.files.values():
                    if frec.workspace_id == ws.workspace_id and frec.sensitivity_inherited:
                        frec.sensitivity = default_sensitivity
            if mcp_enabled is not None:
                ws.mcp_enabled = mcp_enabled
            if description is not None:
                ws.description = description
            if privacy_mode is not None:
                ws.privacy_mode = privacy_mode
                if privacy_mode == "anonymize" and use_pseudonyms is None:
                    ws.use_pseudonyms = True
            if redact_categories is not None:
                ws.redact_categories = normalize_redact_categories(redact_categories)
            if use_pseudonyms is not None:
                ws.use_pseudonyms = use_pseudonyms
            if require_customer_scope is not None:
                ws.require_customer_scope = require_customer_scope
            self.save()
            return ws

    # ------------------------------------------------------------------
    # User Identity & Per-Sandbox / Per-Customer ACL Management
    # ------------------------------------------------------------------
    def create_or_update_user(
        self,
        user_id: str,
        *,
        display_name: str | None = None,
        role: UserRoleType | None = None,
        allowed_workspaces: list[str] | None = None,
        allowed_customers: list[str] | None = None,
        active: bool | None = None,
        raw_api_key: str | None = None,
        rotate_api_key: bool = False,
    ) -> tuple[UserRecord, str | None]:
        clean_uid = user_id.strip()
        if not clean_uid:
            raise ValueError("user_id cannot be empty.")

        with self._lock:
            existing = self.users.get(clean_uid)
            issued_token: str | None = None
            if raw_api_key is not None and raw_api_key.strip():
                issued_token = raw_api_key.strip()
                key_hash = hash_api_token(issued_token)
            elif existing is None or rotate_api_key:
                issued_token = f"vg_usr_{secrets.token_urlsafe(24)}"
                key_hash = hash_api_token(issued_token)
            else:
                key_hash = existing.api_key_hash

            if existing is None:
                rec = UserRecord(
                    user_id=clean_uid,
                    display_name=(display_name or clean_uid).strip(),
                    role=role or "member",
                    api_key_hash=key_hash,
                    allowed_workspaces=[w.strip() for w in (allowed_workspaces or ["*"]) if w.strip()] or ["*"],
                    allowed_customers=[c.strip() for c in (allowed_customers or ["*"]) if c.strip()] or ["*"],
                    active=True if active is None else active,
                )
            else:
                rec = existing
                rec.api_key_hash = key_hash
                if display_name is not None:
                    rec.display_name = display_name.strip()
                if role is not None:
                    rec.role = role
                if allowed_workspaces is not None:
                    rec.allowed_workspaces = [w.strip() for w in allowed_workspaces if w.strip()]
                if allowed_customers is not None:
                    rec.allowed_customers = [c.strip() for c in allowed_customers if c.strip()]
                if active is not None:
                    rec.active = active

            self.users[clean_uid] = rec
            if self.sqlite_backend is not None:
                self.sqlite_backend.upsert_user(asdict(rec))
            else:
                self.save()
            return rec, issued_token

    def authenticate_user_token(self, raw_token: str) -> UserRecord | None:
        tok = raw_token.strip()
        if not tok:
            return None
        cand_hash = hash_api_token(tok)
        with self._lock:
            for user in self.users.values():
                if user.active and user.api_key_hash and hmac.compare_digest(cand_hash, user.api_key_hash):
                    return user
        return None

    def get_user(self, user_id: str) -> UserRecord | None:
        with self._lock:
            return self.users.get(user_id.strip())

    def list_users(self) -> list[dict[str, Any]]:
        with self._lock:
            return [u.to_public_dict() for u in self.users.values()]

    def delete_user(self, user_id: str) -> bool:
        clean_uid = user_id.strip()
        with self._lock:
            if clean_uid not in self.users:
                return False
            del self.users[clean_uid]
            if self.sqlite_backend is not None:
                self.sqlite_backend.delete_user(clean_uid)
            else:
                self.save()
            return True

    # ------------------------------------------------------------------
    # Document Ingestion & File Metadata
    # ------------------------------------------------------------------
    def ingest_text(
        self,
        file_id: str,
        workspace_id: str,
        filename: str,
        text: str,
        sensitivity: SensitivityType | None = None,
        mcp_enabled: bool = True,
        *,
        customer_id: str | None = None,
        case_id: str | None = None,
    ) -> dict[str, Any]:
        """Index `text`. Omitting `sensitivity` inherits the destination workspace's `default_sensitivity`."""
        safe_name = sanitize_filename(filename)
        clean_customer = _clean_optional_scope(customer_id)
        clean_case = _clean_optional_scope(case_id)
        ws_id = _canonical_workspace_id(workspace_id)
        with self._lock:
            # Re-indexing same file_id replaces its prior edges/chunks cleanly
            self._remove_file_artifacts_unlocked(file_id)
            if sensitivity is None:
                ws = self.ensure_workspace(ws_id)
                eff_sensitivity: SensitivityType = ws.default_sensitivity
                inherited = True
            else:
                self.ensure_workspace(ws_id, default_sensitivity=sensitivity)
                eff_sensitivity = sensitivity
                inherited = False
            self.files[file_id] = FileRecord(
                file_id=file_id,
                filename=safe_name,
                workspace_id=ws_id,
                sensitivity=eff_sensitivity,
                mcp_enabled=mcp_enabled,
                customer_id=clean_customer,
                case_id=clean_case,
                sensitivity_inherited=inherited,
            )

            raw_chunks = chunk_text(text)
            chunk_vecs = (
                self.embedder.encode(raw_chunks) if raw_chunks else np.zeros((0, EMBED_DIM), dtype=np.float32)
            )
            for idx, ch_text in enumerate(raw_chunks):
                ch_id = f"ch_{uuid.uuid4().hex[:10]}"
                self.chunks[ch_id] = ChunkRecord(
                    id=ch_id,
                    text=ch_text,
                    file_id=file_id,
                    vector=chunk_vecs[idx].tolist(),
                )

            extracted_nodes, extracted_triples = extract_nodes_and_triples(text, safe_name)
            added_entities = 0
            for en in extracted_nodes:
                _, created = self._get_or_create_node_unlocked(en.label, en.entity_type)
                if created:
                    added_entities += 1

            triple_texts = [
                f"[Triple] {t.source} -> {t.relation} -> {t.target}. {t.fact_text}" for t in extracted_triples
            ]
            triple_vecs = (
                self.embedder.encode(triple_texts) if triple_texts else np.zeros((0, EMBED_DIM), dtype=np.float32)
            )
            for idx, tr in enumerate(extracted_triples):
                src_id, _ = self._get_or_create_node_unlocked(tr.source, tr.source_type)
                dst_id, _ = self._get_or_create_node_unlocked(tr.target, tr.target_type)
                edge_id = f"e_{uuid.uuid4().hex[:10]}"
                self.edges[edge_id] = EdgeRecord(
                    id=edge_id,
                    source=src_id,
                    target=dst_id,
                    relation=tr.relation,
                    fact_text=tr.fact_text,
                    file_id=file_id,
                    vector=triple_vecs[idx].tolist(),
                )

            self._rebuild_search_index_unlocked()
            self.save()
            return {
                "status": "indexed",
                "file_id": file_id,
                "customer_id": clean_customer,
                "case_id": clean_case,
                "chunks_count": len(raw_chunks),
                "entities_count": len(extracted_nodes),
                "new_entities_count": added_entities,
                "edges_count": len(extracted_triples),
            }

    def ingest_file(
        self,
        file_id: str,
        workspace_id: str,
        filename: str,
        file_path: Path,
        sensitivity: SensitivityType | None = None,
        mcp_enabled: bool = True,
        *,
        customer_id: str | None = None,
        case_id: str | None = None,
    ) -> dict[str, Any]:
        text = read_document_text(file_path, allowed_root=self.allowed_vault_root)
        return self.ingest_text(
            file_id=file_id,
            workspace_id=workspace_id,
            filename=filename,
            text=text,
            sensitivity=sensitivity,
            mcp_enabled=mcp_enabled,
            customer_id=customer_id,
            case_id=case_id,
        )

    def update_file_metadata(
        self,
        file_id: str,
        workspace_id: str | None = None,
        sensitivity: SensitivityType | None = None,
        mcp_enabled: bool | None = None,
        *,
        customer_id: str | None = None,
        clear_customer_id: bool = False,
        case_id: str | None = None,
        clear_case_id: bool = False,
    ) -> FileRecord:
        with self._lock:
            if file_id not in self.files:
                raise KeyError(f"Unknown file_id: {file_id}")
            rec = self.files[file_id]
            if workspace_id is not None:
                dest = self.ensure_workspace(workspace_id)
                rec.workspace_id = dest.workspace_id
                if rec.sensitivity_inherited:
                    rec.sensitivity = dest.default_sensitivity
            if sensitivity is not None:
                rec.sensitivity = sensitivity
                rec.sensitivity_inherited = False
            if mcp_enabled is not None:
                rec.mcp_enabled = mcp_enabled
            if clear_customer_id:
                rec.customer_id = None
            elif customer_id is not None:
                rec.customer_id = _clean_optional_scope(customer_id)
            if clear_case_id:
                rec.case_id = None
            elif case_id is not None:
                rec.case_id = _clean_optional_scope(case_id)
            self.save()
            return rec

    def delete_file(self, file_id: str) -> bool:
        with self._lock:
            if file_id not in self.files:
                return False
            self._remove_file_artifacts_unlocked(file_id)
            del self.files[file_id]
            self._prune_orphan_nodes_unlocked()
            self._rebuild_search_index_unlocked()
            self.save()
            return True

    def record_edge_decision(self, edge_id: str | None, decision: str, *, persist: bool = False) -> None:
        if not edge_id:
            return
        with self._lock:
            if edge_id in self.edges:
                self.edges[edge_id].last_decision = decision
                if persist:
                    self.save()

    def get_known_entities_for_file(self, file_id: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """Return `(known_persons, known_companies)` scoped to `file_id` for local anonymization."""
        with self._lock:
            persons: list[str] = []
            companies: list[str] = []
            seen_p: set[str] = set()
            seen_c: set[str] = set()

            frec = self.files.get(file_id)
            if frec and frec.customer_id:
                cust = frec.customer_id.strip()
                if len(cust) >= 3:
                    seen_c.add(cust.lower())
                    companies.append(cust)

            for edge in self.edges.values():
                if edge.file_id != file_id:
                    continue
                for nid in (edge.source, edge.target):
                    node = self.nodes.get(nid)
                    if node is None:
                        continue
                    low = node.label.lower()
                    if node.type == "PERSON" and low not in seen_p:
                        seen_p.add(low)
                        persons.append(node.label)
                    elif node.type == "ORGANIZATION" and low not in seen_c:
                        seen_c.add(low)
                        companies.append(node.label)

            return tuple(persons), tuple(companies)

    def list_mcp_workspaces(self, *, user: UserRecord | None = None) -> list[dict[str, Any]]:
        with self._lock:
            out: list[dict[str, Any]] = []
            for ws in self.workspaces.values():
                if not ws.mcp_enabled or ws.privacy_mode == "never_reveal":
                    continue
                if user is not None and not user.can_access_workspace(ws.workspace_id):
                    continue
                entry: dict[str, Any] = {
                    "workspace_id": ws.workspace_id,
                    "description": ws.description,
                    "default_sensitivity": ws.default_sensitivity,
                    "privacy_mode": ws.privacy_mode,
                    "require_customer_scope": ws.require_customer_scope,
                }
                out.append(entry)
            return out

    def get_graph_view(
        self,
        workspace_id: str | None = None,
        *,
        customer_id: str | None = None,
        case_id: str | None = None,
        include_disabled: bool = False,
        redact_sensitive: bool = False,
    ) -> dict[str, list[dict]]:
        """Export nodes and edges strictly scoped to `workspace_id` / `customer_id` / `case_id`."""
        q_cust = _norm_scope_id(customer_id)
        q_case = _norm_scope_id(case_id)
        with self._lock:
            visible_edges: list[dict] = []
            node_workspaces: dict[str, set[str]] = {}
            non_secret_nodes: set[str] = set()

            for edge in self.edges.values():
                f_rec = self.files.get(edge.file_id)
                if f_rec is None:
                    continue
                ws = self.workspaces.get(f_rec.workspace_id)
                ws_enabled = ws.mcp_enabled if ws is not None else False
                ws_never = ws.privacy_mode == "never_reveal" if ws is not None else False
                is_vault_only = f_rec.sensitivity == "VAULT_ONLY" or ws_never

                if not include_disabled and (not (f_rec.mcp_enabled and ws_enabled) or is_vault_only):
                    continue
                if workspace_id is not None and f_rec.workspace_id != workspace_id:
                    continue
                if q_cust is not None and _norm_scope_id(f_rec.customer_id) != q_cust:
                    continue
                if q_case is not None and _norm_scope_id(f_rec.case_id) != q_case:
                    continue

                if redact_sensitive:
                    if is_vault_only:
                        rendered_fact = "[VAULT_ONLY]"
                    elif f_rec.sensitivity == "SECRET":
                        rendered_fact = "[REDACTED_SECRET]"
                    else:
                        rendered_fact, _ = scrub_sensitive_spans(edge.fact_text)
                else:
                    rendered_fact = edge.fact_text

                if not is_vault_only and f_rec.sensitivity != "SECRET":
                    non_secret_nodes.add(edge.source)
                    non_secret_nodes.add(edge.target)
                elif not is_vault_only:
                    non_secret_nodes.add(edge.source)

                visible_edges.append(
                    {
                        "id": edge.id,
                        "source": edge.source,
                        "target": edge.target,
                        "relation": edge.relation,
                        "fact_text": rendered_fact,
                        "file_id": edge.file_id,
                        "workspace_id": f_rec.workspace_id,
                        "customer_id": f_rec.customer_id,
                        "case_id": f_rec.case_id,
                        "sensitivity": f_rec.sensitivity,
                        "mcp_enabled": bool(f_rec.mcp_enabled and ws_enabled and not is_vault_only),
                        "last_decision": edge.last_decision,
                    }
                )
                node_workspaces.setdefault(edge.source, set()).add(f_rec.workspace_id)
                node_workspaces.setdefault(edge.target, set()).add(f_rec.workspace_id)

            visible_nodes: list[dict] = []
            for nid, ws_set in node_workspaces.items():
                if nid not in self.nodes:
                    continue
                raw_label = self.nodes[nid].label
                if redact_sensitive:
                    if nid not in non_secret_nodes:
                        rendered_label = "[REDACTED_SECRET]"
                    else:
                        rendered_label, _ = scrub_sensitive_spans(raw_label)
                else:
                    rendered_label = raw_label
                visible_nodes.append(
                    {
                        "id": nid,
                        "label": rendered_label,
                        "type": self.nodes[nid].type,
                        "workspaces": sorted(ws_set),
                    }
                )
            return {"nodes": visible_nodes, "edges": visible_edges}

    # ------------------------------------------------------------------
    # Precomputed Inverted Index & Vector Matrix Hybrid Retrieval
    # ------------------------------------------------------------------
    @staticmethod
    def _tokenize_for_bm25(text: str) -> list[str]:
        decomma = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text.lower())
        out: list[str] = []
        for tok in re.findall(r"[a-z0-9äöüß]{2,}", decomma):
            if tok in _QUERY_STOPWORDS:
                continue
            if len(tok) >= 5 and tok.endswith("ies"):
                tok = tok[:-3] + "y"
            elif len(tok) >= 4 and tok.endswith("s") and not tok.endswith(("ss", "us", "is", "as", "os")):
                tok = tok[:-1]
            if tok not in _QUERY_STOPWORDS:
                out.append(tok)
        return out

    def _rebuild_search_index_unlocked(self) -> None:
        """Build pre-tokenized BM25 postings and contiguous float32 vector matrices for fast retrieval."""
        self._edge_tokens.clear()
        self._chunk_tokens.clear()
        self._inverted_edges.clear()
        self._inverted_chunks.clear()
        self._edge_id_to_row.clear()
        self._chunk_id_to_row.clear()

        e_ids = list(self.edges.keys())
        e_mat = np.zeros((len(e_ids), EMBED_DIM), dtype=np.float32)
        for row_idx, eid in enumerate(e_ids):
            e = self.edges[eid]
            self._edge_id_to_row[eid] = row_idx
            if e.vector and len(e.vector) == EMBED_DIM:
                e_mat[row_idx] = np.asarray(e.vector, dtype=np.float32)
            src_lbl = self.nodes[e.source].label if e.source in self.nodes else e.source
            dst_lbl = self.nodes[e.target].label if e.target in self.nodes else e.target
            toks = self._tokenize_for_bm25(f"{src_lbl} {e.relation} {dst_lbl} {e.fact_text}")
            self._edge_tokens[eid] = toks
            for t in set(toks):
                self._inverted_edges.setdefault(t, set()).add(eid)
        self._edge_matrix = e_mat

        c_ids = list(self.chunks.keys())
        c_mat = np.zeros((len(c_ids), EMBED_DIM), dtype=np.float32)
        for row_idx, cid in enumerate(c_ids):
            ch = self.chunks[cid]
            self._chunk_id_to_row[cid] = row_idx
            if ch.vector and len(ch.vector) == EMBED_DIM:
                c_mat[row_idx] = np.asarray(ch.vector, dtype=np.float32)
            toks = self._tokenize_for_bm25(ch.text)
            self._chunk_tokens[cid] = toks
            for t in set(toks):
                self._inverted_chunks.setdefault(t, set()).add(cid)
        self._chunk_matrix = c_mat

    def resolve_allowed_files(
        self,
        workspace_id: str | None = None,
        *,
        customer_id: str | None = None,
        case_id: str | None = None,
        user: UserRecord | None = None,
    ) -> dict[str, FileRecord]:
        """Return files visible after MCP kill-switches, VAULT_ONLY, customer/case scope, and User ACLs."""
        q_ws = workspace_id.strip() if workspace_id is not None else None
        q_cust = _norm_scope_id(customer_id)
        q_case = _norm_scope_id(case_id)
        with self._lock:
            allowed_files: dict[str, FileRecord] = {}
            for fid, frec in self.files.items():
                ws = self.workspaces.get(frec.workspace_id)
                # Fail closed: a file whose workspace is unknown has no policy that could enable it
                if ws is None:
                    continue
                ws_enabled = ws.mcp_enabled
                ws_mode = ws.privacy_mode
                ws_req_cust = ws.require_customer_scope
                if frec.sensitivity_inherited and frec.sensitivity != ws.default_sensitivity:
                    frec = replace(frec, sensitivity=ws.default_sensitivity)

                # 1. MCP kill-switch & VAULT_ONLY / never_reveal hard pre-filter (never reaches Guardian)
                if not (frec.mcp_enabled and ws_enabled):
                    continue
                if frec.sensitivity == "VAULT_ONLY" or ws_mode == "never_reveal":
                    continue

                # 2. Workspace filter & User ACL filter
                if q_ws is not None and frec.workspace_id != q_ws:
                    continue
                if user is not None:
                    if not user.can_access_workspace(frec.workspace_id):
                        continue
                    if not user.can_access_customer(frec.customer_id):
                        continue

                # 3. Hard Customer / Case isolation rules
                f_cust = _norm_scope_id(frec.customer_id)
                f_case = _norm_scope_id(frec.case_id)
                if q_cust is not None and f_cust != q_cust:
                    continue
                if q_case is not None and f_case != q_case:
                    continue
                if ws_req_cust and q_cust is None and q_case is None and (f_cust is not None or f_case is not None):
                    continue

                allowed_files[fid] = frec
            return allowed_files

    def retrieve(
        self,
        query: str,
        workspace_id: str | None = None,
        top_k: int = 5,
        *,
        customer_id: str | None = None,
        case_id: str | None = None,
        user: UserRecord | None = None,
    ) -> list[CandidateFact]:
        """Hybrid BM25/IDF + vectorized cosine + degree-damped subgraph retrieval with hard scope & ACL filters."""
        with self._lock:
            if len(self._edge_id_to_row) != len(self.edges) or len(self._chunk_id_to_row) != len(self.chunks):
                self._rebuild_search_index_unlocked()

            allowed_files = self.resolve_allowed_files(
                workspace_id=workspace_id,
                customer_id=customer_id,
                case_id=case_id,
                user=user,
            )
            if not allowed_files:
                return []

            q_vec = self.embedder.encode_one(query)
            q_tok_list = self._tokenize_for_bm25(query)
            q_tokens = set(q_tok_list)

            allowed_edges = [e for e in self.edges.values() if e.file_id in allowed_files]
            allowed_chunks = [ch for ch in self.chunks.values() if ch.file_id in allowed_files]

            total_docs = len(allowed_edges) + len(allowed_chunks)
            if total_docs == 0:
                return []

            # Vectorized BLAS cosine similarity over all allowed edges & chunks in one C/NumPy call
            if allowed_edges:
                e_rows = [self._edge_id_to_row[e.id] for e in allowed_edges]
                edge_vec_scores = np.maximum(0.0, self._edge_matrix[e_rows] @ q_vec)
            else:
                edge_vec_scores = np.zeros(0, dtype=np.float32)

            if allowed_chunks:
                c_rows = [self._chunk_id_to_row[ch.id] for ch in allowed_chunks]
                chunk_vec_scores = np.maximum(0.0, self._chunk_matrix[c_rows] @ q_vec)
            else:
                chunk_vec_scores = np.zeros(0, dtype=np.float32)

            # Use precomputed token lists for corpus statistics & BM25
            edge_docs: list[tuple[EdgeRecord, str, str, list[str]]] = []
            node_degrees: Counter[str] = Counter()
            df: Counter[str] = Counter()
            total_len = 0

            for e in allowed_edges:
                node_degrees[e.source] += 1
                node_degrees[e.target] += 1
                src_lbl = self.nodes[e.source].label if e.source in self.nodes else e.source
                dst_lbl = self.nodes[e.target].label if e.target in self.nodes else e.target
                toks = self._edge_tokens.get(e.id, [])
                edge_docs.append((e, src_lbl, dst_lbl, toks))
                total_len += len(toks)
                for t in q_tokens:
                    if e.id in self._inverted_edges.get(t, ()):
                        df[t] += 1

            chunk_docs: list[tuple[ChunkRecord, list[str]]] = []
            for ch in allowed_chunks:
                toks = self._chunk_tokens.get(ch.id, [])
                chunk_docs.append((ch, toks))
                total_len += len(toks)
                for t in q_tokens:
                    if ch.id in self._inverted_chunks.get(t, ()):
                        df[t] += 1

            avgdl = max(1.0, total_len / total_docs)
            idf: dict[str, float] = {}
            for tok in q_tokens:
                n_q = df.get(tok, 0)
                idf[tok] = math.log(1.0 + (total_docs - n_q + 0.5) / (n_q + 0.5)) + 0.25
            total_q_idf = sum(idf.values()) or 1.0

            # Inverted-index candidate gating: only compute BM25 on items matching at least one query token!
            matching_edge_ids: set[str] = set()
            matching_chunk_ids: set[str] = set()
            for tok in q_tokens:
                matching_edge_ids.update(self._inverted_edges.get(tok, ()))
                matching_chunk_ids.update(self._inverted_chunks.get(tok, ()))

            def _bm25(doc_toks: list[str]) -> float:
                if not doc_toks or not q_tokens:
                    return 0.0
                tf = Counter(doc_toks)
                dl = len(doc_toks)
                k1 = 1.5
                b = 0.75
                score = 0.0
                for tok in q_tokens:
                    freq = tf.get(tok, 0)
                    if freq > 0:
                        denom = freq + k1 * (1.0 - b + b * (dl / avgdl))
                        score += idf[tok] * ((freq * (k1 + 1.0)) / denom)
                return score

            # 1. Seed entity nodes (restricted strictly to nodes appearing in allowed_edges)
            node_match_strength: dict[str, float] = {}
            if q_tokens:
                for nid in node_degrees:
                    node = self.nodes.get(nid)
                    if node is None:
                        continue
                    n_toks = set(self._tokenize_for_bm25(node.label))
                    shared = q_tokens & n_toks
                    if not shared:
                        continue
                    idf_cov = sum(idf[t] for t in shared) / total_q_idf
                    deg = max(1, node_degrees.get(nid, 1))
                    damping = 1.0 / math.sqrt(deg)
                    node_match_strength[nid] = idf_cov * damping

            hop1_strength: dict[str, float] = {}
            for e in allowed_edges:
                s_str = node_match_strength.get(e.source, 0.0)
                t_str = node_match_strength.get(e.target, 0.0)
                best = max(s_str, t_str)
                if best > 0.0:
                    hop1_strength[e.source] = max(hop1_strength.get(e.source, 0.0), best * 0.4)
                    hop1_strength[e.target] = max(hop1_strength.get(e.target, 0.0), best * 0.4)

            edge_bm25 = [
                _bm25(toks) if e.id in matching_edge_ids else 0.0 for e, _, _, toks in edge_docs
            ]
            chunk_bm25 = [
                _bm25(toks) if ch.id in matching_chunk_ids else 0.0 for ch, toks in chunk_docs
            ]
            max_bm25 = max(edge_bm25 + chunk_bm25, default=0.0)

            def _norm_bm25(raw_b: float) -> float:
                if raw_b <= 0.0 or max_bm25 <= 0.0:
                    return 0.0
                return 0.55 * (raw_b / max_bm25) + min(0.25, raw_b * 0.04)

            first_sec_by_file: dict[str, str] = {}
            for ch in allowed_chunks:
                if ch.file_id not in first_sec_by_file and ch.text.startswith("["):
                    end_br = ch.text.find("]")
                    if 1 < end_br <= 120:
                        first_sec_by_file[ch.file_id] = ch.text[1:end_br]

            file_ctx_info: dict[str, tuple[float, set[str]]] = {}
            for fid, frec in allowed_files.items():
                stem_words = Path(frec.filename).stem.replace("_", " ").replace("-", " ")
                ws_words = frec.workspace_id.replace("_", " ").replace("-", " ")
                cust_words = (frec.customer_id or "").replace("_", " ").replace("-", " ")
                case_words = (frec.case_id or "").replace("_", " ").replace("-", " ")
                top_sec = first_sec_by_file.get(fid, "")
                ctx_toks = set(self._tokenize_for_bm25(f"{stem_words} {ws_words} {cust_words} {case_words} {top_sec}"))
                doc_shared = q_tokens & ctx_toks
                f_bonus = 0.30 * (sum(idf[t] for t in doc_shared) / total_q_idf) if q_tokens else 0.0
                spec_q = q_tokens - ctx_toks
                file_ctx_info[fid] = (f_bonus, spec_q)

            def _ctx_boost(fid: str, doc_tok_set: set[str], raw_b: float, vec_s: float) -> float:
                if raw_b <= 0.0 and vec_s <= 0.15:
                    return 0.0
                f_bonus, spec_q = file_ctx_info[fid]
                spec_share = (sum(idf[t] for t in (spec_q & doc_tok_set)) / total_q_idf) if q_tokens else 0.0
                return f_bonus + 0.32 * spec_share

            # 2. Score allowed edges
            candidates: list[CandidateFact] = []
            covered_texts: set[str] = set()

            for idx, (e, src_lbl, dst_lbl, toks) in enumerate(edge_docs):
                frec = allowed_files[e.file_id]
                vec_score = float(edge_vec_scores[idx])
                lex_score = _norm_bm25(edge_bm25[idx])

                direct_node = max(node_match_strength.get(e.source, 0.0), node_match_strength.get(e.target, 0.0))
                hop_node = max(hop1_strength.get(e.source, 0.0), hop1_strength.get(e.target, 0.0))
                graph_boost = min(0.22, max(direct_node, hop_node) * 0.28)
                ctx_boost = _ctx_boost(e.file_id, set(toks), edge_bm25[idx], vec_score)

                total_score = vec_score * 0.35 + lex_score + graph_boost + ctx_boost
                if total_score <= 0.05:
                    continue

                formatted = f"[Triple] {src_lbl} -> {e.relation} -> {dst_lbl}. {e.fact_text}"
                norm_key = re.sub(r"\s+", " ", e.fact_text.strip().lower())
                covered_texts.add(norm_key)
                candidates.append(
                    CandidateFact(
                        fact_id=e.id,
                        fact_text=formatted,
                        file_id=e.file_id,
                        workspace_id=frec.workspace_id,
                        sensitivity=frec.sensitivity,
                        edge_id=e.id,
                        node_ids=[e.source, e.target],
                        score=round(total_score, 4),
                        customer_id=frec.customer_id,
                        case_id=frec.case_id,
                    )
                )

            # 3. Score allowed chunks on the same BM25 + vector scale
            ordered_covered = sorted(covered_texts, key=len, reverse=True)
            for idx, (ch, toks) in enumerate(chunk_docs):
                vec_score = float(chunk_vec_scores[idx])
                raw_c_bm25 = chunk_bm25[idx]
                if raw_c_bm25 <= 0.0 and vec_score * 0.35 <= 0.05:
                    continue
                if self._is_chunk_wholly_covered(ch.text, ordered_covered):
                    continue

                frec = allowed_files[ch.file_id]
                lex_score = _norm_bm25(raw_c_bm25)
                ctx_boost = _ctx_boost(ch.file_id, set(toks), raw_c_bm25, vec_score)
                total_score = vec_score * 0.35 + lex_score + ctx_boost
                if total_score <= 0.05:
                    continue

                candidates.append(
                    CandidateFact(
                        fact_id=ch.id,
                        fact_text=ch.text,
                        file_id=ch.file_id,
                        workspace_id=frec.workspace_id,
                        sensitivity=frec.sensitivity,
                        edge_id=None,
                        node_ids=[],
                        score=round(total_score, 4),
                        customer_id=frec.customer_id,
                        case_id=frec.case_id,
                    )
                )

            candidates.sort(key=lambda c: c.score, reverse=True)

            # 4. Deduplicate near-identical evidence texts and coalesce same-file subsets
            deduped: list[CandidateFact] = []
            seen_evidence: list[str] = []
            for cand in candidates:
                raw_ev = (
                    self.edges[cand.edge_id].fact_text
                    if (cand.edge_id and cand.edge_id in self.edges)
                    else cand.fact_text
                )
                ev_body = re.sub(r"^\[[^\]]{1,120}\]\s*", "", raw_ev.strip().lower())
                ev_body = re.sub(r"\s+", " ", ev_body).strip()
                if any(ev_body == prev or (len(ev_body) >= 18 and ev_body in prev) for prev in seen_evidence):
                    continue
                kept_pairs = [
                    (prev_c, prev_ev)
                    for prev_c, prev_ev in zip(deduped, seen_evidence)
                    if not (prev_c.file_id == cand.file_id and len(prev_ev) >= 15 and prev_ev in ev_body)
                ]
                if len(kept_pairs) != len(deduped):
                    deduped = [p[0] for p in kept_pairs]
                    seen_evidence = [p[1] for p in kept_pairs]
                seen_evidence.append(ev_body)
                deduped.append(cand)
                if len(deduped) >= top_k:
                    break

            return deduped

    @staticmethod
    def _is_chunk_wholly_covered(ch_text: str, ordered_covered: list[str]) -> bool:
        """Skip a chunk only if a single extracted edge already captures its full body text."""
        non_heading_lines = [
            ln.strip() for ln in ch_text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")
        ]
        body = re.sub(r"\s+", " ", " ".join(non_heading_lines)).strip().lower()
        body_no_sec = re.sub(r"^\[[^\]]{1,120}\]\s*", "", body).strip()
        if not body_no_sec:
            return True
        return any(body in cov or body_no_sec in cov for cov in ordered_covered)

    # ------------------------------------------------------------------
    # Persistence (SQLite Encrypted-at-Rest or JSON / Encrypted JSON)
    # ------------------------------------------------------------------
    def save(self) -> None:
        if not self.storage_path:
            return
        with self._lock:
            if self.sqlite_backend is not None:
                self.sqlite_backend.save_kg_snapshot(
                    workspaces={k: asdict(v) for k, v in self.workspaces.items()},
                    files={k: asdict(v) for k, v in self.files.items()},
                    nodes={k: asdict(v) for k, v in self.nodes.items()},
                    edges={k: asdict(v) for k, v in self.edges.items()},
                    chunks={k: asdict(v) for k, v in self.chunks.items()},
                )
                return

            self.storage_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "workspaces": {k: asdict(v) for k, v in self.workspaces.items()},
                "files": {k: asdict(v) for k, v in self.files.items()},
                "nodes": {k: asdict(v) for k, v in self.nodes.items()},
                "edges": {k: asdict(v) for k, v in self.edges.items()},
                "chunks": {k: asdict(v) for k, v in self.chunks.items()},
                "users": {k: asdict(v) for k, v in self.users.items()},
            }
            serialized = json.dumps(payload, ensure_ascii=False)
            if self._json_cipher is not None:
                envelope = {
                    "encrypted": True,
                    "version": 1,
                    "kdf_salt": self._json_salt_b64,
                    "ciphertext": self._json_cipher.encrypt_str(serialized),
                }
                file_text = json.dumps(envelope, ensure_ascii=False)
            else:
                file_text = serialized

            # Unpredictable, exclusively-created temp file in the same directory, then atomic rename
            fd, tmp_name = tempfile.mkstemp(
                dir=self.storage_path.parent, prefix=f".{self.storage_path.name}.", suffix=".tmp"
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(file_text)
                os.replace(tmp_name, self.storage_path)
            except BaseException:
                Path(tmp_name).unlink(missing_ok=True)
                raise

    def load(self) -> None:
        if not self.storage_path:
            return
        with self._lock:
            if self.sqlite_backend is not None:
                data = self.sqlite_backend.load_kg_snapshot()
                users_raw = self.sqlite_backend.load_users()
            else:
                if not self.storage_path.exists():
                    return
                raw_outer = json.loads(self.storage_path.read_text(encoding="utf-8"))
                if isinstance(raw_outer, dict) and raw_outer.get("encrypted") is True:
                    salt_b64 = raw_outer.get("kdf_salt")
                    cipher, _ = resolve_or_create_cipher(
                        self.storage_path,
                        encryption_key=self._encryption_key,
                        encrypt_at_rest=True,
                        persisted_salt_b64=salt_b64,
                    )
                    if cipher is None:
                        raise VaultDecryptionError("Encrypted JSON KG requires an encryption key.")
                    self._json_cipher = cipher
                    self._json_salt_b64 = salt_b64
                    decrypted = cipher.decrypt_str(str(raw_outer["ciphertext"]))
                    data = json.loads(decrypted)
                else:
                    self._json_cipher, self._json_salt_b64 = resolve_or_create_cipher(
                        self.storage_path,
                        encryption_key=self._encryption_key,
                        encrypt_at_rest=self._encrypt_at_rest,
                    )
                    if self._encrypt_at_rest is True and self._json_cipher is not None:
                        # Allow loading plaintext once when migrating to encrypted mode
                        data = raw_outer
                    else:
                        data = raw_outer
                users_raw = data.get("users", {})

            self.workspaces = {
                str(v["workspace_id"]).strip(): WorkspaceRecord(
                    workspace_id=str(v["workspace_id"]).strip(),
                    description=v.get("description", ""),
                    default_sensitivity=v.get("default_sensitivity", "INTERNAL"),
                    mcp_enabled=bool(v.get("mcp_enabled", True)),
                    privacy_mode=v.get("privacy_mode", "standard"),
                    redact_categories=list(v.get("redact_categories", [])),
                    use_pseudonyms=bool(v.get("use_pseudonyms", False)),
                    require_customer_scope=bool(v.get("require_customer_scope", False)),
                )
                for v in data.get("workspaces", {}).values()
                if str(v.get("workspace_id", "")).strip()
            }
            self.files = {
                k: FileRecord(
                    file_id=v["file_id"],
                    filename=v["filename"],
                    # Repair legacy noncanonical associations (e.g. " secret-ws") on load
                    workspace_id=str(v["workspace_id"]).strip(),
                    sensitivity=v["sensitivity"],
                    mcp_enabled=bool(v.get("mcp_enabled", True)),
                    customer_id=v.get("customer_id"),
                    case_id=v.get("case_id"),
                    sensitivity_inherited=bool(v.get("sensitivity_inherited", False)),
                )
                for k, v in data.get("files", {}).items()
            }
            self.nodes = {k: NodeRecord(**v) for k, v in data.get("nodes", {}).items()}
            self._label_to_node_id = {n.label.lower(): n.id for n in self.nodes.values()}
            self.edges = {k: EdgeRecord(**v) for k, v in data.get("edges", {}).items()}
            self.chunks = {k: ChunkRecord(**v) for k, v in data.get("chunks", {}).items()}
            self.users = {
                k: UserRecord(
                    user_id=v["user_id"],
                    display_name=v.get("display_name", ""),
                    role=v.get("role", "member"),
                    api_key_hash=v.get("api_key_hash", ""),
                    allowed_workspaces=list(v.get("allowed_workspaces", ["*"])),
                    allowed_customers=list(v.get("allowed_customers", ["*"])),
                    active=bool(v.get("active", True)),
                )
                for k, v in users_raw.items()
            }
            self._rebuild_search_index_unlocked()

    def _get_or_create_node_unlocked(self, label: str, entity_type: str) -> tuple[str, bool]:
        key = label.strip().lower()
        if key in self._label_to_node_id:
            return self._label_to_node_id[key], False
        node_id = f"n_{uuid.uuid4().hex[:8]}"
        self.nodes[node_id] = NodeRecord(id=node_id, label=label.strip(), type=entity_type)
        self._label_to_node_id[key] = node_id
        return node_id, True

    def _remove_file_artifacts_unlocked(self, file_id: str) -> None:
        edge_ids = [eid for eid, e in self.edges.items() if e.file_id == file_id]
        for eid in edge_ids:
            del self.edges[eid]
        chunk_ids = [cid for cid, c in self.chunks.items() if c.file_id == file_id]
        for cid in chunk_ids:
            del self.chunks[cid]

    def _prune_orphan_nodes_unlocked(self) -> None:
        referenced: set[str] = set()
        for e in self.edges.values():
            referenced.add(e.source)
            referenced.add(e.target)
        orphan_ids = [nid for nid in self.nodes if nid not in referenced]
        for nid in orphan_ids:
            lbl_key = self.nodes[nid].label.lower()
            self._label_to_node_id.pop(lbl_key, None)
            del self.nodes[nid]
