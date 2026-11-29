"""Optional Tavily public web search client and Gemini tool declaration.

Used as an opt-in web search tool inside Vaultr chat (`/context-control/api/runtime/chat`).
Strictly disabled by default and blocked whenever `VAULTGRAPH_OFFLINE_MODE` is enabled.
Never touches local vault files, Knowledge Graph internals, or admin tokens.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

import httpx

from ai.agents.gemini_ua import load_dotenv_key_if_present

TAVILY_API_URL = "https://api.tavily.com/search"


class TavilyUnavailableError(RuntimeError):
    """Raised when Tavily cannot be reached (missing API key, offline mode, or network outage)."""


class TavilyAPIError(RuntimeError):
    """Raised when the Tavily API returns a non-recoverable HTTP or payload error."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


def resolve_tavily_api_key(explicit_key: str | None = None, dotenv_path: Path | None = None) -> str:
    """Resolve `TAVILY_API_KEY` from explicit argument, environment, or `.env`."""
    if explicit_key is not None and explicit_key.strip():
        return explicit_key.strip()
    return load_dotenv_key_if_present("TAVILY_API_KEY", dotenv_path=dotenv_path)


def _safe_web_url(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    candidate = raw.strip()
    if not candidate:
        return ""
    parsed = urlparse(candidate)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return ""
    return candidate


def build_tavily_tool_declaration() -> dict[str, Any]:
    """Return a Gemini `v1beta` `functionDeclaration` for the optional `tavily_search` tool."""
    return {
        "name": "tavily_search",
        "description": (
            "Search the public web via Tavily for up-to-date public facts, news, or documentation "
            "not found in the user's local Vaultr context. Never include private vault secrets, "
            "credentials, IBANs, or confidential personal data in the search query."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Concise public web search query.",
                },
                "topic": {
                    "type": "string",
                    "enum": ["general", "news"],
                    "description": "Search topic: 'general' (default) or 'news' for recent events.",
                },
                "max_results": {
                    "type": "integer",
                    "description": "Maximum number of public web results to return (1 to 5).",
                },
            },
            "required": ["query"],
        },
    }


class TavilySearchClient:
    """Lightweight `httpx` client for the Tavily `/search` REST API."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        api_url: str = TAVILY_API_URL,
        timeout_seconds: float = 15.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.api_key = resolve_tavily_api_key(api_key)
        self.api_url = api_url
        self.timeout_seconds = timeout_seconds
        self._owns_client = http_client is None
        self._http = http_client or httpx.Client(timeout=self.timeout_seconds)

    def close(self) -> None:
        if self._owns_client:
            self._http.close()

    def __enter__(self) -> TavilySearchClient:
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key)

    def search(
        self,
        query: str,
        *,
        max_results: int = 5,
        search_depth: Literal["basic", "advanced"] = "basic",
        topic: Literal["general", "news"] = "general",
        include_answer: bool = True,
    ) -> dict[str, Any]:
        offline_env = os.getenv("VAULTGRAPH_OFFLINE_MODE", "").strip().lower() in {"1", "true", "yes", "on"}
        if offline_env:
            raise TavilyUnavailableError(
                "Offline mode is enabled (VAULTGRAPH_OFFLINE_MODE). Disable web search or offline mode."
            )
        if not self.api_key:
            raise TavilyUnavailableError(
                "Tavily API key is not configured. Set TAVILY_API_KEY in .env or the environment."
            )

        clean_query = query.strip()
        if not clean_query:
            return {"query": "", "answer": "", "results": []}

        clamped_max = max(1, min(int(max_results), 5))
        safe_topic: Literal["general", "news"] = "news" if topic == "news" else "general"
        safe_depth: Literal["basic", "advanced"] = "advanced" if search_depth == "advanced" else "basic"

        payload = {
            "query": clean_query[:400],
            "search_depth": safe_depth,
            "topic": safe_topic,
            "max_results": clamped_max,
            "include_answer": bool(include_answer),
        }

        try:
            resp = self._http.post(
                self.api_url,
                headers={
                    "Authorization": f"Bearer {self.api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
            )
        except httpx.RequestError as exc:
            raise TavilyUnavailableError(
                f"Tavily web search network request failed ({type(exc).__name__}): check internet connectivity."
            ) from exc

        if resp.status_code >= 400:
            detail = ""
            try:
                err_json = resp.json()
                if isinstance(err_json, dict):
                    detail = str(err_json.get("detail") or err_json.get("error") or err_json.get("message") or "")
            except ValueError:
                detail = resp.text[:300]
            raise TavilyAPIError(
                f"Tavily API HTTP {resp.status_code}: {detail or 'request rejected'}",
                status_code=resp.status_code,
            )

        try:
            body = resp.json()
        except ValueError as exc:
            raise TavilyAPIError("Tavily API returned non-JSON response.") from exc

        if not isinstance(body, dict):
            raise TavilyAPIError("Tavily API returned an unexpected payload.")

        raw_results = body.get("results")
        normalized: list[dict[str, Any]] = []
        seen_urls: set[str] = set()
        if isinstance(raw_results, list):
            for item in raw_results:
                if not isinstance(item, dict):
                    continue
                url = _safe_web_url(item.get("url"))
                if not url or url in seen_urls:
                    continue
                seen_urls.add(url)
                title = str(item.get("title") or "").strip() or url
                content = str(item.get("content") or "").strip()[:1200]
                try:
                    score = float(item.get("score") or 0.0)
                except (TypeError, ValueError):
                    score = 0.0
                normalized.append(
                    {
                        "title": title[:200],
                        "url": url,
                        "content": content,
                        "score": score,
                    }
                )

        answer = str(body.get("answer") or "").strip() if isinstance(body.get("answer"), str) else ""
        return {
            "query": clean_query,
            "answer": answer,
            "results": normalized,
        }
