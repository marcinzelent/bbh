"""Offline document text parser, layout/table normalizer, chunker, and entity/triple extractor."""
from __future__ import annotations

import csv
import email
import email.policy
import html
import io
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import IO

try:
    from defusedxml import ElementTree as ET  # type: ignore[import-untyped]
except ImportError:  # pragma: no cover
    from xml.etree import ElementTree as ET  # nosec B405

SUPPORTED_EXTENSIONS = {
    ".txt",
    ".md",
    ".markdown",
    ".csv",
    ".json",
    ".log",
    ".yaml",
    ".yml",
    ".pdf",
    ".docx",
    ".pptx",
    ".xlsx",
    ".eml",
}
_WORD_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_DRAWING_NS = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_PRESENTATION_NS = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
_SPREADSHEET_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_REL_DOC_NS = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_PKG_REL_NS = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_MAX_DOCX_XML_BYTES = 25 * 1024 * 1024
_MAX_DOCUMENT_BYTES = 50 * 1024 * 1024

# Explicit triple syntax in notes/docs: `Subject -> RELATION -> Object`
_ARROW_TRIPLE_RE = re.compile(
    r"^\s*(?:[-*]\s*)?(?:\[Triple\]\s*)?([A-Za-z0-9][A-Za-z0-9 _./()-]{1,70}?)\s*->\s*([A-Za-z0-9_ -]{2,45}?)\s*->\s*(.+?)\s*$"
)
# Numbered section headings in reports/PDFs: `1. Executive Summary...` or `7.2 CAPEX & OPEX Projections`
_SECTION_HEADING_RE = re.compile(
    r"^\s*(\d+(?:\.\d+)+|\d+\.)\s+([A-Z][A-Za-z0-9 &/,()'-]{3,90}?)\s*$"
)
# Markdown / structured key-value or bullet definition lines:
# `- **Payment Terms**: Net-30`, `Total CAPEX: ... — €150,000`, `The "Waterfall" Logic: During off-peak...`
_KV_LINE_RE = re.compile(
    r"^\s*(?:[-*]\s*)?(?:\d+\.\s*)?\*{0,2}([A-Z0-9][A-Za-z0-9 _/()\"'&-]{1,58}?)\*{0,2}\s*:\s*([^\n]{2,460})\s*$"
)
# Prose relation verbs
_PROSE_REL_RE = re.compile(
    r"\b([A-Z][A-Za-z0-9&._()-]*(?:\s+[A-Z0-9][A-Za-z0-9&._()-]*){0,4})\s+"
    r"(is led by|uses|utilizes|payable on|are payable on|has a base salary of|requires|connects to|"
    r"rotates every|reported|scheduled for|targets|managing|manages|committed to|operates on|operating on|"
    r"outlines|unlocks|eliminates|owns|provides|hosts|integrates with|depends on|located at|"
    r"headquartered in|governed by|audited by|advised by)\s+"
    r"([^.;\n]{3,160})"
)

# Named entity patterns (organizations, institutions, projects, services, titled people)
_ORG_RE = re.compile(
    r"\b("
    r"(?:Technische\s+Universit[äa]t|University\s+of)\s+[A-Z][A-Za-zäöüÄÖÜß]+(?:\s+[A-Z][A-Za-zäöüÄÖÜß]+){0,3}"
    r"|TU\s+[A-Z][A-Za-zäöüÄÖÜß]+"
    r"|[A-Z][A-Za-z0-9&.-]+(?:\s+[A-Z][A-Za-z0-9&.-]+){0,3}\s+(?:GmbH|Corp|Inc|LLC|AG|SE|KG|Ltd|Subscription|University|Commission|College)"
    r")\b"
)
_PROJECT_RE = re.compile(r"\b((?:Project|Team|Workspace|Case|Matter)\s+[A-Z0-9][A-Za-z0-9_-]+)\b")
_SERVICE_RE = re.compile(r"\b([a-z][a-z0-9]+-(?:service|db|api|worker|cluster|gateway))\b")
_TITLED_PERSON_RE = re.compile(
    r"\b(?:Dr\.|Prof\.|Mr\.|Ms\.|Mrs\.|Herr|Frau|"
    r"(?:CFO|CEO|CTO|CISO|COO|DPO)(?:\s+Contact:?)?|Contact:|"
    r"Principal Engineer|Senior Engineer|Staff Engineer|VP(?:\s+of\s+[A-Z][a-z]+)?)\s+"
    r"([A-Z][a-zäöüß]{2,}(?:\s+[A-Z][a-zäöüß-]{2,}){1,2})\b"
)
_THREE_NAME_PERSON_RE = re.compile(
    r"\b([A-Z][a-zäöüß]{2,}\s+[A-Z][a-zäöüß]{2,}\s+[A-Z][a-zäöüß]{2,})\b"
)
_NON_PERSON_WORDS = frozenset(
    {
        "smart", "space", "spatial", "utilisation", "utilization", "central", "library", "full", "edition",
        "project", "proposal", "comprehensive", "business", "plan", "executive", "summary", "strategic",
        "scope", "system", "functionality", "ground", "floor", "orange", "green", "blue", "grey", "purple",
        "yellow", "zone", "textbook", "collection", "natural", "sciences", "social", "computer", "science",
        "building", "management", "things", "network", "containerized", "local", "servers", "integration",
        "bridge", "data", "hub", "agile", "hardware", "architecture", "booking", "mechanics", "ceiling",
        "radar", "sustainable", "power", "desk", "workflows", "advance", "spontaneous", "direct", "visual",
        "protocol", "dynamic", "grace", "periods", "peak", "season", "lottery", "soft", "adherence",
        "financial", "rationale", "commercial", "physical", "installation", "utility", "savings",
        "housekeeping", "system", "support", "total", "european", "federal", "climate", "change", "act",
        "green", "deal", "german", "berlin", "university", "open", "source", "following", "phase",
        "information", "modeling", "life", "cycle", "energy", "efficiency", "summer", "study",
    }
)

_BULLET_START_RE = re.compile(r"^\s*(?:[●○•▪◦]|\*|-)\s+")
_NEW_BLOCK_LINE_RE = re.compile(
    r"^(?:"
    r"#+ "
    r"|[-*] "
    r"|\d+(?:\.\d+)*[.)]\s+\S"
    r"|Phase\s+\d+\s*:"
    r"|[A-Z0-9][A-Za-z0-9 _/()\"'&-]{1,50}:\s+\S"
    r"|[A-Za-z0-9][A-Za-z0-9 _./()-]{1,60}\s*->\s*[A-Za-z0-9_ -]{2,40}\s*->"
    r")"
)
_TABLE_COL_SPLIT_RE = re.compile(r"\S(?:.*?\S)?(?=\s{3,}|$)")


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

    suffix = resolved.suffix.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        raise ValueError(f"Unsupported file extension: {suffix}")

    # The path check above is advisory only; the read below re-walks the path from the root with
    # O_NOFOLLOW descriptors, so a component swapped for a symlink afterwards cannot escape the vault.
    data = _read_beneath(root_resolved, resolved.relative_to(root_resolved))

    if suffix == ".pdf":
        return normalize_document_text(_extract_pdf_text(data))

    if suffix == ".docx":
        return normalize_document_text(_extract_docx_text(io.BytesIO(data)))

    if suffix == ".pptx":
        return normalize_document_text(_extract_pptx_text(io.BytesIO(data)))

    if suffix == ".xlsx":
        return normalize_document_text(_extract_xlsx_text(io.BytesIO(data)))

    if suffix == ".eml":
        return normalize_document_text(_extract_eml_text(data, fallback_subject=resolved.stem))

    raw = data.decode("utf-8", errors="replace")
    if suffix == ".csv":
        return normalize_document_text(_extract_csv_text(raw))
    if suffix == ".json":
        return normalize_document_text(_extract_json_text(raw))
    return normalize_document_text(raw)


def _read_beneath(root: Path, rel: Path) -> bytes:
    """Read a regular file at `root/rel` without following symlinks in any component.

    Each directory is opened relative to its parent's descriptor with `O_NOFOLLOW`, and the file's type
    and size are checked with `fstat` on the descriptor that is then read, so the bytes returned are
    exactly those of a regular file inside `root` at the time of the read.
    """
    parts = rel.parts
    if not parts or any(p in {"", ".", ".."} for p in parts):
        raise PermissionError(f"Invalid document path inside vault root: {rel}")
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    cloexec = getattr(os, "O_CLOEXEC", 0)
    dir_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | nofollow | cloexec
    try:
        dir_fd = os.open(root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | cloexec)
    except FileNotFoundError as exc:
        raise FileNotFoundError(f"Vault root not found: {root}") from exc
    try:
        for part in parts[:-1]:
            try:
                next_fd = os.open(part, dir_flags, dir_fd=dir_fd)
            except FileNotFoundError as exc:
                raise FileNotFoundError(f"Document not found: {root / rel}") from exc
            except (NotADirectoryError, OSError) as exc:
                raise PermissionError(f"Refusing non-directory or symlinked path component: {part}") from exc
            os.close(dir_fd)
            dir_fd = next_fd
        try:
            fd = os.open(parts[-1], os.O_RDONLY | nofollow | cloexec | getattr(os, "O_NONBLOCK", 0), dir_fd=dir_fd)
        except FileNotFoundError as exc:
            raise FileNotFoundError(f"Document not found: {root / rel}") from exc
        except OSError as exc:
            raise PermissionError(f"Refusing symlinked or unreadable document: {root / rel}") from exc
    finally:
        os.close(dir_fd)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise FileNotFoundError(f"Document not found: {root / rel}")
        if st.st_size > _MAX_DOCUMENT_BYTES:
            raise ValueError("Document exceeds maximum allowed size (50 MB)")
        with os.fdopen(fd, "rb") as fh:
            fd = -1
            data = fh.read(_MAX_DOCUMENT_BYTES + 1)
        if len(data) > _MAX_DOCUMENT_BYTES:
            raise ValueError("Document exceeds maximum allowed size (50 MB)")
        return data
    finally:
        if fd >= 0:
            os.close(fd)


def _extract_csv_text(raw_csv: str) -> str:
    """Parse CSV rows and map column headers onto `Col=Val` structured lines for RAG & KG extraction."""
    cleaned = raw_csv.lstrip("\ufeff").strip()
    if not cleaned:
        return ""
    try:
        rows = [
            [cell.strip() for cell in row]
            for row in csv.reader(io.StringIO(cleaned))
            if any(cell.strip() for cell in row)
        ]
    except csv.Error:
        return raw_csv

    if len(rows) < 2:
        return raw_csv

    headers = rows[0]
    blocks: list[str] = []
    for cells in rows[1:]:
        non_empty = [c for c in cells if c]
        if len(non_empty) >= 2:
            if len(headers) >= 2 and len(non_empty) > 2:
                key = cells[0] or non_empty[0]
                pairs = [
                    f"{headers[i]}={cells[i]}" if (i < len(headers) and headers[i]) else cells[i]
                    for i in range(1, len(cells))
                    if cells[i]
                ]
                if pairs:
                    blocks.append(f"{key}: {' — '.join(pairs)}")
                    continue
            blocks.append(f"{non_empty[0]}: {' — '.join(non_empty[1:])}")
        elif len(non_empty) == 1:
            blocks.append(non_empty[0])
    return "\n\n".join(blocks)


def _extract_json_text(raw_json: str) -> str:
    """Convert structured JSON objects/arrays into clean section & `Key: Value` blocks without raw braces."""
    try:
        parsed = json.loads(raw_json)
    except json.JSONDecodeError:
        return raw_json

    blocks: list[str] = []

    def _scalar_str(v: object) -> str:
        if isinstance(v, list):
            return ", ".join(str(x) for x in v)
        return str(v)

    def _human_key(raw_k: object) -> str:
        s = str(raw_k).strip().replace("_", " ")
        return s[:1].upper() + s[1:] if s else s

    def _visit_dict(obj: dict[object, object], heading: str | None = None) -> None:
        scalar_lines: list[str] = []
        nested_items: list[tuple[str, object]] = []
        for k, v in obj.items():
            k_str = _human_key(k)
            if isinstance(v, dict) or (isinstance(v, list) and v and all(isinstance(x, dict) for x in v)):
                nested_items.append((k_str, v))
            else:
                scalar_lines.append(f"{k_str}: {_scalar_str(v)}")
        if heading:
            blocks.append(f"# {heading}")
        for ln in scalar_lines:
            blocks.append(ln)
        for nk, nv in nested_items:
            if isinstance(nv, dict):
                _visit_dict(nv, heading=nk)
            elif isinstance(nv, list):
                blocks.append(f"# {nk}")
                for item in nv:
                    if isinstance(item, dict) and item:
                        items_list = [(str(ik).strip(), _scalar_str(iv)) for ik, iv in item.items() if iv is not None]
                        if len(items_list) >= 2:
                            first_val = items_list[0][1]
                            rest = [f"{ik}={iv}" for ik, iv in items_list[1:]]
                            blocks.append(f"{first_val}: {' — '.join(rest)}")
                        elif len(items_list) == 1:
                            blocks.append(f"{items_list[0][0]}: {items_list[0][1]}")

    if isinstance(parsed, dict):
        _visit_dict(parsed)
    elif isinstance(parsed, list):
        for idx, elem in enumerate(parsed, start=1):
            if isinstance(elem, dict):
                _visit_dict(elem, heading=f"Item {idx}")
            else:
                blocks.append(str(elem))
    else:
        return str(parsed)

    return "\n\n".join(blocks)


def _extract_pdf_text(data: bytes) -> str:
    """Extract layout-preserving text from PDF bytes via `pdftotext -layout` or `pypdf`."""
    pdftotext_bin = shutil.which("pdftotext")
    if pdftotext_bin:
        # pdftotext needs a path: give it a private copy we created, never the vault pathname
        with tempfile.TemporaryDirectory(prefix="vaultgraph-pdf-") as tmp_dir:
            tmp_pdf = Path(tmp_dir) / "document.pdf"
            tmp_pdf.write_bytes(data)
            proc = subprocess.run(
                [pdftotext_bin, "-layout", str(tmp_pdf), "-"],
                capture_output=True,
                text=True,
                check=False,
                timeout=20,
            )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout

    try:
        from pypdf import PdfReader  # type: ignore[import-not-found]

        reader = PdfReader(io.BytesIO(data))
        return "\n\n".join((page.extract_text() or "") for page in reader.pages)
    except ImportError:
        if pdftotext_bin:
            raise ValueError("Failed to parse PDF document via pdftotext.") from None
        raise RuntimeError(
            "PDF extraction requires either `pdftotext` (poppler-utils) or `pypdf` (`pip install pypdf`)."
        ) from None


def _read_zip_xml(zf: zipfile.ZipFile, member: str, budget_remaining: list[int]) -> ET.Element:
    """Safely parse an XML member from an OpenXML archive while enforcing a cumulative byte cap."""
    info = zf.getinfo(member)
    if info.file_size > budget_remaining[0]:
        raise ValueError("OpenXML archive exceeds maximum allowed uncompressed XML size (25 MB)")
    budget_remaining[0] -= info.file_size
    return ET.fromstring(zf.read(member))


def _extract_docx_text(resolved: Path | IO[bytes]) -> str:
    """Extract headings, paragraphs, and structured table rows from a `.docx` OpenXML archive."""
    if not zipfile.is_zipfile(resolved):
        raise ValueError("Invalid .docx file (not a valid OpenXML zip archive)")
    budget = [_MAX_DOCX_XML_BYTES]
    with zipfile.ZipFile(resolved, "r") as zf:
        if "word/document.xml" not in zf.namelist():
            raise ValueError("Invalid .docx file (missing word/document.xml)")
        root = _read_zip_xml(zf, "word/document.xml", budget)

    def _para_text(para: ET.Element) -> str:
        runs = [node.text for node in para.iter(f"{_WORD_NS}t") if node.text]
        line = "".join(runs).strip()
        if not line:
            return ""
        ppr = para.find(f"{_WORD_NS}pPr")
        if ppr is not None:
            pstyle = ppr.find(f"{_WORD_NS}pStyle")
            if pstyle is not None:
                val = (pstyle.attrib.get(f"{_WORD_NS}val") or "").lower()
                if val.startswith("heading") or val == "title":
                    if not line.startswith("#") and not _SECTION_HEADING_RE.match(line):
                        return f"# {line}"
        return line

    body = root.find(f"{_WORD_NS}body")
    blocks: list[str] = []
    if body is None:
        for para in root.iter(f"{_WORD_NS}p"):
            txt = _para_text(para)
            if txt:
                blocks.append(txt)
        return "\n\n".join(blocks)

    doc_title_heading: str | None = None
    for child in body:
        if child.tag == f"{_WORD_NS}p":
            txt = _para_text(child)
            if txt:
                ppr = child.find(f"{_WORD_NS}pPr")
                pstyle = ppr.find(f"{_WORD_NS}pStyle") if ppr is not None else None
                sval = (pstyle.attrib.get(f"{_WORD_NS}val") or "").lower() if pstyle is not None else ""
                if sval == "title" and doc_title_heading is None:
                    doc_title_heading = txt.lstrip("#").strip()
                elif sval.startswith("heading") and doc_title_heading and len(doc_title_heading) <= 68:
                    clean_h = txt.lstrip("#").strip()
                    txt = f"# {doc_title_heading} — {clean_h}"
                blocks.append(txt)
        elif child.tag == f"{_WORD_NS}tbl":
            headers: list[str] = []
            for row_idx, tr in enumerate(child.findall(f"{_WORD_NS}tr")):
                cells: list[str] = []
                for tc in tr.findall(f"{_WORD_NS}tc"):
                    cell_parts = [
                        "".join(t.text for t in p.iter(f"{_WORD_NS}t") if t.text).strip()
                        for p in tc.findall(f"{_WORD_NS}p")
                    ]
                    cells.append(" ".join(p for p in cell_parts if p).strip())
                if not any(cells):
                    continue
                if row_idx == 0 and len(cells) >= 2 and all(len(c) <= 45 for c in cells if c):
                    headers = cells
                    continue
                non_empty = [c for c in cells if c]
                if len(non_empty) >= 2:
                    if headers and len(cells) == len(headers) and len(non_empty) > 2:
                        labeled = [
                            f"{headers[i]}={cells[i]}" if headers[i] else cells[i]
                            for i in range(1, len(cells))
                            if cells[i]
                        ]
                        blocks.append(f"{cells[0]}: {' — '.join(labeled)}")
                    else:
                        blocks.append(f"{non_empty[0]}: {' — '.join(non_empty[1:])}")
                elif len(non_empty) == 1:
                    blocks.append(non_empty[0])
    return "\n\n".join(blocks)


def _extract_pptx_text(resolved: Path | IO[bytes]) -> str:
    """Extract slide titles, bullets, tables, and speaker notes from a `.pptx` OpenXML archive."""
    if not zipfile.is_zipfile(resolved):
        raise ValueError("Invalid .pptx file (not a valid OpenXML zip archive)")
    budget = [_MAX_DOCX_XML_BYTES]
    blocks: list[str] = []
    with zipfile.ZipFile(resolved, "r") as zf:
        names = set(zf.namelist())
        slide_members = sorted(
            (m for m in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", m)),
            key=lambda m: int(re.search(r"(\d+)", m).group(1)),  # type: ignore[union-attr]
        )
        if not slide_members:
            raise ValueError("Invalid .pptx file (no ppt/slides/slide*.xml found)")

        deck_title: str | None = None
        for slide_member in slide_members:
            slide_num = int(re.search(r"(\d+)", slide_member).group(1))  # type: ignore[union-attr]
            sroot = _read_zip_xml(zf, slide_member, budget)
            slide_lines: list[str] = []
            slide_title: str | None = None

            # Extract shapes (`p:sp`) and graphicFrame tables (`a:tbl`)
            for sp in sroot.iter(f"{_PRESENTATION_NS}sp"):
                ph = sp.find(f".//{_PRESENTATION_NS}ph")
                ph_type = (ph.attrib.get("type") if ph is not None else "") or ""
                if ph_type in {"sldNum", "dt", "ftr"}:
                    continue
                sp_paras: list[str] = []
                for ap in sp.findall(f".//{_DRAWING_NS}p"):
                    runs = [t.text for t in ap.iter(f"{_DRAWING_NS}t") if t.text]
                    txt = "".join(runs).strip()
                    if txt:
                        sp_paras.append(txt)
                if not sp_paras:
                    continue
                # Collapse KPI card value+label pairs (`["99.97%", "Pilot Gateway Uptime: 99.97%"]`)
                if len(sp_paras) == 2 and sp_paras[1].endswith(f": {sp_paras[0]}"):
                    sp_paras = [sp_paras[1]]
                if slide_title is None and (ph_type in {"title", "ctrTitle"} or not slide_lines):
                    slide_title = sp_paras[0]
                    slide_lines.extend(sp_paras[1:])
                else:
                    slide_lines.extend(sp_paras)

            if slide_num == 1 and slide_title:
                deck_title = slide_title

            for tbl in sroot.iter(f"{_DRAWING_NS}tbl"):
                headers: list[str] = []
                for r_idx, tr in enumerate(tbl.findall(f"{_DRAWING_NS}tr")):
                    cells = [
                        " ".join(
                            "".join(t.text for t in ap.iter(f"{_DRAWING_NS}t") if t.text).strip()
                            for ap in tc.findall(f".//{_DRAWING_NS}p")
                        ).strip()
                        for tc in tr.findall(f"{_DRAWING_NS}tc")
                    ]
                    if not any(cells):
                        continue
                    if r_idx == 0 and len(cells) >= 2:
                        headers = cells
                        continue
                    non_empty = [c for c in cells if c]
                    if len(non_empty) >= 2:
                        if headers and len(cells) == len(headers) and len(non_empty) > 2:
                            rest = [
                                f"{headers[i]}={cells[i]}" if headers[i] else cells[i]
                                for i in range(1, len(cells))
                                if cells[i]
                            ]
                            slide_lines.append(f"{cells[0]}: {' — '.join(rest)}")
                        else:
                            slide_lines.append(f"{non_empty[0]}: {' — '.join(non_empty[1:])}")

            note_member = f"ppt/notesSlides/notesSlide{slide_num}.xml"
            if note_member in names:
                nroot = _read_zip_xml(zf, note_member, budget)
                for sp in nroot.iter(f"{_PRESENTATION_NS}sp"):
                    ph = sp.find(f".//{_PRESENTATION_NS}ph")
                    ph_type = (ph.attrib.get("type") if ph is not None else "") or ""
                    if ph_type in {"sldImg", "sldNum", "dt", "ftr", "hdr"}:
                        continue
                    for ap in sp.findall(f".//{_DRAWING_NS}p"):
                        txt = "".join(t.text for t in ap.iter(f"{_DRAWING_NS}t") if t.text).strip()
                        if txt and not txt.isdigit() and not txt.startswith("Cover slide for "):
                            slide_lines.append(txt)

            if slide_title:
                if slide_num > 1 and deck_title and len(deck_title) <= 68:
                    heading = f"# {deck_title} — Slide {slide_num}: {slide_title}"
                else:
                    heading = f"# Slide {slide_num}: {slide_title}"
            else:
                heading = f"# Slide {slide_num}"
            blocks.append(heading)
            if slide_lines:
                blocks.append("\n\n".join(slide_lines))

    return "\n\n".join(blocks)


def _col_letters_to_index(cell_ref: str) -> int:
    letters = "".join(ch for ch in cell_ref if ch.isalpha()).upper()
    idx = 0
    for ch in letters:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(0, idx - 1)


def _extract_xlsx_text(resolved: Path | IO[bytes]) -> str:
    """Extract multi-sheet tables from an `.xlsx` OpenXML workbook without external dependencies."""
    if not zipfile.is_zipfile(resolved):
        raise ValueError("Invalid .xlsx file (not a valid OpenXML zip archive)")
    budget = [_MAX_DOCX_XML_BYTES]
    blocks: list[str] = []
    with zipfile.ZipFile(resolved, "r") as zf:
        names = set(zf.namelist())
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in names:
            ss_root = _read_zip_xml(zf, "xl/sharedStrings.xml", budget)
            for si in ss_root.findall(f"{_SPREADSHEET_NS}si"):
                shared_strings.append("".join(t.text for t in si.iter(f"{_SPREADSHEET_NS}t") if t.text))

        sheet_targets: list[tuple[str, str]] = []
        if "xl/workbook.xml" in names:
            wb_root = _read_zip_xml(zf, "xl/workbook.xml", budget)
            rels_map: dict[str, str] = {}
            if "xl/_rels/workbook.xml.rels" in names:
                rels_root = _read_zip_xml(zf, "xl/_rels/workbook.xml.rels", budget)
                for rel in rels_root.findall(f"{_PKG_REL_NS}Relationship"):
                    rid = rel.attrib.get("Id", "")
                    target = rel.attrib.get("Target", "").lstrip("/")
                    if rid and target:
                        rels_map[rid] = target if target.startswith("xl/") else f"xl/{target}"
            for idx, sh in enumerate(wb_root.iter(f"{_SPREADSHEET_NS}sheet"), start=1):
                sname = sh.attrib.get("name") or f"Sheet {idx}"
                rid = sh.attrib.get(f"{_REL_DOC_NS}id", "")
                target = rels_map.get(rid, f"xl/worksheets/sheet{idx}.xml")
                if target in names:
                    sheet_targets.append((sname, target))

        if not sheet_targets:
            for idx, m in enumerate(
                sorted(m for m in names if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", m)), start=1
            ):
                sheet_targets.append((f"Sheet {idx}", m))

        if not sheet_targets:
            raise ValueError("Invalid .xlsx file (no worksheet XML found)")

        for sheet_name, member in sheet_targets:
            ws_root = _read_zip_xml(zf, member, budget)
            rows_parsed: list[list[str]] = []
            for row_el in ws_root.iter(f"{_SPREADSHEET_NS}row"):
                row_cells: list[str] = []
                for c_el in row_el.findall(f"{_SPREADSHEET_NS}c"):
                    ref = c_el.attrib.get("r", "")
                    col_idx = _col_letters_to_index(ref) if ref else len(row_cells)
                    while len(row_cells) <= col_idx:
                        row_cells.append("")
                    ctype = c_el.attrib.get("t", "")
                    val_txt = ""
                    if ctype == "inlineStr":
                        val_txt = "".join(t.text for t in c_el.iter(f"{_SPREADSHEET_NS}t") if t.text)
                    else:
                        v_el = c_el.find(f"{_SPREADSHEET_NS}v")
                        raw_v = (v_el.text or "").strip() if v_el is not None else ""
                        if ctype == "s" and raw_v.isdigit():
                            s_idx = int(raw_v)
                            val_txt = shared_strings[s_idx] if 0 <= s_idx < len(shared_strings) else raw_v
                        else:
                            val_txt = raw_v
                    row_cells[col_idx] = val_txt.strip()
                if any(row_cells):
                    rows_parsed.append(row_cells)

            if not rows_parsed:
                continue
            blocks.append(f"# {sheet_name}")
            headers: list[str] = []
            for r_idx, cells in enumerate(rows_parsed):
                non_empty = [c for c in cells if c]
                if r_idx == 0 and len(non_empty) >= 2:
                    headers = cells
                    continue
                if len(non_empty) >= 2:
                    if headers and len(non_empty) > 2:
                        key = cells[0] or non_empty[0]
                        pairs = [
                            f"{headers[i]}={cells[i]}" if (i < len(headers) and headers[i]) else cells[i]
                            for i in range(1, len(cells))
                            if cells[i]
                        ]
                        if pairs:
                            blocks.append(f"{key}: {' — '.join(pairs)}")
                    else:
                        blocks.append(f"{non_empty[0]}: {' — '.join(non_empty[1:])}")
                elif len(non_empty) == 1:
                    blocks.append(non_empty[0])

    return "\n\n".join(blocks)


def _extract_eml_text(raw_bytes: bytes, *, fallback_subject: str = "") -> str:
    """Extract RFC 5322 email headers, plain/HTML body text, and inline text/CSV attachments."""
    if len(raw_bytes) > _MAX_DOCX_XML_BYTES:
        raise ValueError("Email file exceeds maximum allowed size (25 MB)")
    msg = email.message_from_bytes(raw_bytes, policy=email.policy.default)

    subject = str(msg.get("Subject") or fallback_subject).strip()
    blocks: list[str] = [f"# Email: {subject}"]

    meta_parts: list[str] = []
    for hdr in ("From", "To", "Cc", "Date"):
        val = str(msg.get(hdr) or "").strip()
        if val:
            meta_parts.append(f"{hdr}: {val}")
    if meta_parts:
        blocks.append("Email Envelope: " + " | ".join(meta_parts))

    plain_parts: list[str] = []
    html_parts: list[str] = []
    attachment_parts: list[str] = []

    parts = list(msg.walk()) if msg.is_multipart() else [msg]
    for part in parts:
        if part.is_multipart():
            continue
        ctype = part.get_content_type()
        disp = part.get_content_disposition()
        fname = part.get_filename()
        try:
            payload = part.get_content()
        except Exception:
            raw_p = part.get_payload(decode=True) or b""
            payload = raw_p.decode("utf-8", errors="replace")
        if not isinstance(payload, str):
            continue
        text_val = payload.strip()
        if not text_val:
            continue
        if disp == "attachment" or fname:
            lower_fname = (fname or "").lower()
            att_head = f"# Email: {subject} — Attachment: {fname or 'attachment'}"
            if ctype == "text/csv" or lower_fname.endswith(".csv"):
                formatted_att = _extract_csv_text(text_val)
                attachment_parts.append(f"{att_head}\n\n{formatted_att}")
            elif ctype == "application/json" or lower_fname.endswith(".json"):
                formatted_att = _extract_json_text(text_val)
                attachment_parts.append(f"{att_head}\n\n{formatted_att}")
            elif ctype in {"text/plain", "text/markdown"}:
                attachment_parts.append(f"{att_head}\n\n{text_val}")
        elif ctype == "text/plain":
            plain_parts.append(text_val)
        elif ctype == "text/html":
            stripped = re.sub(r"<style[^>]*>.*?</style>|<script[^>]*>.*?</script>", " ", text_val, flags=re.I | re.S)
            stripped = re.sub(r"<br\s*/?>|</p>|</div>|</tr>|</li>", "\n", stripped, flags=re.I)
            stripped = html.unescape(re.sub(r"<[^>]+>", " ", stripped))
            html_parts.append(stripped.strip())

    body_list = plain_parts or html_parts
    blocks.extend(body_list)
    blocks.extend(attachment_parts)
    return "\n\n".join(blocks)


def _try_split_meta_kv_grid(lines: list[str]) -> list[str] | None:
    """Split a 2-column PDF metadata grid row (`Key1: Val1   Key2: Val2`) into two clean `Key: Value` blocks."""
    if not lines or len(lines) > 3:
        return None
    first = lines[0].lstrip()
    if _BULLET_START_RE.match(first) or first.startswith("#") or "->" in first:
        return None
    joined = "   ".join(ln.strip() for ln in lines if ln.strip())
    # Repair tight column touch where `)` immediately precedes `Second Label:`
    joined = re.sub(r"(\))\s*([A-Z][A-Za-z0-9 /&-]{2,32}:)", r"\1   \2", joined)
    m = re.match(
        r"^([A-Z][A-Za-z0-9 /()&-]{1,36}):\s+(.+?)\s{2,}([A-Z][A-Za-z0-9 /()&-]{2,36}):\s+(.+)$",
        joined,
    )
    if not m:
        return None
    k1, v1, k2, v2 = m.groups()
    if k2.strip().lower() in {"http", "https"}:
        return None
    return [
        f"{re.sub(r'\s+', ' ', k1).strip()}: {re.sub(r'\s+', ' ', v1).strip()}",
        f"{re.sub(r'\s+', ' ', k2).strip()}: {re.sub(r'\s+', ' ', v2).strip()}",
    ]


def _try_format_table_block(lines: list[str]) -> str | None:
    """Reconstruct a multi-column `pdftotext -layout` table row block into `Col1: Col2 — Col3`."""
    if not lines or len(lines) > 12:
        return None
    first = lines[0]
    if _BULLET_START_RE.match(first) or first.lstrip().startswith("#") or "->" in first:
        return None
    matches = list(_TABLE_COL_SPLIT_RE.finditer(first))
    if len(matches) < 2:
        return None

    col_starts = [m.start() for m in matches]
    cells: list[list[str]] = [[] for _ in col_starts]
    for ln in lines:
        if not ln.strip():
            continue
        for idx, start in enumerate(col_starts):
            left = 0 if idx == 0 else max(0, start - 2)
            right = len(ln) if idx + 1 == len(col_starts) else max(left, col_starts[idx + 1] - 2)
            if left < len(ln):
                seg = ln[left:right].strip()
                if seg:
                    cells[idx].append(seg)

    joined = [re.sub(r"\s+", " ", " ".join(parts)).strip() for parts in cells if parts]
    if len(joined) < 2:
        return None
    # Skip top classification banners (`COMPANY NAME     CONFIDENTIAL`)
    if len(lines) == 1 and len(joined) == 2 and joined[1] in {"PUBLIC", "INTERNAL", "CONFIDENTIAL", "SECRET"}:
        return None
    # Skip pure column-header rows like `CAPEX Category | Strategy | Projected Cost`
    if re.search(r"\bCategory\b", joined[0]) and re.search(r"\b(?:Cost|Impact)\b", joined[-1]):
        return None
    key_col = joined[0].rstrip(":").strip()
    if len(joined) == 2:
        return f"{key_col}: {joined[1]}"
    return f"{key_col}: {' — '.join(joined[1:])}"


def _try_format_markdown_pipe_table(lines: list[str]) -> list[str] | None:
    """Convert Markdown pipe tables (`| Col1 | Col2 |`) into clean `Key: Header=Val` blocks."""
    if len(lines) < 2 or not all("|" in ln for ln in lines):
        return None
    parsed_rows: list[list[str]] = []
    has_separator = False
    for ln in lines:
        stripped = ln.strip().strip("|")
        cells = [c.strip() for c in stripped.split("|")]
        if cells and all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
            has_separator = True
            continue
        if any(cells):
            parsed_rows.append(cells)
    if not has_separator or len(parsed_rows) < 2:
        return None
    headers = parsed_rows[0]
    out: list[str] = []
    for row in parsed_rows[1:]:
        non_empty = [c for c in row if c]
        if len(non_empty) >= 2:
            if len(headers) >= 2 and len(non_empty) > 2:
                key = row[0] or non_empty[0]
                pairs = [
                    f"{headers[i]}={row[i]}" if (i < len(headers) and headers[i]) else row[i]
                    for i in range(1, len(row))
                    if row[i]
                ]
                if pairs:
                    out.append(f"{key}: {' — '.join(pairs)}")
                    continue
            out.append(f"{non_empty[0]}: {' — '.join(non_empty[1:])}")
        elif len(non_empty) == 1:
            out.append(non_empty[0])
    return out or None


def normalize_document_text(text: str) -> str:
    """Clean zero-width characters, stitch cross-page wraps, reconstruct layout tables, and unwrap hard PDF line breaks."""
    cleaned = re.sub(r"[\u200b\u200c\u200d\ufeff]", "", text).replace("\r\n", "\n").replace("\r", "\n")
    # Stitch sentences split across PDF page form-feeds (\x0c)
    cleaned = re.sub(r"([A-Za-z0-9,;])\s*\x0c\s*([a-z0-9])", r"\1 \2", cleaned)
    cleaned = cleaned.replace("\x0c", "\n\n")

    raw_blocks = [b for b in re.split(r"\n\s*\n+", cleaned) if b.strip()]
    normalized_blocks: list[str] = []

    for block in raw_blocks:
        raw_lines = [ln.rstrip() for ln in block.splitlines() if ln.strip()]
        if not raw_lines:
            continue
        # Skip horizontal separator rules and boilerplate page footers (`... | VAT ... Page 1 of 2`)
        raw_lines = [
            ln
            for ln in raw_lines
            if not re.fullmatch(r"[\s—–_-]{5,}", ln)
            and not re.search(r"\|\s*VAT\s+[A-Z0-9]+\s+Page\s+\d+\s+of\s+\d+\s*$", ln)
            and not (
                len(raw_lines) == 1
                and re.match(r"^[A-Z0-9 .,&'-]{4,}\s{4,}(?:PUBLIC|INTERNAL|CONFIDENTIAL|SECRET|VAULT_ONLY)\s*$", ln.strip())
            )
        ]
        if not raw_lines:
            continue

        md_pipe = _try_format_markdown_pipe_table(raw_lines)
        if md_pipe is not None:
            normalized_blocks.extend(md_pipe)
            continue

        split_kv = _try_split_meta_kv_grid(raw_lines)
        if split_kv is not None:
            normalized_blocks.extend(split_kv)
            continue

        table_row = _try_format_table_block(raw_lines)
        if table_row is not None:
            normalized_blocks.append(table_row)
            continue

        logical_lines: list[str] = []
        for raw_ln in raw_lines:
            ln = _BULLET_START_RE.sub("- ", raw_ln).strip()
            ln = re.sub(r"^(\d+)\.\s+", r"\1. ", ln)
            if not ln:
                continue

            is_heading = bool(_SECTION_HEADING_RE.match(ln)) and not ln.endswith(".")
            starts_new = is_heading or bool(_NEW_BLOCK_LINE_RE.match(ln))

            if not logical_lines or starts_new:
                logical_lines.append(ln)
            else:
                prev = logical_lines[-1]
                # Keep markdown headings on their own line; unwrap soft-wrapped prose & bullet continuations
                if prev.startswith("#") or (bool(_SECTION_HEADING_RE.match(prev)) and not prev.endswith(".")):
                    logical_lines.append(ln)
                elif prev.endswith("-") and ln[:1].islower():
                    logical_lines[-1] = prev[:-1] + ln
                else:
                    logical_lines[-1] = f"{prev} {ln}"

        normalized_blocks.append("\n".join(logical_lines))

    return "\n\n".join(normalized_blocks)


def _is_section_heading(line: str) -> str | None:
    stripped = line.strip()
    if stripped.startswith("#"):
        h = stripped.lstrip("#").strip()
        return h or None
    if not stripped.endswith("."):
        m = _SECTION_HEADING_RE.match(stripped)
        if m:
            return f"{m.group(1)} {m.group(2).strip()}"
        # Also catch `1. Executive Summary: The Problem and The Solution` (title-like numbered header without trailing period)
        m_colon = re.match(r"^(\d+(?:\.\d+)*\.)\s+([A-Z][^\n.]{4,85})$", stripped)
        if m_colon and len(stripped.split()) <= 14:
            return f"{m_colon.group(1)} {m_colon.group(2).strip()}"
    return None


def chunk_text(text: str, max_chars: int = 550, overlap_sentences: int = 1) -> list[str]:
    """Split normalized text into section-contextualized, self-contained chunks."""
    norm_text = normalize_document_text(text)
    blocks = [b.strip() for b in re.split(r"\n\s*\n", norm_text) if b.strip()]
    chunks: list[str] = []
    current_section: str | None = None

    def _emit_lines(body_lines: list[str], sec_label: str | None) -> None:
        if not body_lines:
            return

        def _with_sec(body: str) -> str:
            if sec_label and sec_label.lower() not in body.lower():
                return f"[{sec_label}] {body}"
            return body

        joined_block = "\n".join(body_lines)
        if len(joined_block) <= max_chars:
            chunks.append(_with_sec(joined_block))
            return

        sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", joined_block) if s.strip()]
        current: list[str] = []
        current_len = 0
        for sent in sentences:
            if current and current_len + len(sent) + 1 > max_chars:
                chunks.append(_with_sec(" ".join(current)))
                current = current[-overlap_sentences:] if overlap_sentences > 0 else []
                current_len = sum(len(s) for s in current) + max(0, len(current) - 1)
            current.append(sent)
            current_len += len(sent) + 1
        if current:
            chunks.append(_with_sec(" ".join(current)))

    section_body_lines: list[str] = []
    section_body_len = 0

    for block in blocks:
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if not lines:
            continue

        block_lines: list[str] = []
        for ln in lines:
            sec = _is_section_heading(ln)
            if sec:
                if block_lines:
                    add_len = sum(len(x) for x in block_lines) + len(block_lines)
                    if section_body_lines and section_body_len + add_len > max_chars:
                        _emit_lines(section_body_lines, current_section)
                        section_body_lines = []
                        section_body_len = 0
                    section_body_lines.extend(block_lines)
                    section_body_len += add_len
                    block_lines = []
                _emit_lines(section_body_lines, current_section)
                section_body_lines = []
                section_body_len = 0
                current_section = sec
            else:
                block_lines.append(ln)

        if block_lines:
            add_len = sum(len(x) for x in block_lines) + len(block_lines)
            if section_body_lines and section_body_len + add_len > max_chars:
                _emit_lines(section_body_lines, current_section)
                section_body_lines = []
                section_body_len = 0
            section_body_lines.extend(block_lines)
            section_body_len += add_len

    _emit_lines(section_body_lines, current_section)
    return chunks


def _is_plausible_person(name: str) -> bool:
    parts = [re.sub(r"[^A-Za-zäöüÄÖÜß-]", "", p).lower() for p in name.split()]
    parts = [p for p in parts if p]
    if len(parts) < 2:
        return False
    return not any(p in _NON_PERSON_WORDS for p in parts)


def classify_entity(label: str) -> str:
    clean = label.strip()
    if _ORG_RE.fullmatch(clean):
        return "ORGANIZATION"
    if _PROJECT_RE.fullmatch(clean):
        return "PROJECT"
    if _SERVICE_RE.fullmatch(clean):
        return "SERVICE"
    if _TITLED_PERSON_RE.fullmatch(clean) or (
        _THREE_NAME_PERSON_RE.fullmatch(clean) and _is_plausible_person(clean)
    ):
        return "PERSON"
    if re.search(r"\b(?:EUR|USD|€|\$|Net-\d+|IBAN|DE\d{2})\b", clean):
        return "FINANCIAL_VALUE"
    if re.search(r"\b\d{4}-\d{2}-\d{2}\b", clean):
        return "DATE"
    return "CONCEPT"


def extract_nodes_and_triples(text: str, doc_title: str) -> tuple[list[ExtractedNode], list[ExtractedTriple]]:
    """Deterministically extract clean entities and Knowledge Graph triples from normalized document text."""
    norm_text = normalize_document_text(text)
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

    def add_triple(
        src: str,
        rel: str,
        dst: str,
        evidence: str,
        src_type: str | None = None,
        dst_type: str | None = None,
    ) -> None:
        s_clean = register_node(src, src_type)
        d_clean = register_node(dst, dst_type)
        r_clean = re.sub(r"[^A-Z0-9_]+", "_", rel.strip().upper()).strip("_") or "RELATED_TO"
        if len(r_clean) > 42:
            r_clean = r_clean[:42].rstrip("_")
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
    prose_sections: list[tuple[str, list[str]]] = []
    current_prose_buf: list[str] = []

    def _flush_prose_buf(heading_snapshot: str) -> None:
        nonlocal current_prose_buf
        if any(s.strip() for s in current_prose_buf):
            prose_sections.append((heading_snapshot, current_prose_buf))
        current_prose_buf = []

    for raw_line in norm_text.splitlines():
        line = raw_line.strip()
        if not line:
            current_prose_buf.append("")
            continue

        sec_heading = _is_section_heading(line)
        if sec_heading:
            _flush_prose_buf(current_heading)
            current_heading = sec_heading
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
            key_clean = key_label.strip()
            val_clean = val_label.strip()
            # Avoid matching URL schemes or trivial fragments
            if key_clean.lower() not in {"http", "https"} and len(val_clean) >= 2:
                ctx_prefix = f"[{current_heading}] " if current_heading != doc_subject else ""
                evidence = f"{ctx_prefix}{key_clean}: {val_clean}"
                # If table row has `Description — Value`, link `key_clean -> SPECIFIES -> Value`
                if " — " in val_clean:
                    parts = [p.strip() for p in val_clean.split(" — ") if p.strip()]
                    add_triple(key_clean, "SPECIFIES", parts[-1], evidence)
                else:
                    add_triple(current_heading, key_clean, val_clean, evidence, src_type="TOPIC")
                continue

        current_prose_buf.append(line)

    _flush_prose_buf(current_heading)

    # Prose relation extraction + high-precision named entity extraction per section's sentences
    for sec_head, sec_lines in prose_sections:
        prose_text = "\n".join(sec_lines)
        sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", prose_text) if len(s.strip()) >= 15]
        for sent in sentences:
            ctx_sent = f"[{sec_head}] {sent}" if sec_head != doc_subject else sent
            for prose_match in _PROSE_REL_RE.finditer(sent):
                src, verb, dst = prose_match.groups()
                add_triple(src, verb, dst, ctx_sent)

            sent_entities: list[tuple[str, str]] = []
            for regex, etype in (
                (_ORG_RE, "ORGANIZATION"),
                (_PROJECT_RE, "PROJECT"),
                (_SERVICE_RE, "SERVICE"),
                (_TITLED_PERSON_RE, "PERSON"),
            ):
                for m in regex.finditer(sent):
                    ent = m.group(1).strip()
                    if len(ent) >= 3:
                        register_node(ent, etype)
                        sent_entities.append((ent, etype))

            for m3 in _THREE_NAME_PERSON_RE.finditer(sent):
                cand_person = m3.group(1).strip()
                if _is_plausible_person(cand_person):
                    register_node(cand_person, "PERSON")
                    sent_entities.append((cand_person, "PERSON"))

            unique_ents: list[tuple[str, str]] = []
            seen_ent_names: set[str] = set()
            for ent, etype in sent_entities:
                if ent.lower() not in seen_ent_names:
                    seen_ent_names.add(ent.lower())
                    unique_ents.append((ent, etype))

            if len(unique_ents) >= 2:
                primary, p_type = unique_ents[0]
                for secondary, s_type in unique_ents[1:4]:
                    add_triple(primary, "ASSOCIATED_WITH", secondary, ctx_sent, p_type, s_type)
            elif len(unique_ents) == 1:
                only_ent, o_type = unique_ents[0]
                add_triple(sec_head, "MENTIONS", only_ent, ctx_sent, "TOPIC", o_type)

    return list(nodes_by_label.values()), triples
