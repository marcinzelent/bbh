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
import math
import re
import threading
import uuid
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Literal

import numpy as np

from ai.guardian.client import scrub_sensitive_spans
from ai.kg.embedder import LocalEmbedder
from ai.kg.extractor import chunk_text, extract_nodes_and_triples, read_document_text, sanitize_filename

_QUERY_STOPWORDS = frozenset(
    {
        "what", "when", "where", "which", "who", "whom", "whose", "why", "how",
        "the", "for", "and", "are", "was", "were", "with", "from", "into", "onto",
        "that", "this", "these", "those", "does", "did", "can", "will", "would",
        "about", "many", "much", "there", "their", "have", "has", "had", "is", "in",
        "on", "at", "to", "of", "by", "an", "as", "or", "be", "it",
    }
)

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

    @staticmethod
    def _tokenize_for_bm25(text: str) -> list[str]:
        # Normalize numbers with commas (`1,243` -> `1243`) and light English plurals (`ports` -> `port`)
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

    def retrieve(
        self,
        query: str,
        workspace_id: str | None = None,
        top_k: int = 5,
    ) -> list[CandidateFact]:
        """Hybrid BM25/IDF + dense vector + degree-damped subgraph retrieval over MCP-enabled files."""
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
            q_tok_list = self._tokenize_for_bm25(query)
            q_tokens = set(q_tok_list)

            allowed_edges = [e for e in self.edges.values() if e.file_id in allowed_files]
            allowed_chunks = [ch for ch in self.chunks.values() if ch.file_id in allowed_files]

            # Build corpus token statistics (edges + chunks) for IDF-weighted BM25 ranking
            edge_docs: list[tuple[EdgeRecord, str, str, list[str]]] = []
            node_degrees: Counter[str] = Counter()
            for e in allowed_edges:
                node_degrees[e.source] += 1
                node_degrees[e.target] += 1
                src_lbl = self.nodes[e.source].label if e.source in self.nodes else e.source
                dst_lbl = self.nodes[e.target].label if e.target in self.nodes else e.target
                toks = self._tokenize_for_bm25(f"{src_lbl} {e.relation} {dst_lbl} {e.fact_text}")
                edge_docs.append((e, src_lbl, dst_lbl, toks))

            chunk_docs: list[tuple[ChunkRecord, list[str]]] = [
                (ch, self._tokenize_for_bm25(ch.text)) for ch in allowed_chunks
            ]

            total_docs = len(edge_docs) + len(chunk_docs)
            if total_docs == 0:
                return []

            df: Counter[str] = Counter()
            total_len = 0
            for _, _, _, toks in edge_docs:
                total_len += len(toks)
                for t in set(toks):
                    df[t] += 1
            for _, toks in chunk_docs:
                total_len += len(toks)
                for t in set(toks):
                    df[t] += 1

            avgdl = max(1.0, total_len / total_docs)
            idf: dict[str, float] = {}
            for tok in q_tokens:
                n_q = df.get(tok, 0)
                # Smooth positive IDF so even small 2-doc corpora reward exact term matches
                idf[tok] = math.log(1.0 + (total_docs - n_q + 0.5) / (n_q + 0.5)) + 0.25
            total_q_idf = sum(idf.values()) or 1.0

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

            # 1. Seed entity nodes by whole-token IDF match, damped by node degree to prevent hub dominance
            node_match_strength: dict[str, float] = {}
            if q_tokens:
                for nid, node in self.nodes.items():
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

            edge_bm25 = [_bm25(toks) for _, _, _, toks in edge_docs]
            chunk_bm25 = [_bm25(toks) for _, toks in chunk_docs]
            max_bm25 = max(edge_bm25 + chunk_bm25, default=0.0)

            def _norm_bm25(raw_b: float) -> float:
                if raw_b <= 0.0 or max_bm25 <= 0.0:
                    return 0.0
                return 0.55 * (raw_b / max_bm25) + min(0.25, raw_b * 0.04)

            # Precompute file/workspace/title context tokens so document-identifying query terms
            # help select the right file globally while letting specific question terms rank facts inside it.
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
                top_sec = first_sec_by_file.get(fid, "")
                ctx_toks = set(self._tokenize_for_bm25(f"{stem_words} {ws_words} {top_sec}"))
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
                vec_score = max(0.0, float(np.dot(q_vec, np.asarray(e.vector, dtype=np.float32)))) if e.vector else 0.0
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
                    )
                )

            # 3. Score allowed chunks on the same BM25 + vector scale (catches prose, numbers, multi-sentence logic)
            ordered_covered = sorted(covered_texts, key=len, reverse=True)
            for idx, (ch, toks) in enumerate(chunk_docs):
                if self._is_chunk_wholly_covered(ch.text, ordered_covered):
                    continue

                frec = allowed_files[ch.file_id]
                vec_score = max(0.0, float(np.dot(q_vec, np.asarray(ch.vector, dtype=np.float32)))) if ch.vector else 0.0
                lex_score = _norm_bm25(chunk_bm25[idx])
                ctx_boost = _ctx_boost(ch.file_id, set(toks), chunk_bm25[idx], vec_score)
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
                    )
                )

            candidates.sort(key=lambda c: c.score, reverse=True)

            # 4. Deduplicate near-identical evidence texts (and coalesce same-file subsets) so top_k stays diverse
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
                # If `cand` is a multi-line chunk from the same file that wholly contains earlier single-line triples,
                # coalesce those subsets into `cand` so top_k slots are not wasted repeating identical lines.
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
