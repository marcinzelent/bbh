"""Offline document text parser, overlapping chunker, and entity/triple extractor."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

SUPPORTED_EXTENSIONS = {".txt", ".md", ".markdown", ".csv", ".json", ".log", ".yaml", ".yml", ".pdf"}

# Explicit triple syntax in notes/docs: `Subject -> RELATION -> Object`
_ARROW_TRIPLE_RE = re.compile(
    r"^\s*(?:[-*]\s*)?(?:\[Triple\]\s*)?([A-Za-z0-9][A-Za-z0-9 _./()-]{1,60}?)\s*->\s*([A-Za-z0-9_ -]{2,40}?)\s*->\s*(.+?)\s*$"
)
# Markdown / structured key-value lines: `**Payment Terms**: Net-30` or `Database Port: 5439`
_KV_LINE_RE = re.compile(
    r"^\s*(?:[-*]\s*)?\*{0,2}([A-Z][A-Za-z0-9 _/()-]{1,45}?)\*{0,2}\s*:\s*([^\n]{2,180})\s*$"
)
# Prose relation verbs: `<Subject> (is led by|uses|payable on|has salary of|...) <Object>`
_PROSE_REL_RE = re.compile(
    r"\b([A-Z][A-Za-z0-9&._-]*(?:\s+[A-Z0-9][A-Za-z0-9&._-]*){0,3})\s+"
    r"(is led by|uses|payable on|are payable on|has a base salary of|requires|connects to|rotates every|reported|scheduled for)\s+"
    r"([^.;\n]{3,120})"
)
# Named entity patterns (organizations, projects, people, services, identifiers)
_ORG_RE = re.compile(r"\b([A-Z][A-Za-z0-9&.-]+(?:\s+[A-Z][A-Za-z0-9&.-]+)*\s+(?:GmbH|Corp|Inc|LLC|AG|Ltd|Subscription))\b")
_PROJECT_RE = re.compile(r"\b((?:Project|Team|Workspace)\s+[A-Z][A-Za-z0-9_-]+)\b")
_SERVICE_RE = re.compile(r"\b([a-z][a-z0-9]+-(?:service|db|api|worker|cluster|gateway))\b")
_PERSON_RE = re.compile(
    r"\b((?:Dr\.|Prof\.|CFO|CEO|CTO|Principal Engineer|Senior Engineer)?\s*[A-Z][a-z]{2,}\s+[A-Z][a-z]{2,}(?:-[A-Z][a-z]{2,})?)\b"
)


@dataclass(slots=True)
class ExtractedNode:
    label: str
    entity_type: str


@dataclass(slots=True)
class ExtractedTriple:
    source: str
    source_type: str
    relation: str
    target: str
    target_type: str
    fact_text: str


def sanitize_filename(filename: str) -> str:
    """Strip any directory components to prevent path traversal."""
    clean = Path(filename).name.strip()
    if not clean or clean in {".", ".."}:
        raise ValueError("Invalid filename")
    return clean


def read_document_text(file_path: Path, allowed_root: Path | None = None) -> str:
    """Safely read text from local document formats inside `allowed_root` without network calls."""
    if allowed_root is None:
        raise PermissionError(
            "Vault root (`VAULTGRAPH_VAULT_ROOT`) is not configured; refusing unrestricted local file read."
        )
    resolved = file_path.resolve()
    root_resolved = allowed_root.resolve()
    if not resolved.is_relative_to(root_resolved):
        raise PermissionError(f"File path {resolved} is outside allowed vault root {root_resolved}")

    if not resolved.exists() or not resolved.is_file():
        raise FileNotFoundError(f"Document not found: {resolved}")

    suffix = resolved.suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        raise ValueError(f"Unsupported file extension: {suffix}")

    if suffix == ".pdf":
        from pypdf import PdfReader  # type: ignore[import-not-found]

        reader = PdfReader(str(resolved))
        return "\n\n".join((page.extract_text() or "") for page in reader.pages)

    raw = resolved.read_text(encoding="utf-8", errors="replace")
    if suffix == ".json":
        try:
            parsed = json.loads(raw)
            return json.dumps(parsed, indent=2, ensure_ascii=False)
        except json.JSONDecodeError:
            return raw
    return raw


def chunk_text(text: str, max_chars: int = 450, overlap_sentences: int = 1) -> list[str]:
    """Split text into clean, self-contained chunks along paragraph and sentence boundaries."""
    blocks = [b.strip() for b in re.split(r"\n\s*\n", text) if b.strip()]
    chunks: list[str] = []

    for block in blocks:
        if len(block) <= max_chars:
            chunks.append(block)
            continue

        sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", block) if s.strip()]
        current: list[str] = []
        current_len = 0
        for sent in sentences:
            if current and current_len + len(sent) + 1 > max_chars:
                chunks.append(" ".join(current))
                current = current[-overlap_sentences:] if overlap_sentences > 0 else []
                current_len = sum(len(s) for s in current) + max(0, len(current) - 1)
            current.append(sent)
            current_len += len(sent) + 1
        if current:
            chunks.append(" ".join(current))

    return chunks


def classify_entity(label: str) -> str:
    clean = label.strip()
    if _ORG_RE.fullmatch(clean):
        return "ORGANIZATION"
    if _PROJECT_RE.fullmatch(clean):
        return "PROJECT"
    if _SERVICE_RE.fullmatch(clean):
        return "SERVICE"
    if _PERSON_RE.fullmatch(clean):
        return "PERSON"
    if re.search(r"\b(?:EUR|USD|€|\$|Net-\d+|IBAN|DE\d{2})\b", clean):
        return "FINANCIAL_VALUE"
    if re.search(r"\b\d{4}-\d{2}-\d{2}\b", clean):
        return "DATE"
    return "CONCEPT"


def extract_nodes_and_triples(text: str, doc_title: str) -> tuple[list[ExtractedNode], list[ExtractedTriple]]:
    """Deterministically extract entities and Knowledge Graph triples from document text."""
    nodes_by_label: dict[str, ExtractedNode] = {}
    triples: list[ExtractedTriple] = []
    seen_triples: set[tuple[str, str, str]] = set()

    doc_subject = Path(doc_title).stem.replace("_", " ").replace("-", " ").strip().title() or "Document"

    def register_node(label: str, etype: str | None = None) -> str:
        norm = re.sub(r"\s+", " ", label).strip(" .,:;\"'")
        if len(norm) > 90:
            norm = norm[:87] + "..."
        resolved_type = etype or classify_entity(norm)
        if norm and norm not in nodes_by_label:
            nodes_by_label[norm] = ExtractedNode(label=norm, entity_type=resolved_type)
        return norm

    def add_triple(src: str, rel: str, dst: str, evidence: str, src_type: str | None = None, dst_type: str | None = None) -> None:
        s_clean = register_node(src, src_type)
        d_clean = register_node(dst, dst_type)
        r_clean = re.sub(r"[^A-Z0-9_]+", "_", rel.strip().upper()).strip("_") or "RELATED_TO"
        if not s_clean or not d_clean or s_clean.lower() == d_clean.lower():
            return
        key = (s_clean.lower(), r_clean, d_clean.lower())
        if key not in seen_triples:
            seen_triples.add(key)
            triples.append(
                ExtractedTriple(
                    source=s_clean,
                    source_type=nodes_by_label[s_clean].entity_type,
                    relation=r_clean,
                    target=d_clean,
                    target_type=nodes_by_label[d_clean].entity_type,
                    fact_text=evidence.strip(),
                )
            )

    current_heading = doc_subject
    prose_lines: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            prose_lines.append("")
            continue

        if line.startswith("#"):
            heading = line.lstrip("#").strip()
            if heading:
                current_heading = heading
                register_node(current_heading, "TOPIC")
            continue

        arrow_match = _ARROW_TRIPLE_RE.match(line)
        if arrow_match:
            src, rel, dst = arrow_match.groups()
            add_triple(src, rel, dst, line)
            continue

        kv_match = _KV_LINE_RE.match(line)
        if kv_match:
            key_label, val_label = kv_match.groups()
            add_triple(current_heading, key_label, val_label, f"{current_heading} - {key_label}: {val_label}")
            continue

        prose_lines.append(line)

    # Prose relation extraction + entity co-occurrence per unstructured sentence
    prose_text = "\n".join(prose_lines)
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", prose_text) if len(s.strip()) >= 12]
    for sent in sentences:
        for prose_match in _PROSE_REL_RE.finditer(sent):
            src, verb, dst = prose_match.groups()
            add_triple(src, verb, dst, sent)

        sent_entities: list[tuple[str, str]] = []
        for regex, etype in (
            (_ORG_RE, "ORGANIZATION"),
            (_PROJECT_RE, "PROJECT"),
            (_SERVICE_RE, "SERVICE"),
            (_PERSON_RE, "PERSON"),
        ):
            for m in regex.finditer(sent):
                ent = m.group(1).strip()
                if len(ent) >= 3:
                    register_node(ent, etype)
                    sent_entities.append((ent, etype))

        # Connect co-occurring entities in the same sentence with provenance-rich evidence
        unique_ents: list[tuple[str, str]] = []
        seen_ent_names: set[str] = set()
        for ent, etype in sent_entities:
            if ent.lower() not in seen_ent_names:
                seen_ent_names.add(ent.lower())
                unique_ents.append((ent, etype))

        if len(unique_ents) >= 2:
            primary, p_type = unique_ents[0]
            for secondary, s_type in unique_ents[1:4]:
                add_triple(primary, "ASSOCIATED_WITH", secondary, sent, p_type, s_type)
        elif len(unique_ents) == 1:
            only_ent, o_type = unique_ents[0]
            add_triple(current_heading, "MENTIONS", only_ent, sent, "TOPIC", o_type)

    return list(nodes_by_label.values()), triples
