"""Anti-bleed local Knowledge Graph store and hybrid (subgraph + vector) retriever.

Key security invariant:
- Sensitivity and `mcp_enabled` live dynamically on `FileRecord` / `WorkspaceRecord`.
- Every `EdgeRecord` and `ChunkRecord` stores `file_id`.
- At query and graph-visualization time, edges and chunks are filtered through the *current*
  metadata of `file_id`, so moving a file into a `SECRET` or `mcp_enabled=False` sandbox takes
  effect immediately without rebuilding the graph, and shared entity names never leak edges
  across sandboxes.
"""
from __future__ import annotations

import json
import re
import threading
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Literal

import numpy as np

from ai.guardian.client import scrub_sensitive_spans
from ai.kg.embedder import LocalEmbedder
from ai.kg.extractor import chunk_text, extract_nodes_and_triples, read_document_text, sanitize_filename

SensitivityType = Literal["PUBLIC", "INTERNAL", "CONFIDENTIAL", "SECRET"]


@dataclass(slots=True)
class WorkspaceRecord:
    workspace_id: str
    description: str = ""
    default_sensitivity: SensitivityType = "INTERNAL"
    mcp_enabled: bool = True


@dataclass(slots=True)
class FileRecord:
    file_id: str
    filename: str
    workspace_id: str
    sensitivity: SensitivityType
    mcp_enabled: bool = True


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
class CandidateFact:
    fact_id: str
    fact_text: str
    file_id: str
    workspace_id: str
    sensitivity: SensitivityType
    edge_id: str | None
    node_ids: list[str]
    score: float


class KnowledgeGraphStore:
    def __init__(
        self,
        storage_path: Path | None = None,
        embedder: LocalEmbedder | None = None,
        allowed_vault_root: Path | None = None,
    ) -> None:
        self.storage_path = storage_path
        self.embedder = embedder or LocalEmbedder()
        self.allowed_vault_root = allowed_vault_root
        self._lock = threading.RLock()

        self.workspaces: dict[str, WorkspaceRecord] = {}
        self.files: dict[str, FileRecord] = {}
        self.nodes: dict[str, NodeRecord] = {}
        self._label_to_node_id: dict[str, str] = {}
        self.edges: dict[str, EdgeRecord] = {}
        self.chunks: dict[str, ChunkRecord] = {}

        if self.storage_path and self.storage_path.exists():
            self.load()

    def ensure_workspace(
        self,
        workspace_id: str,
        default_sensitivity: SensitivityType = "INTERNAL",
        mcp_enabled: bool = True,
        description: str = "",
    ) -> WorkspaceRecord:
        with self._lock:
            ws_id = workspace_id.strip()
            if ws_id not in self.workspaces:
                self.workspaces[ws_id] = WorkspaceRecord(
                    workspace_id=ws_id,
                    description=description or f"Workspace '{ws_id}'",
                    default_sensitivity=default_sensitivity,
                    mcp_enabled=mcp_enabled,
                )
            elif description:
                self.workspaces[ws_id].description = description
            return self.workspaces[ws_id]

    def set_workspace_policy(
        self,
        workspace_id: str,
        default_sensitivity: SensitivityType | None = None,
        mcp_enabled: bool | None = None,
        description: str | None = None,
    ) -> WorkspaceRecord:
        with self._lock:
            ws = self.ensure_workspace(workspace_id)
            if default_sensitivity is not None:
                ws.default_sensitivity = default_sensitivity
            if mcp_enabled is not None:
                ws.mcp_enabled = mcp_enabled
            if description is not None:
                ws.description = description
            self.save()
            return ws

    def ingest_text(
        self,
        file_id: str,
        workspace_id: str,
        filename: str,
        text: str,
        sensitivity: SensitivityType = "INTERNAL",
        mcp_enabled: bool = True,
    ) -> dict[str, int | str]:
        safe_name = sanitize_filename(filename)
        with self._lock:
            # Re-indexing same file_id replaces its prior edges/chunks cleanly
            self._remove_file_artifacts_unlocked(file_id)
            self.ensure_workspace(workspace_id, default_sensitivity=sensitivity)
            self.files[file_id] = FileRecord(
                file_id=file_id,
                filename=safe_name,
                workspace_id=workspace_id,
                sensitivity=sensitivity,
                mcp_enabled=mcp_enabled,
            )

            raw_chunks = chunk_text(text)
            chunk_vecs = self.embedder.encode(raw_chunks) if raw_chunks else np.zeros((0, 384), dtype=np.float32)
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
                self.embedder.encode(triple_texts) if triple_texts else np.zeros((0, 384), dtype=np.float32)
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

            self.save()
            return {
                "status": "indexed",
                "file_id": file_id,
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
        sensitivity: SensitivityType = "INTERNAL",
        mcp_enabled: bool = True,
    ) -> dict[str, int | str]:
        text = read_document_text(file_path, allowed_root=self.allowed_vault_root)
        return self.ingest_text(
            file_id=file_id,
            workspace_id=workspace_id,
            filename=filename,
            text=text,
            sensitivity=sensitivity,
            mcp_enabled=mcp_enabled,
        )

    def update_file_metadata(
        self,
        file_id: str,
        workspace_id: str | None = None,
        sensitivity: SensitivityType | None = None,
        mcp_enabled: bool | None = None,
    ) -> FileRecord:
        with self._lock:
            if file_id not in self.files:
                raise KeyError(f"Unknown file_id: {file_id}")
            rec = self.files[file_id]
            if workspace_id is not None:
                self.ensure_workspace(workspace_id)
                rec.workspace_id = workspace_id
            if sensitivity is not None:
                rec.sensitivity = sensitivity
            if mcp_enabled is not None:
                rec.mcp_enabled = mcp_enabled
            self.save()
            return rec

    def delete_file(self, file_id: str) -> bool:
        with self._lock:
            if file_id not in self.files:
                return False
            self._remove_file_artifacts_unlocked(file_id)
            del self.files[file_id]
            self._prune_orphan_nodes_unlocked()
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

    def list_mcp_workspaces(self) -> list[dict[str, str]]:
        with self._lock:
            return [
                {
                    "workspace_id": ws.workspace_id,
                    "description": ws.description,
                    "default_sensitivity": ws.default_sensitivity,
                }
                for ws in self.workspaces.values()
                if ws.mcp_enabled
            ]

    def get_graph_view(
        self,
        workspace_id: str | None = None,
        *,
        include_disabled: bool = False,
        redact_sensitive: bool = False,
    ) -> dict[str, list[dict]]:
        """Export nodes and edges strictly scoped to `workspace_id` (zero cross-workspace bleed)."""
        with self._lock:
            visible_edges: list[dict] = []
            node_workspaces: dict[str, set[str]] = {}
            non_secret_nodes: set[str] = set()

            for edge in self.edges.values():
                f_rec = self.files.get(edge.file_id)
                if f_rec is None:
                    continue
                ws = self.workspaces.get(f_rec.workspace_id)
                ws_enabled = ws.mcp_enabled if ws is not None else True
                if not include_disabled and not (f_rec.mcp_enabled and ws_enabled):
                    continue
                if workspace_id is not None and f_rec.workspace_id != workspace_id:
                    continue

                if redact_sensitive:
                    if f_rec.sensitivity == "SECRET":
                        rendered_fact = "[REDACTED_SECRET]"
                    else:
                        rendered_fact, _ = scrub_sensitive_spans(edge.fact_text)
                else:
                    rendered_fact = edge.fact_text

                if f_rec.sensitivity != "SECRET":
                    non_secret_nodes.add(edge.source)
                    non_secret_nodes.add(edge.target)
                else:
                    # Source entity (subject) can stay readable if non-sensitive, target value of SECRET edge is masked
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
                        "sensitivity": f_rec.sensitivity,
                        "mcp_enabled": bool(f_rec.mcp_enabled and ws_enabled),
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

    def retrieve(
        self,
        query: str,
        workspace_id: str | None = None,
        top_k: int = 5,
    ) -> list[CandidateFact]:
        """Hybrid subgraph + dense vector retrieval strictly over MCP-enabled files/workspaces."""
        with self._lock:
            allowed_files: dict[str, FileRecord] = {}
            for fid, frec in self.files.items():
                ws = self.workspaces.get(frec.workspace_id)
                ws_enabled = ws.mcp_enabled if ws is not None else True
                if not (frec.mcp_enabled and ws_enabled):
                    continue
                if workspace_id is not None and frec.workspace_id != workspace_id:
                    continue
                allowed_files[fid] = frec

            if not allowed_files:
                return []

            q_vec = self.embedder.encode_one(query)
            q_lower = query.lower()
            q_tokens = {
                tok
                for tok in re.findall(r"[a-z0-9]{3,}", q_lower)
                if tok not in {"what", "when", "where", "which", "who", "how", "the", "for", "and", "are", "with"}
            }

            # 1. Seed entity nodes mentioned in the query
            matched_node_ids: set[str] = set()
            for nid, node in self.nodes.items():
                lbl_low = node.label.lower()
                if len(lbl_low) >= 3 and (
                    lbl_low in q_lower
                    or any(tok in lbl_low for tok in q_tokens if len(tok) >= 4)
                ):
                    matched_node_ids.add(nid)

            # 2. Score allowed edges (1-hop & 2-hop subgraph boost + vector cosine + token overlap)
            allowed_edges = [e for e in self.edges.values() if e.file_id in allowed_files]
            hop1_nodes: set[str] = set()
            for e in allowed_edges:
                if e.source in matched_node_ids or e.target in matched_node_ids:
                    hop1_nodes.add(e.source)
                    hop1_nodes.add(e.target)

            candidates: list[CandidateFact] = []
            covered_texts: set[str] = set()

            for e in allowed_edges:
                frec = allowed_files[e.file_id]
                src_lbl = self.nodes[e.source].label if e.source in self.nodes else e.source
                dst_lbl = self.nodes[e.target].label if e.target in self.nodes else e.target

                vec_score = float(np.dot(q_vec, np.asarray(e.vector, dtype=np.float32))) if e.vector else 0.0
                graph_boost = 0.0
                if e.source in matched_node_ids or e.target in matched_node_ids:
                    graph_boost = 0.35
                elif e.source in hop1_nodes or e.target in hop1_nodes:
                    graph_boost = 0.15

                e_tokens = set(re.findall(r"[a-z0-9]{3,}", f"{src_lbl} {e.relation} {dst_lbl} {e.fact_text}".lower()))
                lex_overlap = (len(q_tokens & e_tokens) / max(1, len(q_tokens))) * 0.25 if q_tokens else 0.0
                total_score = vec_score + graph_boost + lex_overlap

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
                    )
                )

            # 3. Vector + lexical fallback over allowed chunks (catches facts without extracted triples)
            ordered_covered = sorted(covered_texts, key=len, reverse=True)
            for ch in self.chunks.values():
                if ch.file_id not in allowed_files:
                    continue
                if self._is_chunk_wholly_covered(ch.text, ordered_covered):
                    continue
                norm_ch = re.sub(r"\s+", " ", ch.text.strip().lower())

                frec = allowed_files[ch.file_id]
                vec_score = float(np.dot(q_vec, np.asarray(ch.vector, dtype=np.float32))) if ch.vector else 0.0
                c_tokens = set(re.findall(r"[a-z0-9]{3,}", norm_ch))
                lex_overlap = (len(q_tokens & c_tokens) / max(1, len(q_tokens))) * 0.25 if q_tokens else 0.0
                total_score = vec_score + lex_overlap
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
                    )
                )

            candidates.sort(key=lambda c: c.score, reverse=True)
            return candidates[:top_k]

    @staticmethod
    def _is_chunk_wholly_covered(ch_text: str, ordered_covered: list[str]) -> bool:
        """Skip a chunk only if all non-heading prose in it was already captured by extracted edges."""
        non_heading_lines = [
            ln.strip() for ln in ch_text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")
        ]
        body = re.sub(r"\s+", " ", " ".join(non_heading_lines)).strip().lower()
        if not body:
            return True
        if any(body in cov for cov in ordered_covered):
            return True
        remainder = body
        for cov in ordered_covered:
            if cov and cov in remainder:
                remainder = remainder.replace(cov, " ")
        return len(re.sub(r"[^a-z0-9]+", "", remainder)) < 12

    def save(self) -> None:
        if not self.storage_path:
            return
        with self._lock:
            self.storage_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "workspaces": {k: asdict(v) for k, v in self.workspaces.items()},
                "files": {k: asdict(v) for k, v in self.files.items()},
                "nodes": {k: asdict(v) for k, v in self.nodes.items()},
                "edges": {k: asdict(v) for k, v in self.edges.items()},
                "chunks": {k: asdict(v) for k, v in self.chunks.items()},
            }
            tmp_path = self.storage_path.with_suffix(".tmp")
            tmp_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            tmp_path.replace(self.storage_path)

    def load(self) -> None:
        if not self.storage_path or not self.storage_path.exists():
            return
        with self._lock:
            data = json.loads(self.storage_path.read_text(encoding="utf-8"))
            self.workspaces = {k: WorkspaceRecord(**v) for k, v in data.get("workspaces", {}).items()}
            self.files = {k: FileRecord(**v) for k, v in data.get("files", {}).items()}
            self.nodes = {k: NodeRecord(**v) for k, v in data.get("nodes", {}).items()}
            self._label_to_node_id = {n.label.lower(): n.id for n in self.nodes.values()}
            self.edges = {k: EdgeRecord(**v) for k, v in data.get("edges", {}).items()}
            self.chunks = {k: ChunkRecord(**v) for k, v in data.get("chunks", {}).items()}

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
