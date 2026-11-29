"""AI runtime endpoints for Context Control / Vaultr (`/context-control/api/runtime/*`).

Implements the model service contract consumed by `frontend/context-control/services.js`
and `frontend/context-control/chats.js`:
  - POST /chat              -> Grounded Q&A over selected excerpts (local by default; optional opt-in Gemini)
  - POST /organize          -> Single-document Markdown edit proposal
  - POST /organize-context  -> Multi-document collection edit proposals
  - POST /capture-chat      -> Durable context note extraction & target file routing
  - POST /transcribe        -> Optional local Whisper/OpenAI-compatible audio transcription

Security & privacy invariant:
  Default behavior is 100% local and never sends private context documents or chat transcripts
  to external cloud endpoints. Optional local generative LLM (`CONTEXT_CONTROL_LLM_URL`) and
  speech-to-text (`CONTEXT_CONTROL_STT_URL`) adapters strictly enforce localhost-only targets
  (`127.0.0.1`, `localhost`, `::1`), with deterministic zero-hallucination extractive/structural
  fallbacks when offline. External Gemini chat (`provider="gemini"`) is strictly opt-in per
  request and disabled when `VAULTGRAPH_OFFLINE_MODE=true`.
"""
from __future__ import annotations

from email.parser import BytesParser
from email.policy import default as default_email_policy
import json
import os
import re
from typing import Any, Literal
from urllib.parse import urlparse

import httpx
import numpy as np
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from ai.agents.gemini_ua import (
    GeminiAPIError,
    GeminiRESTClient,
    GeminiUnavailableError,
    resolve_gemini_model,
)
from ai.agents.tavily_search import (
    TavilyAPIError,
    TavilySearchClient,
    TavilyUnavailableError,
    build_tavily_tool_declaration,
)
from ai.api.local_origins import LOCAL_HOSTS, is_allowed_origin, is_allowed_request_host
from ai.kg.embedder import LocalEmbedder
from ai.kg.store import KnowledgeGraphStore

_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_REPLACE_RE = re.compile(
    r"""(?:ersetze\s+|replace\s+)[„“"'](.+?)[“”"']\s+(?:durch|with)\s+[„“"'](.*?)[“”"']""",
    re.IGNORECASE | re.DOTALL,
)
_ADD_SECTION_RE = re.compile(
    r"""^(?:please\s+)?(?:add|append|insert|ergänze|füge)\s+(?:a\s+)?(?:new\s+)?section\s+[„“"']?([^"”\n:]{2,70})[“”"']?\s*(?:with|about|saying|:)\s*(.+)$""",
    re.IGNORECASE | re.DOTALL,
)
_APPEND_BULLET_RE = re.compile(
    r"""^(?:please\s+)?(?:add|append|include|ergänze|füge(?:\s+hinzu)?)\s*(?:bullet|note|item|line|:)?\s*[:\-]?\s*(.+)$""",
    re.IGNORECASE | re.DOTALL,
)
_REMOVE_TEXT_RE = re.compile(
    r"""^(?:please\s+)?(?:remove|delete|drop|streiche|entferne)\s+[„“"'](.+?)[“”"']\s*\.?$""",
    re.IGNORECASE | re.DOTALL,
)


class RuntimeChatMessage(BaseModel):
    role: Literal["user", "assistant"]
    text: str = Field(..., max_length=50_000)


class RuntimeExcerpt(BaseModel):
    docId: str = Field(default="", max_length=200)
    index: int = Field(default=0, ge=0)
    name: str = Field(default="", max_length=255)
    heading: str = Field(default="", max_length=255)
    level: str = Field(default="medium", max_length=32)
    text: str = Field(default="", max_length=60_000)


class RuntimeChatRequest(BaseModel):
    prompt: str = Field(default="", max_length=10_000)
    messages: list[RuntimeChatMessage] = Field(default_factory=list, max_length=100)
    context: list[RuntimeExcerpt] = Field(default_factory=list, max_length=50)
    provider: Literal["local", "gemini"] = "local"
    model: str | None = Field(default=None, max_length=128)
    webSearch: bool = False


class RuntimeDocumentInput(BaseModel):
    id: str | None = Field(default=None, max_length=200)
    title: str = Field(..., min_length=1, max_length=200)
    name: str = Field(..., min_length=1, max_length=255)
    markdown: str = Field(..., max_length=250_000)


class RuntimeOrganizeRequest(BaseModel):
    document: RuntimeDocumentInput
    instruction: str = Field(..., min_length=1, max_length=4_000)


class RuntimeOrganizeCollectionRequest(BaseModel):
    documents: list[RuntimeDocumentInput] = Field(..., min_length=1, max_length=50)
    instruction: str = Field(..., min_length=1, max_length=4_000)


class RuntimeCaptureDocMeta(BaseModel):
    id: str = Field(..., min_length=1, max_length=200)
    name: str = Field(..., min_length=1, max_length=255)
    title: str = Field(..., min_length=1, max_length=200)
    description: str = Field(default="", max_length=500)


class RuntimeCaptureChatRequest(BaseModel):
    messages: list[RuntimeChatMessage] = Field(default_factory=list, max_length=200)
    documents: list[RuntimeCaptureDocMeta] = Field(..., min_length=1, max_length=50)


def verify_local_runtime_request(request: Request) -> None:
    origin = request.headers.get("origin")
    sec_site = (request.headers.get("sec-fetch-site") or "").lower()
    if not is_allowed_request_host(request):
        raise HTTPException(status_code=403, detail="Local Context Control access is required.")
    if origin and not is_allowed_origin(request, origin):
        raise HTTPException(status_code=403, detail="Cross-origin access is not permitted.")
    if sec_site == "cross-site":
        raise HTTPException(status_code=403, detail="Cross-site requests are not permitted.")
    ctype = (request.headers.get("content-type") or "").lower()
    if not (
        (origin and is_allowed_origin(request, origin))
        or "application/json" in ctype
        or request.headers.get("X-Context-Control")
    ):
        raise HTTPException(status_code=403, detail="Local origin or JSON request header is required.")


def _validated_local_service_url(env_key: str) -> str | None:
    raw = (os.getenv(env_key) or "").strip()
    if not raw:
        return None
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"} or (parsed.hostname or "").lower() not in LOCAL_HOSTS:
        raise RuntimeError(f"{env_key} must use http(s) on localhost, 127.0.0.1, or ::1.")
    return raw.rstrip("/")


def _call_local_chat_llm(system_prompt: str, user_prompt: str, *, json_mode: bool = False) -> str | None:
    base_url = _validated_local_service_url("CONTEXT_CONTROL_LLM_URL")
    if not base_url:
        return None
    model = (os.getenv("CONTEXT_CONTROL_LLM_MODEL") or "local").strip() or "local"
    endpoint = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
    payload: dict[str, Any] = {
        "model": model,
        "temperature": 0.1,
        "max_tokens": 1024,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    try:
        with httpx.Client(timeout=httpx.Timeout(25.0, connect=1.5)) as client:
            resp = client.post(endpoint, json=payload)
            resp.raise_for_status()
            content = resp.json()["choices"][0]["message"]["content"]
            if isinstance(content, str) and content.strip():
                return content.strip()
    except Exception:
        return None
    return None


def _synthesize_local_answer(
    prompt: str,
    messages: list[RuntimeChatMessage],
    context: list[RuntimeExcerpt],
) -> str:
    if not context:
        return (
            "I found no matching passage in the selected context. "
            "Try switching to **Full context** or adding relevant documents to the Context library."
        )

    effective_query = prompt.strip()
    q_tokens = set(KnowledgeGraphStore._tokenize_for_bm25(effective_query))
    if len(q_tokens) <= 1 and len(messages) >= 2:
        prior_user = [m.text for m in messages[:-1] if m.role == "user"]
        if prior_user:
            q_tokens |= set(KnowledgeGraphStore._tokenize_for_bm25(prior_user[-1]))

    wants_summary = bool(
        re.search(r"\b(summar\w*|overview|everything|all|list|zusammenfass\w*|überblick)\b", effective_query, re.I)
    )

    grouped_blocks: list[tuple[float, int, str, str, list[str]]] = []
    seen_lines: set[str] = set()

    for idx, piece in enumerate(context):
        raw_text = piece.text.strip()
        if not raw_text:
            continue
        lines = [ln.strip() for ln in raw_text.splitlines() if ln.strip()]
        scored_lines: list[tuple[float, int, str]] = []
        heading_toks = set(KnowledgeGraphStore._tokenize_for_bm25(f"{piece.name} {piece.heading}"))
        heading_overlap = len(q_tokens & heading_toks)

        for l_idx, ln in enumerate(lines):
            norm_ln = re.sub(r"\s+", " ", ln.lower())
            if norm_ln in seen_lines:
                continue
            l_toks = set(KnowledgeGraphStore._tokenize_for_bm25(ln))
            overlap = len(q_tokens & l_toks)
            score = overlap * 2.0 + heading_overlap * 0.8 + max(0.0, 1.0 - idx * 0.15)
            if re.search(r"\d", ln):
                score += 0.2
            scored_lines.append((score, l_idx, ln))

        if not scored_lines:
            continue

        scored_lines.sort(key=lambda item: (-item[0], item[1]))
        limit = min(len(scored_lines), 6 if wants_summary else 4)
        top_score = scored_lines[0][0]
        selected = sorted(scored_lines[:limit], key=lambda item: item[1])
        rendered_lines: list[str] = []
        for _, _, text_line in selected:
            norm_ln = re.sub(r"\s+", " ", text_line.lower())
            if norm_ln in seen_lines:
                continue
            seen_lines.add(norm_ln)
            rendered_lines.append(text_line)

        if rendered_lines:
            grouped_blocks.append((top_score, idx, piece.name, piece.heading, rendered_lines))

    if not grouped_blocks:
        first = context[0]
        return f"**{first.heading}** ({first.name})\n\n{first.text.strip()}"

    grouped_blocks.sort(key=lambda b: (-b[0], b[1]))
    chosen_blocks = grouped_blocks[: (4 if wants_summary else 3)]

    if len(chosen_blocks) == 1:
        _, _, src_name, heading, lines = chosen_blocks[0]
        body = "\n".join(lines)
        return f"**{heading}** ({src_name})\n\n{body}"

    sections_out: list[str] = []
    for _, _, src_name, heading, lines in chosen_blocks:
        label = f"**{heading}** · `{src_name}`" if src_name else f"**{heading}**"
        formatted_lines = [ln if ln.startswith(("-", "*", "1.", "#")) else f"- {ln}" for ln in lines]
        sections_out.append(f"{label}\n" + "\n".join(formatted_lines))
    return "\n\n".join(sections_out)


def _clean_markdown_structure(title: str, content: str) -> str:
    lines = content.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out: list[str] = []
    fence = ""
    seen_bullets_in_section: set[str] = set()
    blank_run = 0

    for raw in lines:
        m_fence = _FENCE_RE.match(raw)
        if fence:
            out.append(raw)
            if m_fence and m_fence.group(1)[0] == fence[0] and len(m_fence.group(1)) >= len(fence) and raw.strip() == m_fence.group(1):
                fence = ""
            continue
        if m_fence:
            fence = m_fence.group(1)
            blank_run = 0
            out.append(raw)
            continue

        stripped = raw.strip()
        if not stripped:
            blank_run += 1
            if blank_run <= 1 and out:
                out.append("")
            continue

        blank_run = 0
        heading_match = re.match(r"^ {0,3}(#{1,6})\s+(.+?)\s*$", raw)
        if heading_match:
            seen_bullets_in_section.clear()
            if out and out[-1] != "":
                out.append("")
            out.append(f"{heading_match.group(1)} {heading_match.group(2)}")
            continue

        bullet_match = re.match(r"^(\s*)[*+]\s+(.+?)\s*$", raw)
        if bullet_match:
            normalized_line = f"{bullet_match.group(1)}- {bullet_match.group(2)}"
            dedup_key = re.sub(r"\s+", " ", bullet_match.group(2).lower())
            if dedup_key in seen_bullets_in_section:
                continue
            seen_bullets_in_section.add(dedup_key)
            out.append(normalized_line)
            continue

        dash_bullet = re.match(r"^(\s*)-\s+(.+?)\s*$", raw)
        if dash_bullet:
            dedup_key = re.sub(r"\s+", " ", dash_bullet.group(2).lower())
            if dedup_key in seen_bullets_in_section:
                continue
            seen_bullets_in_section.add(dedup_key)
            out.append(f"{dash_bullet.group(1)}- {dash_bullet.group(2)}")
            continue

        if out and out[-1] == stripped:
            continue
        out.append(raw.rstrip())

    while out and out[-1] == "":
        out.pop()
    if not out:
        return f"# {title}\n"
    return "\n".join(out) + "\n"


def organize_single_markdown(title: str, name: str, markdown: str, instruction: str) -> str:
    llm_out = _call_local_chat_llm(
        system_prompt=(
            "You edit Markdown context documents precisely according to the user's instruction. "
            "Preserve factual accuracy, never invent unsupported facts, and return ONLY the updated Markdown text "
            "without outer code fences."
        ),
        user_prompt=f"File: {name} ({title})\nInstruction: {instruction}\n\nCurrent Markdown:\n{markdown}",
    )
    if llm_out:
        cleaned = re.sub(r"^```(?:markdown|md)?\s*|\s*```$", "", llm_out.strip(), flags=re.DOTALL).strip()
        if cleaned:
            return cleaned + "\n"

    source = markdown.replace("\r\n", "\n").replace("\r", "\n")
    instr = instruction.strip()

    rep = _REPLACE_RE.search(instr)
    if rep and rep.group(1) in source:
        return source.replace(rep.group(1), rep.group(2)).rstrip() + "\n"

    rem = _REMOVE_TEXT_RE.match(instr)
    if rem and rem.group(1) in source:
        kept = [ln for ln in source.splitlines() if rem.group(1) not in ln]
        return _clean_markdown_structure(title, "\n".join(kept))

    sec = _ADD_SECTION_RE.match(instr)
    if sec:
        sec_title = sec.group(1).strip().lstrip("#").strip()
        sec_body = sec.group(2).strip()
        formatted_body = sec_body if sec_body.startswith(("-", "*", "#")) else f"- {sec_body}"
        return f"{source.rstrip()}\n\n## {sec_title}\n{formatted_body}\n"

    add_b = _APPEND_BULLET_RE.match(instr)
    if add_b and not re.search(r"\b(organis\w*|organiz\w*|duplicate|clean|format)\b", instr, re.I):
        note = add_b.group(1).strip().rstrip(".")
        if note:
            bullet = note if note.startswith(("-", "#")) else f"- {note}."
            return f"{source.rstrip()}\n\n{bullet}\n"

    return _clean_markdown_structure(title, source)


def organize_collection_markdown(documents: list[RuntimeDocumentInput], instruction: str) -> list[dict[str, str]]:
    llm_raw = _call_local_chat_llm(
        system_prompt=(
            "You organize a collection of Markdown context files. Keep facts assigned to their proper files, "
            "remove duplicate statements, and output JSON of shape {\"documents\": [{\"id\": \"...\", \"markdown\": \"...\"}]} "
            "using only the provided document IDs."
        ),
        user_prompt=json.dumps(
            {
                "instruction": instruction,
                "documents": [
                    {"id": d.id, "title": d.title, "name": d.name, "markdown": d.markdown} for d in documents
                ],
            },
            ensure_ascii=False,
        ),
        json_mode=True,
    )
    valid_ids = {d.id for d in documents if d.id}
    if llm_raw:
        try:
            parsed = json.loads(llm_raw)
            cand_docs = parsed.get("documents") if isinstance(parsed, dict) else None
            if isinstance(cand_docs, list):
                seen: set[str] = set()
                validated: list[dict[str, str]] = []
                for item in cand_docs:
                    if (
                        isinstance(item, dict)
                        and isinstance(item.get("id"), str)
                        and item["id"] in valid_ids
                        and item["id"] not in seen
                        and isinstance(item.get("markdown"), str)
                        and item["markdown"].strip()
                    ):
                        seen.add(item["id"])
                        validated.append({"id": item["id"], "markdown": item["markdown"].rstrip() + "\n"})
                if validated:
                    return validated
        except ValueError:
            pass

    seen_global_bullets: set[str] = set()
    results: list[dict[str, str]] = []
    dedup_across = bool(re.search(r"\b(duplicate|dedup\w*|organis\w*|organiz\w*)\b", instruction, re.I))

    for doc in documents:
        assert doc.id is not None
        cleaned = organize_single_markdown(doc.title, doc.name, doc.markdown, instruction)
        if dedup_across:
            filtered_lines: list[str] = []
            for ln in cleaned.splitlines():
                m_bul = re.match(r"^\s*-\s+(.+?)\s*$", ln)
                if m_bul:
                    norm = re.sub(r"\s+", " ", m_bul.group(1).lower())
                    if len(norm) >= 8 and norm in seen_global_bullets:
                        continue
                    seen_global_bullets.add(norm)
                filtered_lines.append(ln)
            cleaned = _clean_markdown_structure(doc.title, "\n".join(filtered_lines))
        results.append({"id": doc.id, "markdown": cleaned})
    return results


def capture_durable_chat_notes(
    messages: list[RuntimeChatMessage],
    documents: list[RuntimeCaptureDocMeta],
    embedder: LocalEmbedder,
) -> list[dict[str, str]]:
    if not messages or not documents:
        return []

    llm_raw = _call_local_chat_llm(
        system_prompt=(
            "Extract concise, durable team context notes or decisions from the conversation and assign each to "
            "the single most relevant document ID from the allowed list. Return JSON "
            "{\"suggestions\": [{\"docId\": \"...\", \"markdown\": \"...\"}]}. "
            "Return {\"suggestions\": []} if nothing durable was discussed."
        ),
        user_prompt=json.dumps(
            {
                "messages": [{"role": m.role, "text": m.text} for m in messages],
                "documents": [d.model_dump() for d in documents],
            },
            ensure_ascii=False,
        ),
        json_mode=True,
    )
    allowed_ids = {d.id for d in documents}
    if llm_raw:
        try:
            parsed = json.loads(llm_raw)
            cands = parsed.get("suggestions") if isinstance(parsed, dict) else None
            if isinstance(cands, list):
                seen: set[str] = set()
                valid: list[dict[str, str]] = []
                for item in cands:
                    if (
                        isinstance(item, dict)
                        and item.get("docId") in allowed_ids
                        and item["docId"] not in seen
                        and isinstance(item.get("markdown"), str)
                        and item["markdown"].strip()
                    ):
                        seen.add(item["docId"])
                        valid.append({"docId": item["docId"], "markdown": item["markdown"].strip()})
                return valid
        except ValueError:
            pass

    durable_points: list[str] = []
    seen_norm: set[str] = set()

    for msg in messages:
        text = msg.text.strip()
        if not text:
            continue
        if msg.role == "user":
            for raw_sent in re.split(r"(?<=[.!?])\s+|\n+", text):
                s = raw_sent.strip().lstrip("-* ").strip()
                if len(s) < 12 or s.endswith("?"):
                    continue
                if re.match(r"^(what|who|where|when|why|how|which|can you|could you|show|list|summarize|summarise)\b", s, re.I):
                    continue
                norm = re.sub(r"\s+", " ", s.lower())
                if norm not in seen_norm:
                    seen_norm.add(norm)
                    durable_points.append(s)
        elif msg.role == "assistant" and not durable_points:
            if "found no relevant passage" in text.lower() or "found no matching passage" in text.lower():
                continue
            for raw_line in text.splitlines():
                s = raw_line.strip()
                if s.startswith("#") or not s or len(s) < 15:
                    continue
                s_clean = re.sub(r"^[-*]\s*", "", s).strip()
                if len(s_clean) < 15:
                    continue
                norm = re.sub(r"\s+", " ", s_clean.lower())
                if norm not in seen_norm:
                    seen_norm.add(norm)
                    durable_points.append(s_clean)
                if len(durable_points) >= 3:
                    break

    if not durable_points:
        return []

    if len(documents) == 1:
        bullets = "\n".join(f"- {pt}" for pt in durable_points[:5])
        return [{"docId": documents[0].id, "markdown": f"## Captured notes\n{bullets}"}]

    doc_texts = [f"{d.title} {d.name} {d.description}" for d in documents]
    doc_vecs = embedder.encode(doc_texts)
    doc_tok_sets = [set(KnowledgeGraphStore._tokenize_for_bm25(t)) for t in doc_texts]

    buckets: dict[str, list[str]] = {}
    for pt in durable_points[:6]:
        p_vec = embedder.encode_one(pt)
        p_toks = set(KnowledgeGraphStore._tokenize_for_bm25(pt))
        cos_scores = np.maximum(0.0, doc_vecs @ p_vec)
        best_idx = 0
        best_score = -1.0
        for idx, d_toks in enumerate(doc_tok_sets):
            overlap = len(p_toks & d_toks)
            score = overlap * 1.5 + float(cos_scores[idx]) * 0.5
            if score > best_score:
                best_score = score
                best_idx = idx
        buckets.setdefault(documents[best_idx].id, []).append(pt)

    suggestions: list[dict[str, str]] = []
    for doc in documents:
        pts = buckets.get(doc.id)
        if pts:
            bullets = "\n".join(f"- {pt}" for pt in pts)
            suggestions.append({"docId": doc.id, "markdown": f"## Captured notes\n{bullets}"})
    return suggestions


def _is_offline_mode() -> bool:
    return os.getenv("VAULTGRAPH_OFFLINE_MODE", "").strip().lower() in {"1", "true", "yes", "on"}


def _format_web_sources(raw_results: list[dict[str, Any]]) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in raw_results:
        url = str(item.get("url") or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        title = str(item.get("title") or "").strip() or url
        snippet = str(item.get("content") or "").strip()[:280]
        out.append({"title": title, "url": url, "snippet": snippet})
    return out


def _synthesize_web_markdown(search_result: dict[str, Any]) -> str:
    answer = str(search_result.get("answer") or "").strip()
    results = search_result.get("results") or []
    parts: list[str] = []
    if answer:
        parts.append(answer)
    if results:
        bullets = []
        for item in results[:4]:
            title = str(item.get("title") or item.get("url") or "Web result").strip()
            url = str(item.get("url") or "").strip()
            snippet = str(item.get("content") or "").strip()
            short_snippet = snippet[:220].rstrip() + ("…" if len(snippet) > 220 else "") if snippet else ""
            link = f"[{title}]({url})" if url else title
            bullets.append(f"- {link}{f' — {short_snippet}' if short_snippet else ''}")
        parts.append("**Web search (Tavily)**\n" + "\n".join(bullets))
    if not parts:
        return "Tavily web search returned no public results for this query."
    return "\n\n".join(parts)


def _run_tavily_search(
    query: str,
    *,
    max_results: int = 5,
    topic: Literal["general", "news"] = "general",
    tavily_client: TavilySearchClient | None = None,
) -> dict[str, Any]:
    if _is_offline_mode():
        raise HTTPException(
            status_code=503,
            detail="Offline mode is enabled (VAULTGRAPH_OFFLINE_MODE). Disable web search or offline mode.",
        )
    owns_client = tavily_client is None
    client = tavily_client or TavilySearchClient()
    try:
        if not client.is_configured:
            raise HTTPException(
                status_code=503,
                detail="Tavily API key is not configured. Set TAVILY_API_KEY in .env or the environment.",
            )
        try:
            return client.search(query, max_results=max_results, topic=topic, include_answer=True)
        except TavilyUnavailableError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except TavilyAPIError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
    finally:
        if owns_client:
            client.close()


def _call_gemini_chat(
    prompt: str,
    messages: list[RuntimeChatMessage],
    context: list[RuntimeExcerpt],
    *,
    model: str | None = None,
    web_search: bool = False,
    gemini_client: GeminiRESTClient | None = None,
    tavily_client: TavilySearchClient | None = None,
) -> tuple[str, str, list[dict[str, str]], bool]:
    if _is_offline_mode():
        raise HTTPException(
            status_code=503,
            detail="Offline mode is enabled (VAULTGRAPH_OFFLINE_MODE). Switch to Local AI or disable offline mode.",
        )

    try:
        resolved_model = resolve_gemini_model(model)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    owns_tavily = web_search and tavily_client is None
    active_tavily: TavilySearchClient | None = None
    if web_search:
        active_tavily = tavily_client or TavilySearchClient()
        if not active_tavily.is_configured:
            if owns_tavily:
                active_tavily.close()
            raise HTTPException(
                status_code=503,
                detail="Tavily API key is not configured. Set TAVILY_API_KEY in .env or the environment.",
            )

    owns_client = gemini_client is None
    client = gemini_client or GeminiRESTClient(temperature=0.2, max_output_tokens=1536)
    try:
        if not client.is_configured:
            raise HTTPException(
                status_code=503,
                detail="Gemini API key is not configured. Set GEMINI_API_KEY in .env or the environment.",
            )

        context_block = "\n\n".join(
            f"[{c.name} · {c.heading}]\n{c.text.strip()}" for c in context if c.text.strip()
        )
        system_instruction = (
            "You are Vaultr's AI assistant. Answer the user's question clearly and concisely in Markdown. "
            "When context excerpts from the user's Vaultr library are provided, ground your answer in them "
            "and cite the relevant facts accurately without inventing unsupported details from the vault. "
            "If the provided excerpts do not contain the answer, say so clearly."
        )
        if web_search:
            system_instruction += (
                "\n\nYou also have the optional `tavily_search` tool for live public web search. "
                "Use `tavily_search` when the user asks for public, external, or up-to-date information "
                "not covered by the provided Vaultr excerpts. Never include private vault secrets, credentials, "
                "IBANs, or confidential personal data in a `tavily_search` query. When you use web results, "
                "blend them clearly with any relevant Vaultr context and distinguish public web facts from local vault facts."
            )

        contents: list[dict[str, Any]] = []
        recent = [m for m in messages[-12:] if m.text.strip()]
        for msg in recent:
            contents.append(
                {
                    "role": "model" if msg.role == "assistant" else "user",
                    "parts": [{"text": msg.text.strip()}],
                }
            )
        if not contents:
            contents.append({"role": "user", "parts": [{"text": prompt or "Hello"}]})

        if context_block:
            for idx in range(len(contents) - 1, -1, -1):
                if contents[idx]["role"] == "user":
                    original_text = contents[idx]["parts"][0]["text"]
                    contents[idx]["parts"][0]["text"] = (
                        f"Selected Vaultr context excerpts:\n{context_block}\n\n"
                        f"User question:\n{original_text}"
                    )
                    break

        tool_decls = [build_tavily_tool_declaration()] if web_search else None
        collected_web_sources: list[dict[str, str]] = []
        seen_urls: set[str] = set()
        web_search_used = False
        max_rounds = 3 if web_search else 1
        answer = ""

        for round_idx in range(max_rounds):
            try:
                turn = client.generate_turn(
                    model=resolved_model,
                    contents=contents,
                    system_instruction=system_instruction,
                    function_declarations=tool_decls,
                    tool_mode="AUTO" if tool_decls else None,
                )
            except GeminiUnavailableError as exc:
                raise HTTPException(status_code=503, detail=str(exc)) from exc
            except GeminiAPIError as exc:
                raise HTTPException(status_code=502, detail=str(exc)) from exc

            contents.append(turn.content)

            if not turn.function_calls or not web_search:
                answer = turn.answer_text.strip()
                break

            response_parts: list[dict[str, Any]] = []
            for fc in turn.function_calls:
                fn_name = str(fc.get("name") or "")
                fn_args = fc.get("args") if isinstance(fc.get("args"), dict) else {}
                fn_id = fc.get("id")

                if fn_name == "tavily_search" and active_tavily is not None:
                    web_search_used = True
                    q = str(fn_args.get("query") or prompt).strip()
                    raw_topic = str(fn_args.get("topic") or "general").strip().lower()
                    topic_arg: Literal["general", "news"] = "news" if raw_topic == "news" else "general"
                    try:
                        max_res = int(fn_args.get("max_results") or 5)
                    except (TypeError, ValueError):
                        max_res = 5
                    try:
                        tool_res = active_tavily.search(q, max_results=max_res, topic=topic_arg, include_answer=True)
                        for src in _format_web_sources(tool_res.get("results") or []):
                            if src["url"] not in seen_urls:
                                seen_urls.add(src["url"])
                                collected_web_sources.append(src)
                    except (TavilyUnavailableError, TavilyAPIError) as exc:
                        tool_res = {"error": str(exc), "results": []}
                else:
                    tool_res = {"error": f"Unknown tool: {fn_name}"}

                fr_body: dict[str, Any] = {"name": fn_name, "response": tool_res}
                if fn_id is not None:
                    fr_body["id"] = fn_id
                response_parts.append({"functionResponse": fr_body})

            contents.append({"role": "user", "parts": response_parts})

            if round_idx == max_rounds - 1:
                try:
                    final_turn = client.generate_turn(
                        model=resolved_model,
                        contents=contents,
                        system_instruction=system_instruction,
                        function_declarations=tool_decls,
                        tool_mode="NONE",
                    )
                    answer = final_turn.answer_text.strip()
                except GeminiUnavailableError as exc:
                    raise HTTPException(status_code=503, detail=str(exc)) from exc
                except GeminiAPIError as exc:
                    raise HTTPException(status_code=502, detail=str(exc)) from exc

        if not answer:
            raise HTTPException(status_code=502, detail="Gemini returned an empty response.")
        return answer, resolved_model, collected_web_sources, web_search_used
    finally:
        if owns_client:
            client.close()
        if owns_tavily and active_tavily is not None:
            active_tavily.close()


def build_runtime_router(
    get_embedder: Any,
    get_gemini_client: Any = None,
    get_tavily_client: Any = None,
) -> APIRouter:
    router = APIRouter(prefix="/context-control/api/runtime", tags=["context-control-runtime"])

    @router.post("/chat")
    def runtime_chat(req: RuntimeChatRequest, request: Request, response: Response) -> dict[str, Any]:
        verify_local_runtime_request(request)
        response.headers["Cache-Control"] = "no-store"

        prompt = req.prompt.strip()
        if not prompt and req.messages:
            for msg in reversed(req.messages):
                if msg.role == "user" and msg.text.strip():
                    prompt = msg.text.strip()
                    break

        injected_tavily = get_tavily_client() if callable(get_tavily_client) else None

        if req.provider == "gemini":
            injected_client = get_gemini_client() if callable(get_gemini_client) else None
            text, resolved_model, web_sources, web_search_used = _call_gemini_chat(
                prompt,
                req.messages,
                req.context,
                model=req.model,
                web_search=req.webSearch,
                gemini_client=injected_client,
                tavily_client=injected_tavily,
            )
            payload_out: dict[str, Any] = {"text": text, "provider": "gemini", "model": resolved_model}
            if req.webSearch:
                payload_out["webSearchUsed"] = web_search_used
                payload_out["webSources"] = web_sources
            return payload_out

        web_result: dict[str, Any] | None = None
        web_sources_local: list[dict[str, str]] = []
        if req.webSearch:
            web_result = _run_tavily_search(prompt, max_results=5, tavily_client=injected_tavily)
            web_sources_local = _format_web_sources(web_result.get("results") or [])

        context_block = "\n\n".join(
            f"[{c.name} · {c.heading}]\n{c.text}" for c in req.context if c.text.strip()
        )
        web_block = ""
        if web_result:
            web_lines = []
            if web_result.get("answer"):
                web_lines.append(f"Summary: {web_result['answer']}")
            for item in (web_result.get("results") or [])[:5]:
                web_lines.append(f"- {item['title']} ({item['url']}): {item['content'][:400]}")
            web_block = "\n".join(web_lines)

        history_block = "\n".join(f"{m.role.upper()}: {m.text}" for m in req.messages[-6:])
        system_prompt = (
            "You are Context Control's private local AI assistant. Answer the user's question concisely in "
            "Markdown using ONLY the provided context excerpts"
            + (" and Tavily public web search results." if web_result else ". Never invent facts outside the context.")
        )
        user_prompt = f"Context excerpts:\n{context_block or '(none)'}\n"
        if web_block:
            user_prompt += f"\nTavily public web search results:\n{web_block}\n"
        user_prompt += f"\nConversation:\n{history_block}\n\nQuestion: {prompt}"

        llm_reply = _call_local_chat_llm(system_prompt=system_prompt, user_prompt=user_prompt)
        if llm_reply:
            text = llm_reply
        elif web_result is not None:
            web_md = _synthesize_web_markdown(web_result)
            if req.context:
                local_md = _synthesize_local_answer(prompt, req.messages, req.context)
                text = f"{local_md}\n\n---\n\n{web_md}"
            else:
                text = web_md
        else:
            text = _synthesize_local_answer(prompt, req.messages, req.context)

        out: dict[str, Any] = {"text": text, "provider": "local"}
        if req.webSearch:
            out["webSearchUsed"] = True
            out["webSources"] = web_sources_local
        return out

    @router.post("/organize")
    def runtime_organize(req: RuntimeOrganizeRequest, request: Request, response: Response) -> dict[str, str]:
        verify_local_runtime_request(request)
        response.headers["Cache-Control"] = "no-store"
        proposed = organize_single_markdown(
            req.document.title,
            req.document.name,
            req.document.markdown,
            req.instruction,
        )
        return {"markdown": proposed}

    @router.post("/organize-context")
    def runtime_organize_context(
        req: RuntimeOrganizeCollectionRequest,
        request: Request,
        response: Response,
    ) -> dict[str, list[dict[str, str]]]:
        verify_local_runtime_request(request)
        response.headers["Cache-Control"] = "no-store"
        for doc in req.documents:
            if not doc.id or not doc.id.strip():
                raise HTTPException(status_code=400, detail="Each document in collection must include `id`.")
        proposals = organize_collection_markdown(req.documents, req.instruction)
        return {"documents": proposals}

    @router.post("/capture-chat")
    def runtime_capture_chat(
        req: RuntimeCaptureChatRequest,
        request: Request,
        response: Response,
    ) -> dict[str, list[dict[str, str]]]:
        verify_local_runtime_request(request)
        response.headers["Cache-Control"] = "no-store"
        embedder: LocalEmbedder = get_embedder()
        suggestions = capture_durable_chat_notes(req.messages, req.documents, embedder)
        return {"suggestions": suggestions}

    @router.post("/transcribe")
    async def runtime_transcribe(request: Request, response: Response) -> dict[str, str]:
        origin = request.headers.get("origin")
        sec_site = (request.headers.get("sec-fetch-site") or "").lower()
        if (
            not is_allowed_request_host(request)
            or (origin and not is_allowed_origin(request, origin))
            or sec_site == "cross-site"
            or not (origin or request.headers.get("X-Context-Control"))
        ):
            raise HTTPException(status_code=403, detail="Local Context Control access is required.")

        response.headers["Cache-Control"] = "no-store"
        stt_url = _validated_local_service_url("CONTEXT_CONTROL_STT_URL")
        if not stt_url:
            raise HTTPException(
                status_code=503,
                detail="No local transcription service configured (set CONTEXT_CONTROL_STT_URL).",
            )

        raw_body = await request.body()
        if len(raw_body) > 25_000_000:
            raise HTTPException(status_code=413, detail="Audio exceeds 25 MB limit.")

        ctype = request.headers.get("content-type", "")
        raw_audio = raw_body
        filename = "audio.webm"
        audio_mime = "audio/webm"
        language = "en"
        if "multipart/form-data" in ctype.lower():
            mime_msg = BytesParser(policy=default_email_policy).parsebytes(
                f"Content-Type: {ctype}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8") + raw_body
            )
            found_audio: bytes | None = None
            for part in mime_msg.iter_parts():
                field_name = part.get_param("name", header="content-disposition")
                payload_bytes = part.get_payload(decode=True) or b""
                if field_name == "audio":
                    found_audio = payload_bytes
                    filename = part.get_filename() or filename
                    audio_mime = part.get_content_type() or audio_mime
                elif field_name == "language":
                    lang_val = payload_bytes.decode("utf-8", errors="ignore").strip()
                    if lang_val:
                        language = lang_val[:16]
            if not found_audio:
                raise HTTPException(status_code=400, detail="Missing `audio` multipart field.")
            raw_audio = found_audio

        endpoint = stt_url if stt_url.endswith("/audio/transcriptions") else f"{stt_url}/audio/transcriptions"
        try:
            with httpx.Client(timeout=httpx.Timeout(30.0, connect=2.0)) as client:
                resp = client.post(
                    endpoint,
                    files={"file": (filename, raw_audio, audio_mime)},
                    data={"model": os.getenv("CONTEXT_CONTROL_STT_MODEL", "whisper-1"), "language": language},
                )
                resp.raise_for_status()
                text = str(resp.json().get("text") or "").strip()
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Local transcription failed: {exc}") from exc
        return {"text": text}

    return router
