"""Deterministic Gatekeeping Orchestrator (`ORC`).

Strictly enforces the execution order:
  Scope Filter -> Hybrid KG Retrieval -> Parallel Per-Fact Guardian Evaluation -> ASK_USER / Audit -> Sanitized Return
"""
from __future__ import annotations

import os
import threading
import time
import uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

import httpx

from ai.guardian.client import DecisionType, GuardianClient, GuardianInput, GuardianResult
from ai.kg.store import CandidateFact, KnowledgeGraphStore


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


class OrchestratorPipeline:
    def __init__(
        self,
        kg: KnowledgeGraphStore,
        guardian: GuardianClient | None = None,
        app_base_url: str | None = None,
        approval_ttl_seconds: float | None = None,
    ) -> None:
        self.kg = kg
        self.guardian = guardian or GuardianClient()
        self.app_base_url = (app_base_url or os.getenv("VAULTGRAPH_APP_BASE_URL", "")).rstrip("/")
        self.approval_ttl_seconds = (
            approval_ttl_seconds
            if approval_ttl_seconds is not None
            else float(os.getenv("VAULTGRAPH_APPROVAL_TTL_SECONDS", "300.0"))
        )
        self._lock = threading.RLock()
        self.audit_log: deque[dict] = deque(maxlen=250)
        self.pending_approvals: dict[str, PendingApproval] = {}
        # Single-use, time-bounded grants keyed by approval_id
        self._approved_grants: dict[str, ApprovalGrant] = {}
        self._http = httpx.Client(timeout=2.0)

    def close(self) -> None:
        self._http.close()

    def _purge_expired_unlocked(self, now: float | None = None) -> None:
        ts = time.time() if now is None else now
        for item in self.pending_approvals.values():
            if item.status == "PENDING" and ts >= item.expires_at:
                item.status = "EXPIRED"
        expired_grant_ids = [gid for gid, grant in self._approved_grants.items() if ts >= grant.expires_at]
        for gid in expired_grant_ids:
            del self._approved_grants[gid]

    def _consume_matching_grant(
        self,
        *,
        cand: CandidateFact,
        agent_client: str,
        query_norm: str,
        reason_norm: str,
    ) -> bool:
        with self._lock:
            self._purge_expired_unlocked()
            for gid, grant in list(self._approved_grants.items()):
                if (
                    grant.fact_id == cand.fact_id
                    and grant.agent_client == agent_client
                    and grant.workspace_id == cand.workspace_id
                    and grant.sensitivity == cand.sensitivity
                    and grant.query_norm == query_norm
                    and grant.reason_norm == reason_norm
                ):
                    del self._approved_grants[gid]
                    return True
        return False

    def query(
        self,
        query: str,
        stated_reason: str,
        workspace_id: str | None = None,
        top_k: int = 5,
        agent_client: str = "mcp-untrusted-agent",
    ) -> dict:
        request_id = f"req_{uuid.uuid4().hex[:8]}"
        now_dt = datetime.now(timezone.utc)
        timestamp = now_dt.isoformat()
        now_epoch = now_dt.timestamp()
        query_norm = query.strip().lower()
        reason_norm = stated_reason.strip().lower()

        candidates: list[CandidateFact] = self.kg.retrieve(
            query=query,
            workspace_id=workspace_id,
            top_k=top_k,
        )

        # 1. Partition pre-approved candidates from candidates needing Guardian evaluation
        pre_approved_flags = [
            self._consume_matching_grant(
                cand=cand,
                agent_client=agent_client,
                query_norm=query_norm,
                reason_norm=reason_norm,
            )
            for cand in candidates
        ]

        eval_indices = [idx for idx, flag in enumerate(pre_approved_flags) if not flag]
        guardian_results: dict[int, GuardianResult] = {}

        def _eval_one(idx: int) -> tuple[int, GuardianResult]:
            cand = candidates[idx]
            res = self.guardian.evaluate(
                GuardianInput(
                    ua_query=query,
                    ua_stated_reason=stated_reason,
                    workspace=cand.workspace_id,
                    sensitivity=cand.sensitivity,
                    candidate_fact=cand.fact_text,
                )
            )
            return idx, res

        # 2. Evaluate non-preapproved candidate facts in parallel (matches ARCHITECTURE.md Section 3.2)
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

        for idx, cand in enumerate(candidates):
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
                else:
                    approval_id = f"apr_{uuid.uuid4().hex}"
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
                        query=query,
                        stated_reason=stated_reason,
                        workspace_id=cand.workspace_id,
                        file_id=cand.file_id,
                        sensitivity=cand.sensitivity,
                        candidate_fact=cand.fact_text,
                    )
                    with self._lock:
                        self.pending_approvals[approval_id] = pending
                    pending_prompts.append(
                        {
                            "approval_id": approval_id,
                            "workspace_id": cand.workspace_id,
                            "sensitivity": cand.sensitivity,
                            "expires_at": expires_iso,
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
                )
            )

        audit_event = {
            "request_id": request_id,
            "timestamp": timestamp,
            "agent_client": agent_client,
            "query": query,
            "stated_reason": stated_reason,
            "workspace_id": workspace_id,
            "results": [asdict(ev) for ev in evaluations],
        }
        with self._lock:
            self.audit_log.appendleft(audit_event)
        self._push_audit_webhook(audit_event)

        return {
            "request_id": request_id,
            "answer_facts": answer_facts,
            "pending_approvals": pending_prompts,
            "evaluations": [asdict(ev) for ev in evaluations],
        }

    def resolve_approval(self, approval_id: str, approve: bool) -> dict:
        now = time.time()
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
            if approve:
                self._approved_grants[approval_id] = ApprovalGrant(
                    approval_id=approval_id,
                    fact_id=item.fact_id,
                    agent_client=item.agent_client,
                    workspace_id=item.workspace_id,
                    sensitivity=item.sensitivity,
                    query_norm=item.query.strip().lower(),
                    reason_norm=item.stated_reason.strip().lower(),
                    expires_at=now + self.approval_ttl_seconds,
                )
            return asdict(item)

    def get_recent_audit_events(self, limit: int = 50) -> list[dict]:
        with self._lock:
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
                    "query": query,
                    "stated_reason": stated_reason,
                    "workspace_id": cand.workspace_id,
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
