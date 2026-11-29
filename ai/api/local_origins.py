"""Hostnames and browser origins allowed for Context Control and MCP endpoints."""
from __future__ import annotations

import os
import re
from urllib.parse import urlparse

from fastapi import Request

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
LOCAL_ORIGIN = r"^https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$"


def is_public_mode() -> bool:
    """Return True when explicitly deployed for remote/cloud access (e.g., GCP Cloud Run)."""
    return os.getenv("VAULTGRAPH_PUBLIC_MODE", "").strip().lower() in {"1", "true", "yes", "on"}


def cors_origin_regex() -> str:
    """CORS origin regex: localhost-only by default, or any http(s) origin in public cloud mode."""
    return r"^https?://.+$" if is_public_mode() else LOCAL_ORIGIN


def is_allowed_request_host(request: Request) -> bool:
    """Allow loopback hosts always; allow remote hosts only when VAULTGRAPH_PUBLIC_MODE is enabled."""
    if request.url.hostname in LOCAL_HOSTS:
        return True
    return is_public_mode()


def is_allowed_origin(request: Request, origin: str | None) -> bool:
    """Verify Origin header matches localhost, or same-origin host when in public cloud mode."""
    if not origin:
        return True
    if re.fullmatch(LOCAL_ORIGIN, origin):
        return True
    if not is_public_mode():
        return False
    parsed = urlparse(origin)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False
    req_host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.hostname or "").split(",")[0].strip().lower()
    req_hostname = req_host.split(":")[0] if not req_host.startswith("[") else req_host.split("]")[0].lstrip("[")
    return parsed.hostname.lower() == req_hostname
