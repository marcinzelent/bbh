"""Deterministic Gatekeeping Orchestrator (`ORC`).

Strictly enforces the execution order:
  User ACL & Customer/Case Scope Filter -> Hybrid KG Retrieval (skipping VAULT_ONLY)
  -> Parallel Per-Fact Guardian + Sandbox Policy Evaluation -> ASK_USER / Persisted Audit -> Sanitized Return
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

import httpx

from ai.analytics.clickhouse_store import ClickHouseObservabilityStore
from ai.guardian.anonymizer import SessionPseudonymizer
from ai.guardian.client import (
    DecisionType,
    GuardianClient,
    GuardianInput,
    GuardianResult,
    find_sensitive_spans,
    scrub_sensitive_spans,
)
from ai.kg.store import CandidateFact, KnowledgeGraphStore, UserRecord, _norm_scope_id
from ai.storage.sqlite_store import SQLiteVaultBackend

SharingThresholdType = Literal["low", "medium", "high"]

DEFAULT_MAX_PENDING_APPROVALS = 500
MAX_REDEMPTION_TOKENS_PER_QUERY = 32


def _hash_redemption_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass(slots=True)
class FactEvaluation:
    fact_id: str
    edge_id: str | None
    node_ids: list[str]
    file_id: str
    workspace_id: str
    sensitivity: str
    decision: DecisionType
    safe_fact: str | None
    reason: str
    latency_ms: float
    model_used: str
    approval_id: str | None = None
    customer_id: str | None = None
    case_id: str | None = None


@dataclass(slots=True)
class PendingApproval:
    approval_id: str
    request_id: str
    fact_id: str
    created_at: str
    expires_at: float
    expires_at_iso: str
    agent_client: str
    query: str
    stated_reason: str
    workspace_id: str
    file_id: str
    sensitivity: str
    candidate_fact: str
    status: Literal["PENDING", "APPROVED", "DENIED", "EXPIRED"] = "PENDING"
    user_id: str | None = None
    customer_id: str | None = None
    case_id: str | None = None
    # SHA-256 of the one-time redemption token returned only to the requesting caller
    redemption_hash: str | None = None


@dataclass(slots=True)
class ApprovalGrant:
    approval_id: str
    fact_id: str
    agent_client: str
    workspace_id: str
    sensitivity: str
    query_norm: str
    reason_norm: str
    expires_at: float
    user_id: str | None = None
    customer_id: str | None = None
    case_id: str | None = None
    redemption_hash: str | None = None


class OrchestratorPipeline:
    def __init__(
        self,
        kg: KnowledgeGraphStore,
        guardian: GuardianClient | None = None,
        app_base_url: str | None = None,
        approval_ttl_seconds: float | None = None,
        sqlite_backend: SQLiteVaultBackend | None = None,
        clickhouse_store: ClickHouseObservabilityStore | None = None,
    ) -> None:
        self.kg = kg
        self.sqlite_backend = sqlite_backend if sqlite_backend is not None else kg.sqlite_backend
        self.clickhouse = clickhouse_store or ClickHouseObservabilityStore(
            storage_path=kg.storage_path,
            cipher=kg.active_cipher,
        )
        self.pseudonymizer = SessionPseudonymizer(sqlite_backend=self.sqlite_backend)
        self.guardian = guardian or GuardianClient(pseudonymizer=self.pseudonymizer)
        # Share the persisted pseudonymizer with the Guardian client unless explicitly overridden
        if self.sqlite_backend is not None and self.guardian.pseudonymizer._sqlite is None:
            self.guardian.pseudonymizer = self.pseudonymizer

        self.app_base_url = (app_base_url or os.getenv("VAULTGRAPH_APP_BASE_URL", "")).rstrip("/")
        self.approval_ttl_seconds = (
            approval_ttl_seconds
            if approval_ttl_seconds is not None
            else float(os.getenv("VAULTGRAPH_APPROVAL_TTL_SECONDS", "300.0"))
        )
        self.max_pending_approvals = int(
            os.getenv("VAULTGRAPH_MAX_PENDING_APPROVALS", str(DEFAULT_MAX_PENDING_APPROVALS))
        )
        self._lock = threading.RLock()
        self.audit_log: deque[dict] = deque(maxlen=250)
        self.pending_approvals: dict[str, PendingApproval] = {}
        # Single-use, time-bounded grants keyed by approval_id
        self._approved_grants: dict[str, ApprovalGrant] = {}
        self.sharing_threshold: SharingThresholdType = "medium"
        self.agent_access_check: Callable[[str], tuple[bool, str | None]] | None = None
        self._http = httpx.Client(timeout=2.0)

        if self.sqlite_backend is not None:
            self._load_persisted_state()

    def _load_persisted_state(self) -> None:
        if self.sqlite_backend is None:
            return
        with self._lock:
            for ev in reversed(self.sqlite_backend.list_audit_events(limit=250)):
                self.audit_log.appendleft(ev)
            for apr in self.sqlite_backend.load_approval_requests():
                self.pending_approvals[apr["approval_id"]] = PendingApproval(**apr)
            for gr in self.sqlite_backend.load_approval_grants():
                self._approved_grants[gr["approval_id"]] = ApprovalGrant(**gr)
            self._purge_expired_unlocked()
            self.clickhouse.backfill_from_audit_events(list(self.audit_log), kg=self.kg)

    def close(self) -> None:
        self._http.close()

    def clear_runtime_state(self) -> None:
        with self._lock:
            self.audit_log.clear()
            self.pending_approvals.clear()
            self._approved_grants.clear()
            self.pseudonymizer.clear()
            if self.sqlite_backend is not None:
                self.sqlite_backend.clear_audit_and_approvals()
            self.clickhouse.clear()

    def _purge_expired_unlocked(self, now: float | None = None) -> None:
        ts = time.time() if now is None else now
        now_iso = datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()
        retention = max(self.approval_ttl_seconds, 0.0)
        for apr_id, item in list(self.pending_approvals.items()):
            if item.status == "PENDING" and ts >= item.expires_at:
                item.status = "EXPIRED"
                if self.sqlite_backend is not None:
                    self.sqlite_backend.update_approval_status(item.approval_id, "EXPIRED", resolved_at=now_iso)
            # Terminal records are kept one retention window (so late resolves get a clear 409), then dropped
            if item.status != "PENDING" and ts >= item.expires_at + retention:
                del self.pending_approvals[apr_id]
                if self.sqlite_backend is not None:
                    self.sqlite_backend.delete_approval_request(apr_id)
        expired_grant_ids = [gid for gid, grant in self._approved_grants.items() if ts >= grant.expires_at]
        for gid in expired_grant_ids:
            del self._approved_grants[gid]
            if self.sqlite_backend is not None:
                self.sqlite_backend.delete_approval_grant(gid)

    def _consume_matching_grant(
        self,
        *,
        cand: CandidateFact,
        agent_client: str,
        user_id: str | None,
        customer_id: str | None,
        case_id: str | None,
        query_norm: str,
        reason_norm: str,
        redemption_hashes: frozenset[str],
        require_redemption_token: bool,
    ) -> bool:
        with self._lock:
            self._purge_expired_unlocked()
            for gid, grant in list(self._approved_grants.items()):
                # Unauthenticated callers can only redeem grants with the capability issued to the requester
                if require_redemption_token and not (
                    grant.redemption_hash
                    and any(hmac.compare_digest(grant.redemption_hash, h) for h in redemption_hashes)
                ):
                    continue
                if (
                    grant.fact_id == cand.fact_id
                    and grant.agent_client == agent_client
                    and grant.user_id == user_id
                    and grant.workspace_id == cand.workspace_id
                    and _norm_scope_id(grant.customer_id) == _norm_scope_id(customer_id or cand.customer_id)
                    and _norm_scope_id(grant.case_id) == _norm_scope_id(case_id or cand.case_id)
                    and grant.sensitivity == cand.sensitivity
                    and grant.query_norm == query_norm
                    and grant.reason_norm == reason_norm
                ):
                    del self._approved_grants[gid]
                    if self.sqlite_backend is not None:
                        self.sqlite_backend.delete_approval_grant(gid)
                    return True
        return False

    def query(
        self,
        query: str,
        stated_reason: str,
        workspace_id: str | None = None,
        top_k: int = 5,
        agent_client: str = "mcp-untrusted-agent",
        *,
        customer_id: str | None = None,
        case_id: str | None = None,
        session_id: str | None = None,
        user: UserRecord | None = None,
        redemption_tokens: Sequence[str] = (),
        require_redemption_token: bool = False,
        agent_verified: bool = True,
    ) -> dict:
        """Run the gated retrieval pipeline.

        `require_redemption_token` must be set for callers without an authenticated identity: approved
        grants are then redeemable only with the `redemption_token` returned to the original requester.
        `agent_verified=False` marks `agent_client` as a caller-supplied, unverified claim in the audit trail.
        """
        request_id = f"req_{uuid.uuid4().hex[:8]}"
        redemption_hashes = frozenset(
            _hash_redemption_token(t)
            for t in list(redemption_tokens)[:MAX_REDEMPTION_TOKENS_PER_QUERY]
            if isinstance(t, str) and t
        )
        now_dt = datetime.now(timezone.utc)
        timestamp = now_dt.isoformat()
        now_epoch = now_dt.timestamp()
        query_norm = query.strip().lower()
        reason_norm = stated_reason.strip().lower()

        clean_customer = customer_id.strip() if customer_id and customer_id.strip() else None
        clean_case = case_id.strip() if case_id and case_id.strip() else None
        effective_user_id = user.user_id if user is not None else None
        effective_session_id = (
            session_id.strip()
            if session_id and session_id.strip()
            else f"{effective_user_id or agent_client}:{workspace_id or 'global'}"
        )

        # Pre-retrieval MCP client access check (e.g., paused connector in Context Control)
        if self.agent_access_check is not None:
            agent_allowed, agent_reason = self.agent_access_check(agent_client)
            if not agent_allowed:
                return self._record_empty_or_denied_audit(
                    request_id=request_id,
                    timestamp=timestamp,
                    agent_client=agent_client,
                    user_id=effective_user_id,
                    session_id=effective_session_id,
                    query=query,
                    stated_reason=stated_reason,
                    workspace_id=workspace_id,
                    customer_id=clean_customer,
                    case_id=clean_case,
                    access_denied_reason=agent_reason or f"MCP client '{agent_client}' is paused.",
                    agent_verified=agent_verified,
                )

        # Pre-retrieval user sandbox / customer authorization check
        if user is not None:
            if workspace_id is not None and not user.can_access_workspace(workspace_id):
                return self._record_empty_or_denied_audit(
                    request_id=request_id,
                    timestamp=timestamp,
                    agent_client=agent_client,
                    user_id=effective_user_id,
                    session_id=effective_session_id,
                    query=query,
                    stated_reason=stated_reason,
                    workspace_id=workspace_id,
                    customer_id=clean_customer,
                    case_id=clean_case,
                    access_denied_reason=f"User '{user.user_id}' is not authorized to access sandbox '{workspace_id}'.",
                    agent_verified=agent_verified,
                )
            if clean_customer is not None and not user.can_access_customer(clean_customer):
                return self._record_empty_or_denied_audit(
                    request_id=request_id,
                    timestamp=timestamp,
                    agent_client=agent_client,
                    user_id=effective_user_id,
                    session_id=effective_session_id,
                    query=query,
                    stated_reason=stated_reason,
                    workspace_id=workspace_id,
                    customer_id=clean_customer,
                    case_id=clean_case,
                    access_denied_reason=f"User '{user.user_id}' is not authorized to access customer '{clean_customer}'.",
                    agent_verified=agent_verified,
                )

        candidates: list[CandidateFact] = self.kg.retrieve(
            query=query,
            workspace_id=workspace_id,
            top_k=top_k,
            customer_id=clean_customer,
            case_id=clean_case,
            user=user,
        )

        # 1. Partition pre-approved candidates from candidates needing Guardian evaluation
        pre_approved_flags = [
            self._consume_matching_grant(
                cand=cand,
                agent_client=agent_client,
                user_id=effective_user_id,
                customer_id=clean_customer,
                case_id=clean_case,
                query_norm=query_norm,
                reason_norm=reason_norm,
                redemption_hashes=redemption_hashes,
                require_redemption_token=require_redemption_token,
            )
            for cand in candidates
        ]

        eval_indices = [idx for idx, flag in enumerate(pre_approved_flags) if not flag]
        guardian_results: dict[int, GuardianResult] = {}

        def _eval_one(idx: int) -> tuple[int, GuardianResult]:
            cand = candidates[idx]
            ws_rec = self.kg.workspaces.get(cand.workspace_id)
            p_mode = ws_rec.privacy_mode if ws_rec is not None else "standard"
            r_cats = tuple(ws_rec.redact_categories) if ws_rec is not None else ()
            u_pseudo = bool(ws_rec.use_pseudonyms) if ws_rec is not None else False
            known_persons, known_companies = self.kg.get_known_entities_for_file(cand.file_id)

            res = self.guardian.evaluate(
                GuardianInput(
                    ua_query=query,
                    ua_stated_reason=stated_reason,
                    workspace=cand.workspace_id,
                    sensitivity=cand.sensitivity,
                    candidate_fact=cand.fact_text,
                    privacy_mode=p_mode,
                    redact_categories=r_cats,
                    use_pseudonyms=u_pseudo,
                    session_id=effective_session_id,
                    known_persons=known_persons,
                    known_companies=known_companies,
                )
            )
            if self.sharing_threshold == "low" and cand.sensitivity != "PUBLIC" and res.decision in {"ALLOW", "REDACT"}:
                res = GuardianResult(
                    decision="ASK_USER",
                    safe_fact=None,
                    reason=(
                        f"Automatic sharing policy is set to Low; {cand.sensitivity} section requires manual approval."
                    ),
                    latency_ms=res.latency_ms,
                    model_used=res.model_used,
                )
            elif (
                self.sharing_threshold == "high"
                and cand.sensitivity in {"INTERNAL", "CONFIDENTIAL"}
                and res.decision == "ASK_USER"
                and not find_sensitive_spans(
                    cand.fact_text,
                    labels_filter={"API_KEY", "CONN_URI", "PASSWORD", "SSN_TAX"},
                )
            ):
                scrubbed, matched = scrub_sensitive_spans(cand.fact_text)
                res = GuardianResult(
                    decision="REDACT" if matched else "ALLOW",
                    safe_fact=scrubbed if matched else cand.fact_text,
                    reason=(
                        f"Shared under High automatic sharing policy with {', '.join(matched)} redacted."
                        if matched
                        else "Shared automatically under High sharing policy."
                    ),
                    latency_ms=res.latency_ms,
                    model_used=res.model_used,
                )
            return idx, res

        # 2. Evaluate non-preapproved candidate facts in parallel
        if len(eval_indices) == 1:
            idx0, res0 = _eval_one(eval_indices[0])
            guardian_results[idx0] = res0
        elif len(eval_indices) > 1:
            with ThreadPoolExecutor(max_workers=min(len(eval_indices), 8)) as pool:
                for idx, res in pool.map(lambda i: _eval_one(i), eval_indices):
                    guardian_results[idx] = res

        # 3. If App Backend webhook is configured, resolve ASK_USER webhooks in parallel
        ask_indices = [idx for idx, res in guardian_results.items() if res.decision == "ASK_USER"]
        remote_decisions: dict[int, Literal["APPROVED", "DENIED", "DEFERRED"]] = {}
        if self.app_base_url and ask_indices:
            if len(ask_indices) == 1:
                i0 = ask_indices[0]
                remote_decisions[i0] = self._request_app_approval(
                    request_id=request_id,
                    agent_client=agent_client,
                    user_id=effective_user_id,
                    query=query,
                    stated_reason=stated_reason,
                    cand=candidates[i0],
                )
            else:
                with ThreadPoolExecutor(max_workers=min(len(ask_indices), 8)) as pool:
                    futures = {
                        idx: pool.submit(
                            self._request_app_approval,
                            request_id=request_id,
                            agent_client=agent_client,
                            user_id=effective_user_id,
                            query=query,
                            stated_reason=stated_reason,
                            cand=candidates[idx],
                        )
                        for idx in ask_indices
                    }
                    for idx, fut in futures.items():
                        remote_decisions[idx] = fut.result()

        answer_facts: list[str] = []
        pending_prompts: list[dict] = []
        evaluations: list[FactEvaluation] = []

        # Re-check file/workspace policy right before release: a revocation or sensitivity change that
        # landed while Guardian was evaluating must not let already-retrieved facts out.
        still_allowed = self.kg.resolve_allowed_files(
            workspace_id=workspace_id,
            customer_id=clean_customer,
            case_id=clean_case,
            user=user,
        )

        def _still_authorized(cand: CandidateFact) -> bool:
            frec = still_allowed.get(cand.file_id)
            return (
                frec is not None
                and frec.workspace_id == cand.workspace_id
                and frec.sensitivity == cand.sensitivity
            )

        for idx, cand in enumerate(candidates):
            if not _still_authorized(cand):
                evaluations.append(
                    FactEvaluation(
                        fact_id=cand.fact_id,
                        edge_id=cand.edge_id,
                        node_ids=cand.node_ids,
                        file_id=cand.file_id,
                        workspace_id=cand.workspace_id,
                        sensitivity=cand.sensitivity,
                        decision="DENY",
                        safe_fact=None,
                        reason="File or workspace policy changed during evaluation; withheld.",
                        latency_ms=0.0,
                        model_used="policy-revalidation",
                        customer_id=cand.customer_id,
                        case_id=cand.case_id,
                    )
                )
                continue
            if pre_approved_flags[idx]:
                self.kg.record_edge_decision(cand.edge_id, "ALLOW")
                answer_facts.append(cand.fact_text)
                evaluations.append(
                    FactEvaluation(
                        fact_id=cand.fact_id,
                        edge_id=cand.edge_id,
                        node_ids=cand.node_ids,
                        file_id=cand.file_id,
                        workspace_id=cand.workspace_id,
                        sensitivity=cand.sensitivity,
                        decision="ALLOW",
                        safe_fact=cand.fact_text,
                        reason="Explicitly approved once by vault owner in GUI.",
                        latency_ms=0.0,
                        model_used="user-approved",
                        customer_id=cand.customer_id,
                        case_id=cand.case_id,
                    )
                )
                continue

            g_res = guardian_results[idx]
            self.kg.record_edge_decision(cand.edge_id, g_res.decision)

            approval_id: str | None = None
            if g_res.decision in {"ALLOW", "REDACT"} and g_res.safe_fact:
                answer_facts.append(g_res.safe_fact)
            elif g_res.decision == "ASK_USER":
                remote_decision = remote_decisions.get(idx, "DEFERRED")
                if remote_decision == "APPROVED":
                    self.kg.record_edge_decision(cand.edge_id, "ALLOW")
                    answer_facts.append(cand.fact_text)
                    g_res.decision = "ALLOW"
                    g_res.safe_fact = cand.fact_text
                    g_res.reason = "Approved via live App Backend user confirmation."
                elif remote_decision == "DENIED":
                    self.kg.record_edge_decision(cand.edge_id, "DENY")
                    g_res.decision = "DENY"
                    g_res.safe_fact = None
                    g_res.reason = "Denied by vault owner in GUI."
                elif not self._has_pending_capacity():
                    self.kg.record_edge_decision(cand.edge_id, "DENY")
                    g_res.decision = "DENY"
                    g_res.safe_fact = None
                    g_res.reason = "Approval queue is full; request withheld. Resolve pending approvals and retry."
                else:
                    approval_id = f"apr_{uuid.uuid4().hex}"
                    redemption_token = secrets.token_urlsafe(32)
                    expires_epoch = now_epoch + self.approval_ttl_seconds
                    expires_iso = (now_dt + timedelta(seconds=self.approval_ttl_seconds)).isoformat()
                    pending = PendingApproval(
                        approval_id=approval_id,
                        request_id=request_id,
                        fact_id=cand.fact_id,
                        created_at=timestamp,
                        expires_at=expires_epoch,
                        expires_at_iso=expires_iso,
                        agent_client=agent_client,
                        user_id=effective_user_id,
                        query=query,
                        stated_reason=stated_reason,
                        workspace_id=cand.workspace_id,
                        customer_id=clean_customer or cand.customer_id,
                        case_id=clean_case or cand.case_id,
                        file_id=cand.file_id,
                        sensitivity=cand.sensitivity,
                        candidate_fact=cand.fact_text,
                        redemption_hash=_hash_redemption_token(redemption_token),
                    )
                    with self._lock:
                        self.pending_approvals[approval_id] = pending
                        if self.sqlite_backend is not None:
                            self.sqlite_backend.upsert_approval_request(asdict(pending))
                    pending_prompts.append(
                        {
                            "approval_id": approval_id,
                            "workspace_id": cand.workspace_id,
                            "sensitivity": cand.sensitivity,
                            "expires_at": expires_iso,
                            "redemption_token": redemption_token,
                            "message": "High-sensitivity fact requires user approval in VaultGraph GUI before disclosure.",
                        }
                    )

            evaluations.append(
                FactEvaluation(
                    fact_id=cand.fact_id,
                    edge_id=cand.edge_id,
                    node_ids=cand.node_ids,
                    file_id=cand.file_id,
                    workspace_id=cand.workspace_id,
                    sensitivity=cand.sensitivity,
                    decision=g_res.decision,
                    safe_fact=g_res.safe_fact,
                    reason=g_res.reason,
                    latency_ms=g_res.latency_ms,
                    model_used=g_res.model_used,
                    approval_id=approval_id,
                    customer_id=cand.customer_id,
                    case_id=cand.case_id,
                )
            )

        audit_event = {
            "request_id": request_id,
            "timestamp": timestamp,
            "agent_client": agent_client,
            "agent_verified": agent_verified,
            "user_id": effective_user_id,
            "session_id": effective_session_id,
            "query": query,
            "stated_reason": stated_reason,
            "workspace_id": workspace_id,
            "customer_id": clean_customer,
            "case_id": clean_case,
            "results": [asdict(ev) for ev in evaluations],
        }
        cand_facts_by_id = {c.fact_id: c.fact_text for c in candidates}
        with self._lock:
            self.audit_log.appendleft(audit_event)
            if self.sqlite_backend is not None:
                self.sqlite_backend.insert_audit_event(audit_event)
            self.clickhouse.record_audit_event(audit_event, candidate_facts_by_id=cand_facts_by_id)
        self._push_audit_webhook(audit_event)

        return {
            "request_id": request_id,
            "user_id": effective_user_id,
            "session_id": effective_session_id,
            "customer_id": clean_customer,
            "case_id": clean_case,
            "answer_facts": answer_facts,
            "pending_approvals": pending_prompts,
            "evaluations": [asdict(ev) for ev in evaluations],
        }

    def _record_empty_or_denied_audit(
        self,
        *,
        request_id: str,
        timestamp: str,
        agent_client: str,
        user_id: str | None,
        session_id: str,
        query: str,
        stated_reason: str,
        workspace_id: str | None,
        customer_id: str | None,
        case_id: str | None,
        access_denied_reason: str,
        agent_verified: bool = True,
    ) -> dict:
        denied_ev = FactEvaluation(
            fact_id="acl_denied",
            edge_id=None,
            node_ids=[],
            file_id="",
            workspace_id=workspace_id or "",
            sensitivity="RESTRICTED",
            decision="DENY",
            safe_fact=None,
            reason=access_denied_reason,
            latency_ms=0.0,
            model_used="user-acl",
            customer_id=customer_id,
            case_id=case_id,
        )
        audit_event = {
            "request_id": request_id,
            "timestamp": timestamp,
            "agent_client": agent_client,
            "agent_verified": agent_verified,
            "user_id": user_id,
            "session_id": session_id,
            "query": query,
            "stated_reason": stated_reason,
            "workspace_id": workspace_id,
            "customer_id": customer_id,
            "case_id": case_id,
            "results": [asdict(denied_ev)],
        }
        with self._lock:
            self.audit_log.appendleft(audit_event)
            if self.sqlite_backend is not None:
                self.sqlite_backend.insert_audit_event(audit_event)
            self.clickhouse.record_audit_event(audit_event)
        self._push_audit_webhook(audit_event)
        return {
            "request_id": request_id,
            "user_id": user_id,
            "session_id": session_id,
            "customer_id": customer_id,
            "case_id": case_id,
            "answer_facts": [],
            "pending_approvals": [],
            "evaluations": [asdict(denied_ev)],
        }

    def resolve_approval(self, approval_id: str, approve: bool) -> dict:
        now = time.time()
        now_iso = datetime.fromtimestamp(now, tz=timezone.utc).isoformat()
        with self._lock:
            self._purge_expired_unlocked(now)
            if approval_id not in self.pending_approvals:
                raise KeyError(f"Unknown approval_id: {approval_id}")
            item = self.pending_approvals[approval_id]
            if item.status == "EXPIRED":
                raise ValueError(f"Approval request has expired: {approval_id}")
            if item.status != "PENDING":
                raise ValueError(f"Approval request was already resolved ({item.status}): {approval_id}")

            item.status = "APPROVED" if approve else "DENIED"
            if self.sqlite_backend is not None:
                self.sqlite_backend.update_approval_status(approval_id, item.status, resolved_at=now_iso)
            if approve:
                grant = ApprovalGrant(
                    approval_id=approval_id,
                    fact_id=item.fact_id,
                    agent_client=item.agent_client,
                    user_id=item.user_id,
                    workspace_id=item.workspace_id,
                    customer_id=item.customer_id,
                    case_id=item.case_id,
                    sensitivity=item.sensitivity,
                    query_norm=item.query.strip().lower(),
                    reason_norm=item.stated_reason.strip().lower(),
                    expires_at=now + self.approval_ttl_seconds,
                    redemption_hash=item.redemption_hash,
                )
                self._approved_grants[approval_id] = grant
                if self.sqlite_backend is not None:
                    self.sqlite_backend.upsert_approval_grant(asdict(grant))
            resolved_dict = asdict(item)
            self.clickhouse.record_human_feedback(
                resolved_dict,
                approved=approve,
                resolved_at_iso=now_iso,
            )
            return resolved_dict

    def _has_pending_capacity(self) -> bool:
        with self._lock:
            self._purge_expired_unlocked()
            return len(self.pending_approvals) < self.max_pending_approvals

    def get_recent_audit_events(self, limit: int = 50) -> list[dict]:
        with self._lock:
            if self.sqlite_backend is not None:
                return self.sqlite_backend.list_audit_events(limit=limit)
            return list(self.audit_log)[:limit]

    def list_pending_approvals(self) -> list[dict]:
        with self._lock:
            self._purge_expired_unlocked()
            return [asdict(a) for a in self.pending_approvals.values() if a.status == "PENDING"]

    def _push_audit_webhook(self, event: dict) -> None:
        if not self.app_base_url:
            return
        try:
            self._http.post(f"{self.app_base_url}/app/audit-events", json=event, timeout=1.5)
        except httpx.HTTPError:
            pass

    def _request_app_approval(
        self,
        request_id: str,
        agent_client: str,
        user_id: str | None,
        query: str,
        stated_reason: str,
        cand: CandidateFact,
    ) -> Literal["APPROVED", "DENIED", "DEFERRED"]:
        if not self.app_base_url:
            return "DEFERRED"
        try:
            resp = self._http.post(
                f"{self.app_base_url}/app/approval-requests",
                json={
                    "request_id": request_id,
                    "agent_client": agent_client,
                    "user_id": user_id,
                    "query": query,
                    "stated_reason": stated_reason,
                    "workspace_id": cand.workspace_id,
                    "customer_id": cand.customer_id,
                    "case_id": cand.case_id,
                    "file_id": cand.file_id,
                    "sensitivity": cand.sensitivity,
                    "candidate_fact": cand.fact_text,
                },
                timeout=2.0,
            )
            if resp.status_code == 200:
                status = str(resp.json().get("status", "")).upper()
                if status in {"APPROVED", "ALLOW"}:
                    return "APPROVED"
                if status in {"DENIED", "DENY"}:
                    return "DENIED"
        except httpx.HTTPError:
            pass
        return "DEFERRED"
