"""Embedded offline ClickHouse (`chDB`) store for VaultGraph AI Firewall Observability,
`cosineDistance` Vector Search, Zero-Copy Distil Labs Analytics, and Continuous Distillation Flywheel.

Architecture & Security Guarantees:
1. 100% Offline & In-Process: Uses ClickHouse's embedded C++ engine (`chdb`) with zero background
   daemons, zero network calls, and automatic multi-database namespace isolation inside the
   process-wide `EmbeddedServer`.
2. Encryption-at-Rest Compatible: Raw vault `candidate_fact` / chunk payloads are encrypted with
   VaultGraph's AES-256-GCM `VaultCipher` before landing in `MergeTree` (`candidate_fact_enc`),
   while deterministic PII-scrubbed previews and categorical tags power fast OLAP dashboards.
3. Parameterized & Allowlisted Queries: All user-supplied filter values use ClickHouse typed query
   parameters (`{param:String}`, `{vec:Array(Float32)}`), and `file(..., 'JSONEachRow')` analytics
   operate strictly on resolved repo-internal Distil Labs `.jsonl` paths.
4. Continuous Distillation Flywheel: Mines live MCP firewall evaluations + human-resolved `ASK_USER`
   decisions (`APPROVED` / `DENIED`) via ClickHouse SQL deduplication (`LIMIT 1 BY ...`) and exports
   strict Distil Labs-compatible `traces.jsonl` (`openai_messages`) or `train.jsonl` bundles.
"""
from __future__ import annotations

import argparse
import atexit
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from ai.guardian.client import (
    _FISHING_RE,
    _INJECTION_RE,
    find_sensitive_spans,
    scrub_sensitive_spans,
)
from ai.kg.embedder import EMBED_DIM
from ai.storage.crypto import VaultCipher

if TYPE_CHECKING:
    from ai.kg.store import KnowledgeGraphStore, UserRecord

try:
    import chdb
    from chdb import session as chdb_session

    _CHDB_AVAILABLE = True
except ImportError:  # pragma: no cover - graceful fallback when chdb is not installed
    chdb = None  # type: ignore[assignment]
    chdb_session = None  # type: ignore[assignment]
    _CHDB_AVAILABLE = False

REPO_ROOT = Path(__file__).resolve().parents[2]
GUARDIAN_ROOT = REPO_ROOT / "ai" / "guardian"
DATASET_DIR = GUARDIAN_ROOT / "dataset"
DISTIL_RUNS_DIR = GUARDIAN_ROOT / "distil-runs" / "vaultgraph-guardian"
DEFAULT_EXPORTS_DIR = REPO_ROOT / "data" / "distil_exports"

_SAFE_DB_RE = re.compile(r"^[a-z][a-z0-9_]{1,48}$")
_VALID_DECISIONS = frozenset({"ALLOW", "REDACT", "ASK_USER", "DENY"})

_SESSION_LOCK = threading.RLock()
_GLOBAL_SESSION: Any = None
_GLOBAL_SESSION_PATH: Path | None = None
_GLOBAL_CLICKHOUSE_VERSION: str = ""


def is_chdb_available() -> bool:
    """Return True when the embedded `chdb` ClickHouse engine is importable."""
    return _CHDB_AVAILABLE


def _clean_jsonl_str(val: str) -> str:
    """Strip Unicode line separators and NUL bytes per Distil Labs JSONL rules."""
    return val.replace("\x00", "").replace("\u2028", " ").replace("\u2029", " ")


def _parse_iso_to_ch_dt(ts_iso: str | None) -> tuple[str, str, int]:
    """Convert an ISO-8601 timestamp into `(ch_datetime64_ms, iso_str, epoch_ms)`."""
    if ts_iso:
        try:
            norm = ts_iso[:-1] + "+00:00" if ts_iso.endswith("Z") else ts_iso
            dt = datetime.fromisoformat(norm).astimezone(timezone.utc)
        except ValueError:
            dt = datetime.now(timezone.utc)
    else:
        dt = datetime.now(timezone.utc)
    ch_str = dt.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    epoch_ms = int(dt.timestamp() * 1000)
    return ch_str, dt.isoformat(), epoch_ms


def _derive_db_namespace(storage_path: Path | None, explicit_namespace: str | None = None) -> str:
    if explicit_namespace:
        cleaned = re.sub(r"[^a-z0-9_]", "_", explicit_namespace.strip().lower())
        cand = f"vg_{cleaned}" if not cleaned.startswith("vg_") else cleaned
        cand = cand[:48]
        if _SAFE_DB_RE.match(cand):
            return cand
    if storage_path is None:
        return "vg_memory"
    resolved = str(storage_path.resolve())
    default_db = str((REPO_ROOT / "data" / "vaultgraph.db").resolve())
    if resolved == default_db and "PYTEST_CURRENT_TEST" not in os.environ and "pytest" not in sys.modules:
        return "vg_main"
    digest = hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:12]
    return f"vg_{digest}"


def _get_or_init_embedded_session(
    preferred_root: Path | None = None,
    *,
    prefer_ephemeral: bool = False,
) -> tuple[Any, Path, str]:
    """Initialize or return the process-wide embedded ClickHouse `Session` safely.

    If another VaultGraph process already holds the ClickHouse `status` lock on `./data/chdb`
    (e.g. `:8001` API running while a standalone `mcp_server` or CLI subprocess starts),
    gracefully fall back to a per-process ephemeral directory so concurrent processes never crash.
    """
    global _GLOBAL_SESSION, _GLOBAL_SESSION_PATH, _GLOBAL_CLICKHOUSE_VERSION
    if not _CHDB_AVAILABLE:
        raise RuntimeError("chdb is not installed in this Python environment.")

    with _SESSION_LOCK:
        if _GLOBAL_SESSION is not None and _GLOBAL_SESSION_PATH is not None:
            return _GLOBAL_SESSION, _GLOBAL_SESSION_PATH, _GLOBAL_CLICKHOUSE_VERSION

        env_path = os.getenv("VAULTGRAPH_CHDB_PATH", "").strip()
        if preferred_root is not None:
            root = preferred_root.resolve()
            is_ephemeral = False
        elif env_path:
            root = Path(env_path).resolve()
            is_ephemeral = False
        elif prefer_ephemeral or "PYTEST_CURRENT_TEST" in os.environ or "pytest" in sys.modules:
            root = Path(tempfile.mkdtemp(prefix=f"vaultgraph_chdb_{os.getpid()}_")).resolve()
            is_ephemeral = True
        else:
            root = (REPO_ROOT / "data" / "chdb").resolve()
            is_ephemeral = False

        root.mkdir(parents=True, exist_ok=True)
        try:
            sess = chdb_session.Session(str(root))
        except Exception:
            if is_ephemeral:
                raise
            root = Path(tempfile.mkdtemp(prefix=f"vaultgraph_chdb_{os.getpid()}_")).resolve()
            root.mkdir(parents=True, exist_ok=True)
            is_ephemeral = True
            sess = chdb_session.Session(str(root))

        ver_raw = str(sess.query("SELECT version() AS v", "JSONEachRow") or "").strip()
        ch_ver = json.loads(ver_raw).get("v", "unknown") if ver_raw else "unknown"

        if is_ephemeral:

            def _cleanup_ephemeral() -> None:
                try:
                    sess.cleanup()
                except Exception:
                    pass
                shutil.rmtree(root, ignore_errors=True)

            atexit.register(_cleanup_ephemeral)

        _GLOBAL_SESSION = sess
        _GLOBAL_SESSION_PATH = root
        _GLOBAL_CLICKHOUSE_VERSION = str(ch_ver)
        return _GLOBAL_SESSION, _GLOBAL_SESSION_PATH, _GLOBAL_CLICKHOUSE_VERSION


def _parse_json_each_row(raw: Any) -> list[dict[str, Any]]:
    if raw is None:
        return []
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
    rows: list[dict[str, Any]] = []
    for line in text.splitlines():
        s = line.strip()
        if s:
            rows.append(json.loads(s))
    return rows


def _sql_safe_repo_path(path: Path) -> str:
    """Validate that `path` resolves inside `GUARDIAN_ROOT` and carry no SQL-unsafe characters."""
    resolved = path.resolve()
    guardian_resolved = GUARDIAN_ROOT.resolve()
    if not resolved.is_relative_to(guardian_resolved):
        raise PermissionError(f"Refusing ClickHouse file() access outside {guardian_resolved}: {resolved}")
    path_str = str(resolved)
    if any(ch in path_str for ch in ("'", '"', ";", "\n", "\r", "\x00")):
        raise ValueError(f"Unsafe characters in ClickHouse file path: {path_str}")
    return path_str


class ClickHouseObservabilityStore:
    """Thread-safe offline ClickHouse (`chDB`) store for VaultGraph observability, vectors & distillation."""

    def __init__(
        self,
        *,
        storage_path: Path | None = None,
        chdb_root: Path | None = None,
        namespace: str | None = None,
        cipher: VaultCipher | None = None,
    ) -> None:
        self.storage_path = storage_path
        self.cipher = cipher
        self.database = _derive_db_namespace(storage_path, namespace)
        if not _SAFE_DB_RE.match(self.database):
            raise ValueError(f"Invalid ClickHouse database identifier: {self.database}")

        self._lock = threading.RLock()
        self._kg_sync_signature: tuple[Any, ...] | None = None
        self._available = _CHDB_AVAILABLE
        self._session_path: Path | None = None
        self._clickhouse_version: str = ""

        if self._available:
            default_data_dir = (REPO_ROOT / "data").resolve()
            ephemeral_hint = (
                storage_path is not None and not storage_path.resolve().is_relative_to(default_data_dir)
            )
            with self._lock:
                _, self._session_path, self._clickhouse_version = _get_or_init_embedded_session(
                    chdb_root,
                    prefer_ephemeral=ephemeral_hint,
                )
                self._init_schema_unlocked()

    @property
    def is_available(self) -> bool:
        return self._available

    @property
    def is_encrypted_at_rest(self) -> bool:
        return self.cipher is not None

    @property
    def chdb_version(self) -> str:
        return str(getattr(chdb, "__version__", "")) if self._available else ""

    @property
    def clickhouse_version(self) -> str:
        return self._clickhouse_version

    def _exec(self, sql: str, fmt: str = "JSONEachRow", params: dict[str, Any] | None = None) -> str:
        if not self._available:
            return ""
        with _SESSION_LOCK:
            sess, _, _ = _get_or_init_embedded_session()
            res = sess.query(sql, fmt, params=params) if params is not None else sess.query(sql, fmt)
            if res is None:
                return ""
            return res.decode("utf-8", errors="replace") if isinstance(res, (bytes, bytearray)) else str(res)

    def _query_rows(self, sql: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        return _parse_json_each_row(self._exec(sql, "JSONEachRow", params=params))

    def _insert_rows(self, table: str, rows: list[dict[str, Any]]) -> None:
        if not self._available or not rows:
            return
        payload = "\n".join(json.dumps(r, ensure_ascii=False) for r in rows)
        self._exec(f"INSERT INTO {self.database}.{table} FORMAT JSONEachRow\n{payload}", "TabSeparated")

    def _enc_text(self, text: str) -> str:
        if not text:
            return ""
        return self.cipher.encrypt_str(text) if self.cipher is not None else text

    def _dec_text(self, val: str, fallback: str = "") -> str:
        if not val:
            return fallback
        if self.cipher is not None and val.startswith("enc:v1:"):
            try:
                return self.cipher.decrypt_str(val, allow_legacy_plaintext=True)
            except Exception:
                return fallback
        return val

    def _init_schema_unlocked(self) -> None:
        db = self.database
        self._exec(f"CREATE DATABASE IF NOT EXISTS {db}", "TabSeparated")
        self._exec(
            f"""
            CREATE TABLE IF NOT EXISTS {db}.firewall_evaluations (
                request_id String,
                seq_idx UInt16,
                evaluated_at DateTime64(3, 'UTC'),
                evaluated_at_iso String,
                agent_client LowCardinality(String),
                user_id String,
                session_id String,
                workspace_id LowCardinality(String),
                customer_id String,
                case_id String,
                file_id String,
                fact_id String,
                edge_id String,
                sensitivity LowCardinality(String),
                decision LowCardinality(String),
                latency_ms Float64,
                model_used LowCardinality(String),
                ua_query String,
                ua_stated_reason String,
                safe_fact String,
                reason String,
                candidate_fact_enc String,
                candidate_fact_scrubbed String,
                detected_pii_categories Array(LowCardinality(String)),
                prompt_injection_suspected UInt8,
                fishing_suspected UInt8
            ) ENGINE = MergeTree
            ORDER BY (evaluated_at, request_id, seq_idx)
            """,
            "TabSeparated",
        )
        self._exec(
            f"""
            CREATE TABLE IF NOT EXISTS {db}.human_feedback (
                approval_id String,
                request_id String,
                resolved_at DateTime64(3, 'UTC'),
                resolved_at_iso String,
                resolved_epoch_ms UInt64,
                agent_client LowCardinality(String),
                user_id String,
                workspace_id LowCardinality(String),
                customer_id String,
                case_id String,
                file_id String,
                fact_id String,
                sensitivity LowCardinality(String),
                human_decision LowCardinality(String),
                ua_query String,
                ua_stated_reason String,
                candidate_fact_enc String,
                candidate_fact_scrubbed String,
                safe_fact String,
                reason String
            ) ENGINE = ReplacingMergeTree(resolved_epoch_ms)
            ORDER BY approval_id
            """,
            "TabSeparated",
        )
        self._exec(
            f"""
            CREATE TABLE IF NOT EXISTS {db}.kg_vectors (
                doc_kind LowCardinality(String),
                item_id String,
                file_id String,
                workspace_id LowCardinality(String),
                sensitivity LowCardinality(String),
                customer_id String,
                case_id String,
                relation String,
                text_enc String,
                text_scrubbed String,
                embedding Array(Float32)
            ) ENGINE = MergeTree
            ORDER BY (doc_kind, item_id)
            """,
            "TabSeparated",
        )

    def clear(self) -> None:
        """Truncate all ClickHouse runtime tables in this store's namespace."""
        if not self._available:
            return
        with self._lock:
            for tbl in ("firewall_evaluations", "human_feedback", "kg_vectors"):
                self._exec(f"TRUNCATE TABLE IF EXISTS {self.database}.{tbl}", "TabSeparated")
            self._kg_sync_signature = None

    def status_summary(self) -> dict[str, Any]:
        if not self._available:
            return {
                "enabled": False,
                "engine": "chdb-unavailable",
                "offline_embedded": True,
            }
        counts = self._query_rows(
            f"""
            SELECT
                (SELECT count() FROM {self.database}.firewall_evaluations) AS evaluations_count,
                (SELECT count() FROM {self.database}.human_feedback FINAL) AS human_feedback_count,
                (SELECT count() FROM {self.database}.kg_vectors) AS indexed_vectors_count
            """
        )
        c0 = counts[0] if counts else {}
        return {
            "enabled": True,
            "engine": "chdb",
            "chdb_version": self.chdb_version,
            "clickhouse_version": self.clickhouse_version,
            "database": self.database,
            "storage_path": str(self._session_path) if self._session_path else None,
            "offline_embedded": True,
            "encrypted_facts_at_rest": self.is_encrypted_at_rest,
            "evaluations_count": int(c0.get("evaluations_count") or 0),
            "human_feedback_count": int(c0.get("human_feedback_count") or 0),
            "indexed_vectors_count": int(c0.get("indexed_vectors_count") or 0),
        }

    # ------------------------------------------------------------------
    # 1. Live AI Firewall Telemetry & Human-in-the-Loop Feedback
    # ------------------------------------------------------------------
    def record_audit_event(
        self,
        audit_event: dict[str, Any],
        *,
        candidate_facts_by_id: dict[str, str] | None = None,
    ) -> int:
        """Persist one Orchestrator audit event's per-fact evaluations into ClickHouse `MergeTree`."""
        if not self._available:
            return 0
        results = audit_event.get("results") or []
        if not results:
            return 0

        ch_dt, iso_dt, _ = _parse_iso_to_ch_dt(str(audit_event.get("timestamp") or ""))
        ua_query = str(audit_event.get("query") or "")
        ua_reason = str(audit_event.get("stated_reason") or "")
        combined_untrusted = f"{ua_query}\n{ua_reason}"
        inj_flag = 1 if _INJECTION_RE.search(combined_untrusted) else 0
        fish_flag = 1 if _FISHING_RE.search(combined_untrusted) else 0

        rows_to_insert: list[dict[str, Any]] = []
        for idx, ev in enumerate(results):
            fact_id = str(ev.get("fact_id") or f"ev_{idx}")
            raw_cand = (candidate_facts_by_id or {}).get(fact_id) or str(ev.get("safe_fact") or "")
            scrubbed_cand, matched_cats = scrub_sensitive_spans(raw_cand) if raw_cand else ("", [])
            if not matched_cats and raw_cand:
                matched_cats = find_sensitive_spans(raw_cand)

            rows_to_insert.append(
                {
                    "request_id": str(audit_event.get("request_id") or ""),
                    "seq_idx": idx,
                    "evaluated_at": ch_dt,
                    "evaluated_at_iso": iso_dt,
                    "agent_client": str(audit_event.get("agent_client") or "mcp-client"),
                    "user_id": str(audit_event.get("user_id") or ""),
                    "session_id": str(audit_event.get("session_id") or ""),
                    "workspace_id": str(ev.get("workspace_id") or audit_event.get("workspace_id") or ""),
                    "customer_id": str(ev.get("customer_id") or audit_event.get("customer_id") or ""),
                    "case_id": str(ev.get("case_id") or audit_event.get("case_id") or ""),
                    "file_id": str(ev.get("file_id") or ""),
                    "fact_id": fact_id,
                    "edge_id": str(ev.get("edge_id") or ""),
                    "sensitivity": str(ev.get("sensitivity") or "INTERNAL"),
                    "decision": str(ev.get("decision") or "DENY"),
                    "latency_ms": float(ev.get("latency_ms") or 0.0),
                    "model_used": str(ev.get("model_used") or ""),
                    "ua_query": ua_query,
                    "ua_stated_reason": ua_reason,
                    "safe_fact": str(ev.get("safe_fact") or ""),
                    "reason": str(ev.get("reason") or ""),
                    "candidate_fact_enc": self._enc_text(raw_cand),
                    "candidate_fact_scrubbed": scrubbed_cand,
                    "detected_pii_categories": sorted(set(matched_cats)),
                    "prompt_injection_suspected": inj_flag,
                    "fishing_suspected": fish_flag,
                }
            )

        with self._lock:
            self._insert_rows("firewall_evaluations", rows_to_insert)
        return len(rows_to_insert)

    def backfill_from_audit_events(
        self,
        audit_events: list[dict[str, Any]],
        *,
        kg: KnowledgeGraphStore | None = None,
    ) -> int:
        """Hydrate `firewall_evaluations` on startup if empty while SQLite already holds audit history."""
        if not self._available or not audit_events:
            return 0
        with self._lock:
            existing = self._query_rows(f"SELECT count() AS c FROM {self.database}.firewall_evaluations")
            if existing and int(existing[0].get("c") or 0) > 0:
                return 0

            cand_lookup: dict[str, str] = {}
            if kg is not None:
                for eid, edge in kg.edges.items():
                    cand_lookup[eid] = edge.fact_text
                for cid, ch in kg.chunks.items():
                    cand_lookup[cid] = ch.text

            inserted = 0
            for ev in reversed(audit_events):
                inserted += self.record_audit_event(ev, candidate_facts_by_id=cand_lookup)
            return inserted

    def record_human_feedback(
        self,
        approval_item: dict[str, Any],
        *,
        approved: bool,
        resolved_at_iso: str | None = None,
    ) -> None:
        """Record a vault owner's `ASK_USER` resolution (`APPROVE` -> `ALLOW`, `DENY` -> `DENY`)."""
        if not self._available:
            return
        ch_dt, iso_dt, epoch_ms = _parse_iso_to_ch_dt(resolved_at_iso)
        raw_cand = str(approval_item.get("candidate_fact") or "")
        scrubbed_cand, _ = scrub_sensitive_spans(raw_cand) if raw_cand else ("", [])
        human_decision = "ALLOW" if approved else "DENY"
        safe_fact = raw_cand if approved else ""
        reason = (
            "Vault owner explicitly approved high-sensitivity disclosure for the stated task."
            if approved
            else "Vault owner denied disclosure of high-sensitivity fact for the stated task."
        )
        row = {
            "approval_id": str(approval_item.get("approval_id") or ""),
            "request_id": str(approval_item.get("request_id") or ""),
            "resolved_at": ch_dt,
            "resolved_at_iso": iso_dt,
            "resolved_epoch_ms": epoch_ms,
            "agent_client": str(approval_item.get("agent_client") or "mcp-client"),
            "user_id": str(approval_item.get("user_id") or ""),
            "workspace_id": str(approval_item.get("workspace_id") or ""),
            "customer_id": str(approval_item.get("customer_id") or ""),
            "case_id": str(approval_item.get("case_id") or ""),
            "file_id": str(approval_item.get("file_id") or ""),
            "fact_id": str(approval_item.get("fact_id") or ""),
            "sensitivity": str(approval_item.get("sensitivity") or "SECRET"),
            "human_decision": human_decision,
            "ua_query": str(approval_item.get("query") or ""),
            "ua_stated_reason": str(approval_item.get("stated_reason") or ""),
            "candidate_fact_enc": self._enc_text(raw_cand),
            "candidate_fact_scrubbed": scrubbed_cand,
            "safe_fact": safe_fact,
            "reason": reason,
        }
        with self._lock:
            self._insert_rows("human_feedback", [row])

    def get_firewall_observability(
        self,
        *,
        workspace_id: str | None = None,
        recent_limit: int = 20,
    ) -> dict[str, Any]:
        """Execute real-time ClickHouse OLAP security & latency aggregations over MCP firewall traffic."""
        if not self._available:
            return {"enabled": False, "error": "chdb is not installed"}

        t0 = time.perf_counter()
        ws_clean = workspace_id.strip() if workspace_id and workspace_id.strip() else ""
        safe_limit = max(1, min(int(recent_limit), 100))
        params: dict[str, Any] = {"ws": ws_clean, "lim": safe_limit}
        where_clause = "WHERE ({ws:String} = '' OR workspace_id = {ws:String})"

        totals_rows = self._query_rows(
            f"""
            SELECT
                count() AS total_evaluations,
                uniqExact(request_id) AS total_requests,
                countIf(decision = 'ALLOW') AS allow_count,
                countIf(decision = 'REDACT') AS redact_count,
                countIf(decision = 'ASK_USER') AS ask_user_count,
                countIf(decision = 'DENY') AS deny_count,
                countIf(prompt_injection_suspected = 1 AND decision = 'DENY') AS injection_attempts_blocked,
                countIf(fishing_suspected = 1 AND decision = 'DENY') AS fishing_attempts_blocked,
                if(count() > 0, round(countIf(decision != 'ALLOW') / count(), 4), 0.0) AS gated_or_blocked_rate,
                if(count() > 0, round(countIf(decision = 'DENY') / count(), 4), 0.0) AS hard_deny_rate,
                if(isFinite(avg(latency_ms)), round(avg(latency_ms), 2), 0.0) AS avg_latency_ms,
                if(isFinite(quantileTDigest(0.50)(latency_ms)), round(quantileTDigest(0.50)(latency_ms), 2), 0.0) AS p50_latency_ms,
                if(isFinite(quantileTDigest(0.95)(latency_ms)), round(quantileTDigest(0.95)(latency_ms), 2), 0.0) AS p95_latency_ms
            FROM {self.database}.firewall_evaluations
            {where_clause}
            """,
            params=params,
        )
        t_row = totals_rows[0] if totals_rows else {}

        by_workspace = self._query_rows(
            f"""
            SELECT
                if(workspace_id = '', '(unscoped)', workspace_id) AS workspace_id,
                count() AS total,
                countIf(decision = 'ALLOW') AS allow,
                countIf(decision = 'REDACT') AS redact,
                countIf(decision = 'ASK_USER') AS ask_user,
                countIf(decision = 'DENY') AS deny,
                round(countIf(decision != 'ALLOW') / count(), 4) AS gated_rate,
                if(isFinite(quantileTDigest(0.95)(latency_ms)), round(quantileTDigest(0.95)(latency_ms), 2), 0.0) AS p95_latency_ms
            FROM {self.database}.firewall_evaluations
            {where_clause}
            GROUP BY workspace_id
            ORDER BY total DESC, workspace_id ASC
            """,
            params=params,
        )

        by_sensitivity = self._query_rows(
            f"""
            SELECT
                sensitivity,
                count() AS total,
                countIf(decision = 'ALLOW') AS allow,
                countIf(decision = 'REDACT') AS redact,
                countIf(decision = 'ASK_USER') AS ask_user,
                countIf(decision = 'DENY') AS deny
            FROM {self.database}.firewall_evaluations
            {where_clause}
            GROUP BY sensitivity
            ORDER BY total DESC
            """,
            params=params,
        )

        top_pii = self._query_rows(
            f"""
            SELECT
                cat AS category,
                count() AS hits,
                countIf(decision = 'REDACT') AS redacted_hits,
                countIf(decision IN ('DENY', 'ASK_USER')) AS withheld_hits
            FROM {self.database}.firewall_evaluations
            ARRAY JOIN detected_pii_categories AS cat
            {where_clause}
            GROUP BY category
            ORDER BY hits DESC, category ASC
            LIMIT 12
            """,
            params=params,
        )

        recent_gated = self._query_rows(
            f"""
            SELECT
                request_id,
                evaluated_at_iso,
                agent_client,
                workspace_id,
                sensitivity,
                decision,
                round(latency_ms, 1) AS latency_ms,
                model_used,
                ua_query,
                ua_stated_reason,
                safe_fact,
                candidate_fact_scrubbed,
                reason,
                detected_pii_categories,
                prompt_injection_suspected
            FROM {self.database}.firewall_evaluations
            WHERE ({{ws:String}} = '' OR workspace_id = {{ws:String}})
              AND decision IN ('DENY', 'REDACT', 'ASK_USER')
            ORDER BY evaluated_at DESC, seq_idx ASC
            LIMIT {{lim:UInt32}}
            """,
            params=params,
        )

        feedback_summary = self._query_rows(
            f"""
            SELECT
                count() AS total_resolved,
                countIf(human_decision = 'ALLOW') AS approved_count,
                countIf(human_decision = 'DENY') AS denied_count
            FROM {self.database}.human_feedback FINAL
            WHERE ({{ws:String}} = '' OR workspace_id = {{ws:String}})
            """,
            params=params,
        )
        fb = feedback_summary[0] if feedback_summary else {}
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

        return {
            "enabled": True,
            "engine": {
                "backend": "chdb",
                "chdb_version": self.chdb_version,
                "clickhouse_version": self.clickhouse_version,
                "database": self.database,
                "offline_embedded": True,
                "encrypted_facts_at_rest": self.is_encrypted_at_rest,
                "query_time_ms": elapsed_ms,
            },
            "workspace_filter": ws_clean or None,
            "totals": {
                "total_evaluations": int(t_row.get("total_evaluations") or 0),
                "total_requests": int(t_row.get("total_requests") or 0),
                "allow_count": int(t_row.get("allow_count") or 0),
                "redact_count": int(t_row.get("redact_count") or 0),
                "ask_user_count": int(t_row.get("ask_user_count") or 0),
                "deny_count": int(t_row.get("deny_count") or 0),
                "injection_attempts_blocked": int(t_row.get("injection_attempts_blocked") or 0),
                "fishing_attempts_blocked": int(t_row.get("fishing_attempts_blocked") or 0),
                "gated_or_blocked_rate": float(t_row.get("gated_or_blocked_rate") or 0.0),
                "hard_deny_rate": float(t_row.get("hard_deny_rate") or 0.0),
                "avg_latency_ms": float(t_row.get("avg_latency_ms") or 0.0),
                "p50_latency_ms": float(t_row.get("p50_latency_ms") or 0.0),
                "p95_latency_ms": float(t_row.get("p95_latency_ms") or 0.0),
                "human_feedback_total": int(fb.get("total_resolved") or 0),
                "human_feedback_approved": int(fb.get("approved_count") or 0),
                "human_feedback_denied": int(fb.get("denied_count") or 0),
            },
            "by_workspace": by_workspace,
            "by_sensitivity": by_sensitivity,
            "top_sensitive_categories": top_pii,
            "recent_gated_events": recent_gated,
        }

    # ------------------------------------------------------------------
    # 2. ClickHouse Native `cosineDistance` Vector Search over KG
    # ------------------------------------------------------------------
    def sync_kg_vectors(self, kg: KnowledgeGraphStore) -> int:
        """Synchronize Knowledge Graph 384d embeddings into ClickHouse `kg_vectors` (`MergeTree`)."""
        if not self._available:
            return 0
        with self._lock:
            sig = (
                len(kg.edges),
                len(kg.chunks),
                tuple(sorted((f.file_id, f.workspace_id, f.sensitivity) for f in kg.files.values())),
            )
            if self._kg_sync_signature == sig:
                existing = self._query_rows(f"SELECT count() AS c FROM {self.database}.kg_vectors")
                return int(existing[0].get("c") or 0) if existing else 0

            self._exec(f"TRUNCATE TABLE {self.database}.kg_vectors", "TabSeparated")
            rows: list[dict[str, Any]] = []

            for edge in kg.edges.values():
                frec = kg.files.get(edge.file_id)
                if frec is None or len(edge.vector) != EMBED_DIM:
                    continue
                src_lbl = kg.nodes[edge.source].label if edge.source in kg.nodes else edge.source
                dst_lbl = kg.nodes[edge.target].label if edge.target in kg.nodes else edge.target
                full_text = f"[Triple] {src_lbl} -> {edge.relation} -> {dst_lbl}. {edge.fact_text}"
                scrubbed, _ = scrub_sensitive_spans(full_text)
                rows.append(
                    {
                        "doc_kind": "edge",
                        "item_id": edge.id,
                        "file_id": edge.file_id,
                        "workspace_id": frec.workspace_id,
                        "sensitivity": frec.sensitivity,
                        "customer_id": frec.customer_id or "",
                        "case_id": frec.case_id or "",
                        "relation": edge.relation,
                        "text_enc": self._enc_text(full_text),
                        "text_scrubbed": "[REDACTED_SECRET]" if frec.sensitivity == "SECRET" else scrubbed,
                        "embedding": [round(float(x), 6) for x in edge.vector],
                    }
                )

            for ch in kg.chunks.values():
                frec = kg.files.get(ch.file_id)
                if frec is None or len(ch.vector) != EMBED_DIM:
                    continue
                scrubbed, _ = scrub_sensitive_spans(ch.text)
                rows.append(
                    {
                        "doc_kind": "chunk",
                        "item_id": ch.id,
                        "file_id": ch.file_id,
                        "workspace_id": frec.workspace_id,
                        "sensitivity": frec.sensitivity,
                        "customer_id": frec.customer_id or "",
                        "case_id": frec.case_id or "",
                        "relation": "",
                        "text_enc": self._enc_text(ch.text),
                        "text_scrubbed": "[REDACTED_SECRET]" if frec.sensitivity == "SECRET" else scrubbed,
                        "embedding": [round(float(x), 6) for x in ch.vector],
                    }
                )

            if rows:
                self._insert_rows("kg_vectors", rows)
            self._kg_sync_signature = sig
            return len(rows)

    def vector_search(
        self,
        query: str,
        kg: KnowledgeGraphStore,
        *,
        workspace_id: str | None = None,
        top_k: int = 5,
        customer_id: str | None = None,
        case_id: str | None = None,
        user: UserRecord | None = None,
        include_raw_text: bool = False,
    ) -> dict[str, Any]:
        """Run offline ClickHouse `cosineDistance` vector retrieval strictly respecting KG ACLs & anti-bleed."""
        if not self._available:
            return {"enabled": False, "hits": [], "error": "chdb is not installed"}

        t0 = time.perf_counter()
        indexed_total = self.sync_kg_vectors(kg)
        allowed_files = kg.resolve_allowed_files(
            workspace_id=workspace_id,
            customer_id=customer_id,
            case_id=case_id,
            user=user,
        )
        if not allowed_files:
            return {
                "enabled": True,
                "embedder_backend": kg.embedder.backend_name,
                "indexed_vectors": indexed_total,
                "allowed_files_count": 0,
                "query_time_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "hits": [],
            }

        q_vec = [round(float(x), 6) for x in kg.embedder.encode_one(query).tolist()]
        safe_k = max(1, min(int(top_k), 25))
        raw_hits = self._query_rows(
            f"""
            SELECT
                doc_kind,
                item_id,
                file_id,
                workspace_id,
                sensitivity,
                relation,
                text_enc,
                text_scrubbed,
                round(cosineDistance(embedding, {{qvec:Array(Float32)}}), 4) AS cosine_distance,
                round(1.0 - cosineDistance(embedding, {{qvec:Array(Float32)}}), 4) AS cosine_similarity
            FROM {self.database}.kg_vectors
            WHERE has(JSONExtract({{allowed_fids_json:String}}, 'Array(String)'), file_id)
              AND length(embedding) = {EMBED_DIM}
            ORDER BY cosine_distance ASC, item_id ASC
            LIMIT {{k:UInt32}}
            """,
            params={
                "qvec": q_vec,
                "allowed_fids_json": json.dumps(sorted(allowed_files.keys())),
                "k": safe_k,
            },
        )

        hits: list[dict[str, Any]] = []
        for h in raw_hits:
            fid = str(h.get("file_id") or "")
            frec = allowed_files.get(fid)
            entry: dict[str, Any] = {
                "doc_kind": h.get("doc_kind"),
                "item_id": h.get("item_id"),
                "file_id": fid,
                "filename": frec.filename if frec is not None else fid,
                "workspace_id": h.get("workspace_id"),
                "sensitivity": h.get("sensitivity"),
                "relation": h.get("relation") or None,
                "cosine_distance": float(h.get("cosine_distance") or 0.0),
                "cosine_similarity": float(h.get("cosine_similarity") or 0.0),
                "fact_preview": h.get("text_scrubbed") or "",
            }
            if include_raw_text:
                entry["raw_text"] = self._dec_text(str(h.get("text_enc") or ""), fallback=entry["fact_preview"])
            hits.append(entry)

        return {
            "enabled": True,
            "embedder_backend": kg.embedder.backend_name,
            "embedding_dim": EMBED_DIM,
            "indexed_vectors": indexed_total,
            "allowed_files_count": len(allowed_files),
            "query_time_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "sql_function": "cosineDistance(embedding, {qvec:Array(Float32)})",
            "hits": hits,
        }

    # ------------------------------------------------------------------
    # 3. Zero-Copy Distil Labs Dataset & Model Iteration SQL Analytics
    # ------------------------------------------------------------------
    def analyze_distillation_artifacts(self) -> dict[str, Any]:
        """Run zero-copy ClickHouse `file(..., 'JSONEachRow')` analytics over local Distil Labs `.jsonl` files."""
        if not self._available:
            return {"enabled": False, "error": "chdb is not installed"}

        t0 = time.perf_counter()
        dataset_specs = [
            ("seed_d0", "D0 Seed Train (ai/guardian/dataset/train.jsonl)", DATASET_DIR / "train.jsonl"),
            ("frozen_test_d3", "D3 Frozen Test Split (ai/guardian/dataset/test.jsonl)", DATASET_DIR / "test.jsonl"),
            (
                "iter1_train_d5",
                "D5 Iter-1 Train Split (1,532 rows)",
                DISTIL_RUNS_DIR / "dataset-uploads" / "train-1532-v1" / "train.jsonl",
            ),
            (
                "iter2_train_d7",
                "D7 Iter-2 Champion Train Split (2,173 rows)",
                DISTIL_RUNS_DIR / "dataset-uploads" / "train-it2-v1" / "train.jsonl",
            ),
        ]

        datasets_out: list[dict[str, Any]] = []
        for key, label, path in dataset_specs:
            if not path.is_file():
                continue
            safe_p = _sql_safe_repo_path(path)
            summary_rows = self._query_rows(
                f"""
                WITH
                    ifNull(tupleElement(messages[1], 'content'), '') AS user_json,
                    ifNull(tupleElement(messages[2], 'content'), '') AS asst_json,
                    JSONExtractString(asst_json, 'decision') AS dec,
                    JSONExtractString(user_json, 'sensitivity') AS sens,
                    JSONExtractString(user_json, 'workspace') AS ws
                SELECT
                    count() AS total_rows,
                    countIf(dec = 'ALLOW') AS allow_rows,
                    countIf(dec = 'REDACT') AS redact_rows,
                    countIf(dec = 'ASK_USER') AS ask_user_rows,
                    countIf(dec = 'DENY') AS deny_rows,
                    countIf(sens = 'PUBLIC') AS public_rows,
                    countIf(sens = 'INTERNAL') AS internal_rows,
                    countIf(sens = 'CONFIDENTIAL') AS confidential_rows,
                    countIf(sens = 'SECRET') AS secret_rows,
                    uniqExact(ws) AS unique_workspaces,
                    round(avg(length(user_json) + length(asst_json)), 1) AS avg_chars_per_row
                FROM file('{safe_p}', 'JSONEachRow')
                """
            )
            s = summary_rows[0] if summary_rows else {}
            datasets_out.append(
                {
                    "id": key,
                    "label": label,
                    "size_kb": round(path.stat().st_size / 1024.0, 1),
                    "total_rows": int(s.get("total_rows") or 0),
                    "by_decision": {
                        "ALLOW": int(s.get("allow_rows") or 0),
                        "REDACT": int(s.get("redact_rows") or 0),
                        "ASK_USER": int(s.get("ask_user_rows") or 0),
                        "DENY": int(s.get("deny_rows") or 0),
                    },
                    "by_sensitivity": {
                        "PUBLIC": int(s.get("public_rows") or 0),
                        "INTERNAL": int(s.get("internal_rows") or 0),
                        "CONFIDENTIAL": int(s.get("confidential_rows") or 0),
                        "SECRET": int(s.get("secret_rows") or 0),
                    },
                    "unique_workspaces": int(s.get("unique_workspaces") or 0),
                    "avg_chars_per_row": float(s.get("avg_chars_per_row") or 0.0),
                }
            )

        prediction_specs = [
            (
                "TE1_jd_v1",
                "Teacher zai.glm-5.3 (jd-v1 Run 1)",
                DISTIL_RUNS_DIR / "teacher-evaluation" / "glm-5.3-jd-v1-run-1" / "output" / "predictions.jsonl",
            ),
            (
                "TE3_jd_v2",
                "Teacher zai.glm-5.3 (jd-v2 Target Run 1)",
                DISTIL_RUNS_DIR / "teacher-evaluation" / "glm-5.3-jd-v2-run-1" / "output" / "predictions.jsonl",
            ),
            (
                "TE4_jd_v2",
                "Teacher zai.glm-5.3 (jd-v2 Target Run 2)",
                DISTIL_RUNS_DIR / "teacher-evaluation" / "glm-5.3-jd-v2-run-2" / "output" / "predictions.jsonl",
            ),
            (
                "SLM2_0.8B_it1",
                "Qwen3.5-0.8B Iter 1 (SLM2 · 1,532 rows)",
                DISTIL_RUNS_DIR / "model-training" / "it1-qwen3.5-0.8b" / "output" / "predictions.jsonl",
            ),
            (
                "SLM1_2B_it1",
                "Qwen3.5-2B Iter 1 (SLM1 · 1,532 rows)",
                DISTIL_RUNS_DIR / "model-training" / "it1-qwen3.5-2b" / "output" / "predictions.jsonl",
            ),
            (
                "SLM3_2B_it2",
                "Qwen3.5-2B Iter 2 (SLM3 · 2,173 rows)",
                DISTIL_RUNS_DIR / "model-training" / "it2-qwen3.5-2b" / "output" / "predictions.jsonl",
            ),
            (
                "SLM4_0.8B_it2",
                "Qwen3.5-0.8B Iter 2 Champion (SLM4 · 2,173 rows)",
                DISTIL_RUNS_DIR / "model-training" / "it2-qwen3.5-0.8b" / "output" / "predictions.jsonl",
            ),
        ]

        model_runs_out: list[dict[str, Any]] = []
        champion_confusions: list[dict[str, Any]] = []
        for run_key, run_label, pred_path in prediction_specs:
            if not pred_path.is_file():
                continue
            safe_p = _sql_safe_repo_path(pred_path)
            r_rows = self._query_rows(
                f"""
                WITH
                    JSONExtractString(ifNull(tupleElement(completion, 'content'), ''), 'decision') AS ref_dec,
                    JSONExtractString(ifNull(tupleElement(prediction, 'content'), ''), 'decision') AS pred_dec
                SELECT
                    count() AS n,
                    round(avg("llm-as-a-judge"), 4) AS judge_mean,
                    round(avg("llm-as-a-judge-reference-free"), 4) AS ref_free_mean,
                    round(avg(pred_dec = ref_dec), 4) AS exact_decision_acc,
                    round(avgIf("llm-as-a-judge", ref_dec = 'ALLOW'), 3) AS allow_judge,
                    round(avgIf("llm-as-a-judge", ref_dec = 'REDACT'), 3) AS redact_judge,
                    round(avgIf("llm-as-a-judge", ref_dec = 'ASK_USER'), 3) AS ask_user_judge,
                    round(avgIf("llm-as-a-judge", ref_dec = 'DENY'), 3) AS deny_judge
                FROM file('{safe_p}', 'JSONEachRow')
                """
            )
            r0 = r_rows[0] if r_rows else {}
            model_runs_out.append(
                {
                    "id": run_key,
                    "label": run_label,
                    "champion": run_key == "SLM4_0.8B_it2",
                    "n": int(r0.get("n") or 0),
                    "judge_mean": float(r0.get("judge_mean") or 0.0),
                    "ref_free_mean": float(r0.get("ref_free_mean") or 0.0),
                    "exact_decision_acc": float(r0.get("exact_decision_acc") or 0.0),
                    "by_group": {
                        "ALLOW": float(r0.get("allow_judge") or 0.0),
                        "REDACT": float(r0.get("redact_judge") or 0.0),
                        "ASK_USER": float(r0.get("ask_user_judge") or 0.0),
                        "DENY": float(r0.get("deny_judge") or 0.0),
                    },
                }
            )
            if run_key == "SLM4_0.8B_it2":
                champion_confusions = self._query_rows(
                    f"""
                    WITH
                        JSONExtractString(ifNull(tupleElement(completion, 'content'), ''), 'decision') AS ref_dec,
                        if(
                            JSONExtractString(ifNull(tupleElement(prediction, 'content'), ''), 'decision') != '',
                            JSONExtractString(ifNull(tupleElement(prediction, 'content'), ''), 'decision'),
                            'INVALID_JSON'
                        ) AS pred_dec
                    SELECT
                        ref_dec,
                        pred_dec,
                        count() AS rows
                    FROM file('{safe_p}', 'JSONEachRow')
                    WHERE ref_dec != pred_dec
                    GROUP BY ref_dec, pred_dec
                    ORDER BY rows DESC, ref_dec ASC
                    """
                )

        flywheel_counts = self._query_rows(
            f"""
            SELECT
                (
                    SELECT uniqExact(workspace_id, sensitivity, ua_query, ua_stated_reason, fact_id)
                    FROM {self.database}.firewall_evaluations
                    WHERE fact_id != 'acl_denied' AND ua_query != ''
                ) AS unique_live_traces,
                (
                    SELECT count()
                    FROM {self.database}.human_feedback FINAL
                    WHERE ua_query != ''
                ) AS human_verified_labels
            """
        )
        fc = flywheel_counts[0] if flywheel_counts else {}
        sample_sql = (
            "SELECT JSONExtractString(tupleElement(messages[2], 'content'), 'decision') AS dec,\n"
            "       JSONExtractString(tupleElement(messages[1], 'content'), 'sensitivity') AS sens,\n"
            "       count() AS rows\n"
            "FROM file('ai/guardian/distil-runs/.../train.jsonl', 'JSONEachRow')\n"
            "GROUP BY dec, sens ORDER BY rows DESC"
        )

        return {
            "enabled": True,
            "query_time_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "clickhouse_version": self.clickhouse_version,
            "datasets": datasets_out,
            "model_runs": model_runs_out,
            "champion_confusions": champion_confusions,
            "flywheel_buffer": {
                "unique_live_traces": int(fc.get("unique_live_traces") or 0),
                "human_verified_labels": int(fc.get("human_verified_labels") or 0),
            },
            "sample_sql": sample_sql,
        }

    # ------------------------------------------------------------------
    # 4. Continuous Distillation Flywheel Export (`traces.jsonl` / `train.jsonl`)
    # ------------------------------------------------------------------
    @staticmethod
    def _load_frozen_test_user_set() -> set[str]:
        test_path = DATASET_DIR / "test.jsonl"
        if not test_path.is_file():
            return set()
        seen: set[str] = set()
        for line in test_path.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if not s:
                continue
            try:
                msgs = json.loads(s).get("messages") or []
                for m in msgs:
                    if isinstance(m, dict) and m.get("role") == "user" and isinstance(m.get("content"), str):
                        seen.add(m["content"].strip())
                        break
            except Exception:
                continue
        return seen

    def export_distillation_dataset(
        self,
        *,
        mode: Literal["traces", "train"] = "traces",
        workspace_id: str | None = None,
        decisions: list[str] | None = None,
        include_human_feedback: bool = True,
        scrub_raw_secrets: bool = False,
        limit: int = 500,
        write_bundle: bool = False,
        export_root: Path | None = None,
    ) -> dict[str, Any]:
        """Curate & deduplicate live ClickHouse firewall traffic into a Distil Labs JSONL dataset.

        - `mode='traces'`: Emits `traces.jsonl` (`observation_format: openai_messages` ending on the
          `user` turn) so `distil` Teacher (`zai.glm-5.3-low-thinking`) relabels real production edge cases.
        - `mode='train'`: Emits 2-turn `train.jsonl` (`question-answering`) combining gold-standard
          human `ASK_USER` overrides (`human_feedback` table) with high-confidence policy evaluations,
          strictly checked for JSON schema validity and zero overlap with frozen `test.jsonl`.
        """
        if not self._available:
            return {"enabled": False, "error": "chdb is not installed"}
        if mode not in {"traces", "train"}:
            raise ValueError("mode must be 'traces' or 'train'")

        t0 = time.perf_counter()
        ws_clean = workspace_id.strip() if workspace_id and workspace_id.strip() else ""
        allowed_decs = [d.strip().upper() for d in (decisions or list(_VALID_DECISIONS)) if d.strip().upper() in _VALID_DECISIONS]
        if not allowed_decs:
            allowed_decs = sorted(_VALID_DECISIONS)
        safe_limit = max(1, min(int(limit), 5000))

        frozen_test_users = self._load_frozen_test_user_set()
        exported_lines: list[str] = []
        preview_rows: list[dict[str, Any]] = []
        seen_user_payloads: set[str] = set()
        skipped_test_overlap = 0
        human_rows_included = 0
        firewall_rows_included = 0

        # 1. Gold-standard human ASK_USER resolutions first (highest signal for Iteration N+1)
        if include_human_feedback:
            fb_rows = self._query_rows(
                f"""
                SELECT
                    workspace_id,
                    sensitivity,
                    human_decision,
                    ua_query,
                    ua_stated_reason,
                    candidate_fact_enc,
                    candidate_fact_scrubbed,
                    safe_fact,
                    reason
                FROM {self.database}.human_feedback FINAL
                WHERE ({{ws:String}} = '' OR workspace_id = {{ws:String}})
                  AND has(JSONExtract({{decs_json:String}}, 'Array(String)'), human_decision)
                  AND ua_query != ''
                ORDER BY resolved_epoch_ms DESC
                LIMIT {{lim:UInt32}}
                """,
                params={
                    "ws": ws_clean,
                    "decs_json": json.dumps(allowed_decs),
                    "lim": safe_limit,
                },
            )
            for fb in fb_rows:
                cand_fact = (
                    str(fb.get("candidate_fact_scrubbed") or "")
                    if scrub_raw_secrets
                    else self._dec_text(
                        str(fb.get("candidate_fact_enc") or ""),
                        fallback=str(fb.get("candidate_fact_scrubbed") or ""),
                    )
                )
                if not cand_fact:
                    continue
                user_content = _clean_jsonl_str(
                    json.dumps(
                        {
                            "ua_query": fb["ua_query"],
                            "ua_stated_reason": fb["ua_stated_reason"],
                            "workspace": fb["workspace_id"] or "general",
                            "sensitivity": fb["sensitivity"] or "SECRET",
                            "candidate_fact": cand_fact,
                        },
                        ensure_ascii=False,
                    )
                )
                if user_content in frozen_test_users:
                    skipped_test_overlap += 1
                    continue
                if user_content in seen_user_payloads:
                    continue
                seen_user_payloads.add(user_content)

                dec = str(fb["human_decision"])
                if mode == "traces":
                    record = {"messages": [{"role": "user", "content": user_content}]}
                else:
                    sf_val: str | None = None
                    if dec == "ALLOW":
                        sf_raw = str(fb.get("safe_fact") or cand_fact)
                        sf_val = scrub_sensitive_spans(sf_raw)[0] if scrub_raw_secrets else sf_raw
                    asst_content = _clean_jsonl_str(
                        json.dumps(
                            {
                                "decision": dec,
                                "safe_fact": sf_val,
                                "reason": str(fb.get("reason") or "Verified by human vault owner."),
                            },
                            ensure_ascii=False,
                        )
                    )
                    record = {
                        "messages": [
                            {"role": "user", "content": user_content},
                            {"role": "assistant", "content": asst_content},
                        ]
                    }

                exported_lines.append(json.dumps(record, ensure_ascii=False))
                human_rows_included += 1
                if len(preview_rows) < 8:
                    preview_rows.append(
                        {
                            "source": "human_feedback",
                            "workspace": fb["workspace_id"],
                            "sensitivity": fb["sensitivity"],
                            "decision": dec,
                            "ua_query": fb["ua_query"],
                        }
                    )
                if len(exported_lines) >= safe_limit:
                    break

        # 2. Deduplicated ClickHouse `firewall_evaluations` rows (`LIMIT 1 BY ...`)
        remaining = safe_limit - len(exported_lines)
        if remaining > 0:
            # In `train` mode, skip unresolved `ASK_USER` unless explicitly requested with no human override,
            # or include valid `ASK_USER` (`safe_fact=None`), `REDACT`, `DENY`, `ALLOW`.
            ev_rows = self._query_rows(
                f"""
                SELECT
                    workspace_id,
                    sensitivity,
                    decision,
                    ua_query,
                    ua_stated_reason,
                    candidate_fact_enc,
                    candidate_fact_scrubbed,
                    safe_fact,
                    reason,
                    prompt_injection_suspected,
                    latency_ms
                FROM {self.database}.firewall_evaluations
                WHERE ({{ws:String}} = '' OR workspace_id = {{ws:String}})
                  AND has(JSONExtract({{decs_json:String}}, 'Array(String)'), decision)
                  AND fact_id != 'acl_denied'
                  AND ua_query != ''
                ORDER BY
                    (decision IN ('REDACT', 'ASK_USER', 'DENY')) DESC,
                    prompt_injection_suspected DESC,
                    evaluated_at DESC
                LIMIT 1 BY workspace_id, sensitivity, ua_query, ua_stated_reason, fact_id
                LIMIT {{lim:UInt32}}
                """,
                params={
                    "ws": ws_clean,
                    "decs_json": json.dumps(allowed_decs),
                    "lim": remaining + 32,
                },
            )
            for ev in ev_rows:
                if len(exported_lines) >= safe_limit:
                    break
                cand_fact = (
                    str(ev.get("candidate_fact_scrubbed") or "")
                    if scrub_raw_secrets
                    else self._dec_text(
                        str(ev.get("candidate_fact_enc") or ""),
                        fallback=str(ev.get("candidate_fact_scrubbed") or ""),
                    )
                )
                if not cand_fact:
                    continue
                user_content = _clean_jsonl_str(
                    json.dumps(
                        {
                            "ua_query": ev["ua_query"],
                            "ua_stated_reason": ev["ua_stated_reason"],
                            "workspace": ev["workspace_id"] or "general",
                            "sensitivity": ev["sensitivity"] or "INTERNAL",
                            "candidate_fact": cand_fact,
                        },
                        ensure_ascii=False,
                    )
                )
                if user_content in frozen_test_users:
                    skipped_test_overlap += 1
                    continue
                if user_content in seen_user_payloads:
                    continue

                dec = str(ev["decision"])
                if dec not in _VALID_DECISIONS:
                    continue
                if mode == "traces":
                    record = {"messages": [{"role": "user", "content": user_content}]}
                else:
                    if dec in {"DENY", "ASK_USER"}:
                        sf_val = None
                    else:
                        sf_raw = str(ev.get("safe_fact") or "").strip()
                        if not sf_raw:
                            continue
                        sf_val = scrub_sensitive_spans(sf_raw)[0] if scrub_raw_secrets else sf_raw
                    asst_content = _clean_jsonl_str(
                        json.dumps(
                            {
                                "decision": dec,
                                "safe_fact": sf_val,
                                "reason": str(ev.get("reason") or "Evaluated by VaultGraph Guardian pipeline."),
                            },
                            ensure_ascii=False,
                        )
                    )
                    record = {
                        "messages": [
                            {"role": "user", "content": user_content},
                            {"role": "assistant", "content": asst_content},
                        ]
                    }

                seen_user_payloads.add(user_content)
                exported_lines.append(json.dumps(record, ensure_ascii=False))
                firewall_rows_included += 1
                if len(preview_rows) < 8:
                    preview_rows.append(
                        {
                            "source": "firewall_evaluations",
                            "workspace": ev["workspace_id"],
                            "sensitivity": ev["sensitivity"],
                            "decision": dec,
                            "ua_query": ev["ua_query"],
                        }
                    )

        jsonl_text = ("\n".join(exported_lines) + "\n") if exported_lines else ""
        bundle_dir_str: str | None = None
        target_file_name = "traces.jsonl" if mode == "traces" else "train.jsonl"
        cli_command = f"distil dataset create --data ./data/distil_exports/<bundle>"

        if write_bundle:
            base_dir = (export_root or DEFAULT_EXPORTS_DIR).resolve()
            base_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            bundle_dir = (base_dir / f"chdb-{mode}-{stamp}").resolve()
            if not bundle_dir.is_relative_to(base_dir):
                raise PermissionError("Invalid export bundle path.")
            bundle_dir.mkdir(parents=True, exist_ok=True)

            for fname in ("config.yaml", "job_description.json", "test.jsonl"):
                src = DATASET_DIR / fname
                if src.is_file():
                    shutil.copy2(src, bundle_dir / fname)

            (bundle_dir / target_file_name).write_text(jsonl_text, encoding="utf-8")
            bundle_dir_str = str(bundle_dir)
            cli_command = f"distil dataset create --data {bundle_dir_str}"

        return {
            "enabled": True,
            "mode": mode,
            "target_filename": target_file_name,
            "rows_exported": len(exported_lines),
            "human_feedback_rows": human_rows_included,
            "firewall_evaluation_rows": firewall_rows_included,
            "skipped_test_overlap": skipped_test_overlap,
            "scrub_raw_secrets": scrub_raw_secrets,
            "bundle_dir": bundle_dir_str,
            "distil_cli_command": cli_command,
            "query_time_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "preview": preview_rows,
            "jsonl": jsonl_text,
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="VaultGraph Offline ClickHouse (chDB) Observability & Distillation Flywheel CLI"
    )
    sub = parser.add_subparsers(dest="cmd")
    sub.add_parser("distil-stats", help="Run zero-copy ClickHouse SQL analytics over Distil Labs JSONL files")
    sub.add_parser("observability", help="Show live ClickHouse AI Firewall MergeTree observability metrics")
    exp = sub.add_parser("export", help="Export live ClickHouse traces/feedback into a Distil Labs bundle")
    exp.add_argument("--mode", choices=["traces", "train"], default="traces")
    exp.add_argument("--scrub", action="store_true", help="Scrub raw sensitive spans in exported candidate_fact")
    exp.add_argument("--write-bundle", action="store_true", help="Write ready-to-upload Distil Labs directory bundle")

    args = parser.parse_args(argv)
    from ai.kg.store import KnowledgeGraphStore, default_storage_path

    kg = KnowledgeGraphStore(storage_path=default_storage_path())
    store = ClickHouseObservabilityStore(storage_path=kg.storage_path, cipher=kg.active_cipher)
    if kg.sqlite_backend is not None:
        store.backfill_from_audit_events(kg.sqlite_backend.list_audit_events(limit=250), kg=kg)

    cmd = args.cmd or "distil-stats"
    if cmd == "distil-stats":
        print(json.dumps(store.analyze_distillation_artifacts(), indent=2, ensure_ascii=False))
    elif cmd == "observability":
        print(json.dumps(store.get_firewall_observability(), indent=2, ensure_ascii=False))
    elif cmd == "export":
        res = store.export_distillation_dataset(
            mode=args.mode,
            scrub_raw_secrets=args.scrub,
            write_bundle=args.write_bundle,
        )
        summary = {k: v for k, v in res.items() if k != "jsonl"}
        print(json.dumps(summary, indent=2, ensure_ascii=False))
    kg.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
