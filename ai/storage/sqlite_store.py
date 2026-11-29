"""SQLite storage backend for VaultGraph Knowledge Graph, Audit Trail, Approvals, Pseudonyms, and Users.

Uses `database/schema.sql` with WAL concurrency, foreign-key cascades, binary `float32` vector blobs,
and transparent AES-256-GCM field-level encryption at rest (`VaultCipher`).
"""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

from ai.storage.crypto import VaultCipher, VaultDecryptionError, resolve_or_create_cipher

SCHEMA_PATH = Path(__file__).resolve().parents[2] / "database" / "schema.sql"
_KEY_VERIFIER_PLAINTEXT = "vaultgraph-encryption-verifier-v1"


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class SQLiteVaultBackend:
    """Thread-safe SQLite store backing both KnowledgeGraphStore and OrchestratorPipeline."""

    def __init__(
        self,
        db_path: Path,
        *,
        encryption_key: str | bytes | None = None,
        encrypt_at_rest: bool | None = None,
    ) -> None:
        self.db_path = db_path.resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA foreign_keys = ON;")
            self._conn.execute("PRAGMA journal_mode = WAL;")
            self._conn.execute("PRAGMA synchronous = NORMAL;")
            self._init_schema_unlocked()
            persisted_salt = self._get_meta_unlocked("kdf_salt")
            self.cipher, new_salt = resolve_or_create_cipher(
                self.db_path,
                encryption_key=encryption_key,
                encrypt_at_rest=encrypt_at_rest,
                persisted_salt_b64=persisted_salt,
            )
            if new_salt and not persisted_salt:
                self._set_meta_unlocked("kdf_salt", new_salt)
            self._verify_or_init_cipher_unlocked()
            self._conn.commit()

    @property
    def is_encrypted(self) -> bool:
        return self.cipher is not None

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _init_schema_unlocked(self) -> None:
        schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
        self._conn.executescript(schema_sql)
        # Lightweight forward-migration for pre-existing SQLite DBs created with an older schema
        self._ensure_column_unlocked("workspaces", "privacy_mode", "TEXT NOT NULL DEFAULT 'standard'")
        self._ensure_column_unlocked("workspaces", "redact_categories_json", "TEXT NOT NULL DEFAULT '[]'")
        self._ensure_column_unlocked("workspaces", "use_pseudonyms", "INTEGER NOT NULL DEFAULT 0")
        self._ensure_column_unlocked("workspaces", "require_customer_scope", "INTEGER NOT NULL DEFAULT 0")
        self._ensure_column_unlocked("files", "customer_id", "TEXT")
        self._ensure_column_unlocked("files", "case_id", "TEXT")
        self._ensure_column_unlocked("files", "sensitivity_inherited", "INTEGER NOT NULL DEFAULT 0")
        self._ensure_column_unlocked("audit_events", "user_id", "TEXT")
        self._ensure_column_unlocked("audit_events", "session_id", "TEXT")
        self._ensure_column_unlocked("audit_events", "customer_id", "TEXT")
        self._ensure_column_unlocked("audit_events", "case_id", "TEXT")
        self._ensure_column_unlocked("audit_events", "agent_verified", "INTEGER")
        self._ensure_column_unlocked("approval_requests", "user_id", "TEXT")
        self._ensure_column_unlocked("approval_requests", "customer_id", "TEXT")
        self._ensure_column_unlocked("approval_requests", "case_id", "TEXT")
        self._ensure_column_unlocked("approval_requests", "redemption_hash", "TEXT")
        self._ensure_column_unlocked("approval_grants", "redemption_hash", "TEXT")

    def _ensure_column_unlocked(self, table: str, column: str, col_def: str) -> None:
        cols = {row["name"] for row in self._conn.execute(f"PRAGMA table_info({table})").fetchall()}
        if column not in cols:
            self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_def}")

    def _get_meta_unlocked(self, key: str) -> str | None:
        row = self._conn.execute("SELECT value FROM vault_meta WHERE key = ?", (key,)).fetchone()
        return str(row["value"]) if row is not None else None

    def _set_meta_unlocked(self, key: str, value: str) -> None:
        self._conn.execute(
            "INSERT INTO vault_meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    def _verify_or_init_cipher_unlocked(self) -> None:
        existing_verifier = self._get_meta_unlocked("cipher_verifier")
        if self.cipher is None:
            if existing_verifier and existing_verifier.startswith("enc:v1:"):
                raise VaultDecryptionError(
                    f"Database {self.db_path} is encrypted at rest, "
                    "but encryption was disabled or no key was provided."
                )
            return
        if existing_verifier:
            check = self.cipher.decrypt_str(existing_verifier)
            if check != _KEY_VERIFIER_PLAINTEXT:
                raise VaultDecryptionError("Cipher verifier mismatch for encrypted VaultGraph database.")
        else:
            self._set_meta_unlocked("cipher_verifier", self.cipher.encrypt_str(_KEY_VERIFIER_PLAINTEXT))

    # ------------------------------------------------------------------
    # Field-level encryption helpers
    # ------------------------------------------------------------------
    def _enc_str(self, text: str) -> str:
        return self.cipher.encrypt_str(text) if self.cipher is not None else text

    def _dec_str(self, val: str) -> str:
        if self.cipher is not None:
            return self.cipher.decrypt_str(val, allow_legacy_plaintext=False)
        return val

    def _pack_vec(self, vec: list[float] | np.ndarray) -> bytes | None:
        arr = np.asarray(vec, dtype=np.float32)
        if arr.size == 0:
            return None
        raw = arr.tobytes()
        return self.cipher.encrypt_bytes(raw) if self.cipher is not None else raw

    def _unpack_vec(self, blob: bytes | None) -> list[float]:
        if not blob:
            return []
        raw = self.cipher.decrypt_bytes(blob, allow_legacy_raw=False) if self.cipher is not None else blob
        return np.frombuffer(raw, dtype=np.float32).tolist()

    # ------------------------------------------------------------------
    # Knowledge Graph state load & incremental mutations
    # ------------------------------------------------------------------
    def load_kg_snapshot(self) -> dict[str, Any]:
        with self._lock:
            workspaces: dict[str, dict[str, Any]] = {}
            for r in self._conn.execute("SELECT * FROM workspaces").fetchall():
                workspaces[r["workspace_id"]] = {
                    "workspace_id": r["workspace_id"],
                    "description": r["description"],
                    "default_sensitivity": r["default_sensitivity"],
                    "mcp_enabled": bool(r["mcp_enabled"]),
                    "privacy_mode": r["privacy_mode"] or "standard",
                    "redact_categories": json.loads(r["redact_categories_json"] or "[]"),
                    "use_pseudonyms": bool(r["use_pseudonyms"]),
                    "require_customer_scope": bool(r["require_customer_scope"]),
                }

            files: dict[str, dict[str, Any]] = {}
            for r in self._conn.execute("SELECT * FROM files").fetchall():
                files[r["file_id"]] = {
                    "file_id": r["file_id"],
                    "filename": r["filename"],
                    "workspace_id": r["workspace_id"],
                    "sensitivity": r["sensitivity"],
                    "sensitivity_inherited": bool(r["sensitivity_inherited"]),
                    "mcp_enabled": bool(r["mcp_enabled"]),
                    "customer_id": r["customer_id"],
                    "case_id": r["case_id"],
                }

            nodes: dict[str, dict[str, Any]] = {}
            for r in self._conn.execute("SELECT * FROM kg_nodes").fetchall():
                nodes[r["id"]] = {
                    "id": r["id"],
                    "label": self._dec_str(r["label"]),
                    "type": r["entity_type"],
                }

            edges: dict[str, dict[str, Any]] = {}
            for r in self._conn.execute("SELECT * FROM kg_edges").fetchall():
                edges[r["id"]] = {
                    "id": r["id"],
                    "source": r["source"],
                    "target": r["target"],
                    "relation": r["relation"],
                    "fact_text": self._dec_str(r["fact_text"]),
                    "file_id": r["file_id"],
                    "last_decision": r["last_decision"],
                    "vector": self._unpack_vec(r["vector_blob"]),
                }

            chunks: dict[str, dict[str, Any]] = {}
            for r in self._conn.execute("SELECT * FROM kg_chunks").fetchall():
                chunks[r["id"]] = {
                    "id": r["id"],
                    "text": self._dec_str(r["text"]),
                    "file_id": r["file_id"],
                    "vector": self._unpack_vec(r["vector_blob"]),
                }

            return {
                "workspaces": workspaces,
                "files": files,
                "nodes": nodes,
                "edges": edges,
                "chunks": chunks,
            }

    def save_kg_snapshot(
        self,
        *,
        workspaces: dict[str, dict[str, Any]],
        files: dict[str, dict[str, Any]],
        nodes: dict[str, dict[str, Any]],
        edges: dict[str, dict[str, Any]],
        chunks: dict[str, dict[str, Any]],
    ) -> None:
        now = _utc_now_iso()
        with self._lock, self._conn:
            # Sync workspaces (remove deleted, upsert current)
            if workspaces:
                placeholders = ",".join("?" for _ in workspaces)
                self._conn.execute(
                    f"DELETE FROM workspaces WHERE workspace_id NOT IN ({placeholders})",
                    tuple(workspaces.keys()),
                )
            else:
                self._conn.execute("DELETE FROM workspaces")

            self._conn.executemany(
                "INSERT INTO workspaces ("
                "workspace_id, description, default_sensitivity, mcp_enabled, "
                "privacy_mode, redact_categories_json, use_pseudonyms, require_customer_scope, updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(workspace_id) DO UPDATE SET "
                "description=excluded.description, default_sensitivity=excluded.default_sensitivity, "
                "mcp_enabled=excluded.mcp_enabled, privacy_mode=excluded.privacy_mode, "
                "redact_categories_json=excluded.redact_categories_json, "
                "use_pseudonyms=excluded.use_pseudonyms, "
                "require_customer_scope=excluded.require_customer_scope, updated_at=excluded.updated_at",
                [
                    (
                        ws["workspace_id"],
                        ws.get("description", ""),
                        ws.get("default_sensitivity", "INTERNAL"),
                        1 if ws.get("mcp_enabled", True) else 0,
                        ws.get("privacy_mode", "standard"),
                        json.dumps(ws.get("redact_categories", []), ensure_ascii=False),
                        1 if ws.get("use_pseudonyms", False) else 0,
                        1 if ws.get("require_customer_scope", False) else 0,
                        now,
                    )
                    for ws in workspaces.values()
                ],
            )

            # Sync files
            if files:
                placeholders = ",".join("?" for _ in files)
                self._conn.execute(
                    f"DELETE FROM files WHERE file_id NOT IN ({placeholders})",
                    tuple(files.keys()),
                )
            else:
                self._conn.execute("DELETE FROM files")

            self._conn.executemany(
                "INSERT INTO files ("
                "file_id, workspace_id, filename, storage_path, sensitivity, sensitivity_inherited, mcp_enabled, "
                "customer_id, case_id, ingestion_status, updated_at"
                ") VALUES (?, ?, ?, '', ?, ?, ?, ?, ?, 'INDEXED', ?) "
                "ON CONFLICT(file_id) DO UPDATE SET "
                "workspace_id=excluded.workspace_id, filename=excluded.filename, "
                "sensitivity=excluded.sensitivity, sensitivity_inherited=excluded.sensitivity_inherited, "
                "mcp_enabled=excluded.mcp_enabled, "
                "customer_id=excluded.customer_id, case_id=excluded.case_id, "
                "ingestion_status='INDEXED', updated_at=excluded.updated_at",
                [
                    (
                        f["file_id"],
                        f["workspace_id"],
                        f["filename"],
                        f["sensitivity"],
                        1 if f.get("sensitivity_inherited", False) else 0,
                        1 if f.get("mcp_enabled", True) else 0,
                        f.get("customer_id"),
                        f.get("case_id"),
                        now,
                    )
                    for f in files.values()
                ],
            )

            # Replace KG nodes, edges, chunks atomically inside the transaction
            self._conn.execute("DELETE FROM kg_edges")
            self._conn.execute("DELETE FROM kg_chunks")
            self._conn.execute("DELETE FROM kg_nodes")

            if nodes:
                self._conn.executemany(
                    "INSERT INTO kg_nodes (id, label, entity_type) VALUES (?, ?, ?)",
                    [(n["id"], self._enc_str(n["label"]), n["type"]) for n in nodes.values()],
                )

            if edges:
                self._conn.executemany(
                    "INSERT INTO kg_edges (id, source, target, relation, fact_text, file_id, last_decision, vector_blob) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    [
                        (
                            e["id"],
                            e["source"],
                            e["target"],
                            e["relation"],
                            self._enc_str(e["fact_text"]),
                            e["file_id"],
                            e.get("last_decision"),
                            self._pack_vec(e.get("vector", [])),
                        )
                        for e in edges.values()
                    ],
                )

            if chunks:
                self._conn.executemany(
                    "INSERT INTO kg_chunks (id, text, file_id, vector_blob) VALUES (?, ?, ?, ?)",
                    [
                        (
                            c["id"],
                            self._enc_str(c["text"]),
                            c["file_id"],
                            self._pack_vec(c.get("vector", [])),
                        )
                        for c in chunks.values()
                    ],
                )

    # ------------------------------------------------------------------
    # Audit Events, Pending Approvals & Single-Use Grants
    # ------------------------------------------------------------------
    def insert_audit_event(self, event: dict[str, Any]) -> None:
        results_serialized = json.dumps(event.get("results", []), ensure_ascii=False)
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO audit_events ("
                "request_id, timestamp, agent_client, user_id, session_id, "
                "query, stated_reason, workspace_id, customer_id, case_id, results_json, agent_verified"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    event["request_id"],
                    event["timestamp"],
                    event["agent_client"],
                    event.get("user_id"),
                    event.get("session_id"),
                    self._enc_str(event["query"]),
                    self._enc_str(event["stated_reason"]),
                    event.get("workspace_id"),
                    event.get("customer_id"),
                    event.get("case_id"),
                    self._enc_str(results_serialized),
                    None if event.get("agent_verified") is None else int(bool(event["agent_verified"])),
                ),
            )

    def list_audit_events(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM audit_events ORDER BY timestamp DESC LIMIT ?",
                (limit,),
            ).fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                out.append(
                    {
                        "request_id": r["request_id"],
                        "timestamp": r["timestamp"],
                        "agent_client": r["agent_client"],
                        "user_id": r["user_id"],
                        "session_id": r["session_id"],
                        "query": self._dec_str(r["query"]),
                        "stated_reason": self._dec_str(r["stated_reason"]),
                        "workspace_id": r["workspace_id"],
                        "customer_id": r["customer_id"],
                        "case_id": r["case_id"],
                        "results": json.loads(self._dec_str(r["results_json"])),
                        "agent_verified": None if r["agent_verified"] is None else bool(r["agent_verified"]),
                    }
                )
            return out

    def clear_audit_and_approvals(self) -> None:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM audit_events")
            self._conn.execute("DELETE FROM approval_requests")
            self._conn.execute("DELETE FROM approval_grants")
            self._conn.execute("DELETE FROM pseudonym_mappings")

    def upsert_approval_request(self, item: dict[str, Any]) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO approval_requests ("
                "approval_id, request_id, fact_id, agent_client, user_id, query, stated_reason, "
                "workspace_id, customer_id, case_id, file_id, sensitivity, candidate_fact, "
                "status, created_at, expires_at, resolved_at, redemption_hash"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(approval_id) DO UPDATE SET "
                "status=excluded.status, resolved_at=excluded.resolved_at",
                (
                    item["approval_id"],
                    item["request_id"],
                    item["fact_id"],
                    item["agent_client"],
                    item.get("user_id"),
                    self._enc_str(item["query"]),
                    self._enc_str(item["stated_reason"]),
                    item["workspace_id"],
                    item.get("customer_id"),
                    item.get("case_id"),
                    item["file_id"],
                    item["sensitivity"],
                    self._enc_str(item["candidate_fact"]),
                    item["status"],
                    item["created_at"],
                    item["expires_at_iso"],
                    item.get("resolved_at"),
                    item.get("redemption_hash"),
                ),
            )

    def update_approval_status(self, approval_id: str, status: str, resolved_at: str | None = None) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE approval_requests SET status = ?, resolved_at = COALESCE(?, resolved_at) WHERE approval_id = ?",
                (status, resolved_at, approval_id),
            )

    def load_approval_requests(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM approval_requests").fetchall()
            out: list[dict[str, Any]] = []
            for r in rows:
                exp_iso = str(r["expires_at"])
                try:
                    exp_epoch = datetime.fromisoformat(exp_iso.replace("Z", "+00:00")).timestamp()
                except ValueError:
                    exp_epoch = 0.0
                out.append(
                    {
                        "approval_id": r["approval_id"],
                        "request_id": r["request_id"],
                        "fact_id": r["fact_id"],
                        "created_at": r["created_at"],
                        "expires_at": exp_epoch,
                        "expires_at_iso": exp_iso,
                        "agent_client": r["agent_client"],
                        "user_id": r["user_id"],
                        "query": self._dec_str(r["query"]),
                        "stated_reason": self._dec_str(r["stated_reason"]),
                        "workspace_id": r["workspace_id"],
                        "customer_id": r["customer_id"],
                        "case_id": r["case_id"],
                        "file_id": r["file_id"],
                        "sensitivity": r["sensitivity"],
                        "candidate_fact": self._dec_str(r["candidate_fact"]),
                        "status": r["status"],
                        "redemption_hash": r["redemption_hash"],
                    }
                )
            return out

    def upsert_approval_grant(self, grant: dict[str, Any]) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR REPLACE INTO approval_grants ("
                "approval_id, fact_id, agent_client, user_id, workspace_id, customer_id, case_id, "
                "sensitivity, query_norm, reason_norm, expires_at, redemption_hash"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    grant["approval_id"],
                    grant["fact_id"],
                    grant["agent_client"],
                    grant.get("user_id"),
                    grant["workspace_id"],
                    grant.get("customer_id"),
                    grant.get("case_id"),
                    grant["sensitivity"],
                    self._enc_str(grant["query_norm"]),
                    self._enc_str(grant["reason_norm"]),
                    float(grant["expires_at"]),
                    grant.get("redemption_hash"),
                ),
            )

    def delete_approval_grant(self, approval_id: str) -> None:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM approval_grants WHERE approval_id = ?", (approval_id,))

    def delete_approval_request(self, approval_id: str) -> None:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM approval_requests WHERE approval_id = ?", (approval_id,))

    def load_approval_grants(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM approval_grants").fetchall()
            return [
                {
                    "approval_id": r["approval_id"],
                    "fact_id": r["fact_id"],
                    "agent_client": r["agent_client"],
                    "user_id": r["user_id"],
                    "workspace_id": r["workspace_id"],
                    "customer_id": r["customer_id"],
                    "case_id": r["case_id"],
                    "sensitivity": r["sensitivity"],
                    "query_norm": self._dec_str(r["query_norm"]),
                    "reason_norm": self._dec_str(r["reason_norm"]),
                    "expires_at": float(r["expires_at"]),
                    "redemption_hash": r["redemption_hash"],
                }
                for r in rows
            ]

    # ------------------------------------------------------------------
    # Session Pseudonym Mappings
    # ------------------------------------------------------------------
    def _key_hmac(self, canonical_key: str) -> str:
        if self.cipher is not None:
            return self.cipher.hmac_digest(canonical_key)
        import hashlib

        return hashlib.sha256(canonical_key.encode("utf-8")).hexdigest()

    def save_pseudonym(self, session_id: str, category: str, canonical_key: str, raw_value: str, pseudonym: str) -> None:
        key_digest = self._key_hmac(canonical_key)
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT OR IGNORE INTO pseudonym_mappings ("
                "session_id, category, canonical_key_hmac, raw_value_enc, pseudonym"
                ") VALUES (?, ?, ?, ?, ?)",
                (session_id, category, key_digest, self._enc_str(raw_value), pseudonym),
            )

    def load_pseudonyms(self) -> list[dict[str, str]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM pseudonym_mappings ORDER BY rowid ASC").fetchall()
            return [
                {
                    "session_id": r["session_id"],
                    "category": r["category"],
                    "raw_value": self._dec_str(r["raw_value_enc"]),
                    "pseudonym": r["pseudonym"],
                }
                for r in rows
            ]

    # ------------------------------------------------------------------
    # User Identity & Per-Sandbox / Per-Customer ACLs
    # ------------------------------------------------------------------
    def upsert_user(self, user: dict[str, Any]) -> None:
        now = _utc_now_iso()
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO users ("
                "user_id, display_name, role, api_key_hash, allowed_workspaces_json, "
                "allowed_customers_json, active, updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET "
                "display_name=excluded.display_name, role=excluded.role, "
                "api_key_hash=excluded.api_key_hash, "
                "allowed_workspaces_json=excluded.allowed_workspaces_json, "
                "allowed_customers_json=excluded.allowed_customers_json, "
                "active=excluded.active, updated_at=excluded.updated_at",
                (
                    user["user_id"],
                    user.get("display_name", ""),
                    user.get("role", "member"),
                    user["api_key_hash"],
                    json.dumps(user.get("allowed_workspaces", ["*"]), ensure_ascii=False),
                    json.dumps(user.get("allowed_customers", ["*"]), ensure_ascii=False),
                    1 if user.get("active", True) else 0,
                    now,
                ),
            )

    def delete_user(self, user_id: str) -> bool:
        with self._lock, self._conn:
            cur = self._conn.execute("DELETE FROM users WHERE user_id = ?", (user_id,))
            return cur.rowcount > 0

    def load_users(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM users").fetchall()
            return {
                r["user_id"]: {
                    "user_id": r["user_id"],
                    "display_name": r["display_name"],
                    "role": r["role"],
                    "api_key_hash": r["api_key_hash"],
                    "allowed_workspaces": json.loads(r["allowed_workspaces_json"] or '["*"]'),
                    "allowed_customers": json.loads(r["allowed_customers_json"] or '["*"]'),
                    "active": bool(r["active"]),
                }
                for r in rows
            }

    # ------------------------------------------------------------------
    # Encrypted Context Control Workspace State
    # ------------------------------------------------------------------
    def load_cc_state(self, namespace: str = "default") -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT payload_json FROM cc_state WHERE namespace = ?",
                (namespace,),
            ).fetchone()
            if row is None:
                return None
            raw = self._dec_str(str(row["payload_json"]))
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else None

    def save_cc_state(self, payload: dict[str, Any], namespace: str = "default") -> None:
        now = _utc_now_iso()
        serialized = json.dumps(payload, ensure_ascii=False)
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO cc_state (namespace, payload_json, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(namespace) DO UPDATE SET payload_json = excluded.payload_json, updated_at = excluded.updated_at",
                (namespace, self._enc_str(serialized), now),
            )
