"""Local-only routes for the Context Control frontend (`frontend/context-control/`).

Serves the frontend at `/context-control` and exposes `POST /context-control/api/extract`, which turns
an uploaded original into text for the browser. Extraction never writes to the knowledge graph; only the
admin ingestion endpoint does.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from ai.api.local_origins import LOCAL_HOSTS, LOCAL_ORIGIN
from ai.kg.extractor import SUPPORTED_EXTENSIONS, read_document_text

logger = logging.getLogger("vaultgraph.api")
CONTEXT_CONTROL_PATH = Path(__file__).resolve().parents[2] / "frontend" / "context-control"
EXTRACTION_FILE_LIMIT = 25_000_000
EXTRACTION_TEXT_LIMIT = 200_000


async def extract_local_document(
    request: Request, response: Response, extension: str = Query(min_length=2, max_length=10)
) -> dict:
    origin = request.headers.get("origin")
    if (
        request.url.hostname not in LOCAL_HOSTS
        or (origin and not re.fullmatch(LOCAL_ORIGIN, origin))
        or request.headers.get("X-Context-Control") != "extract"
    ):
        raise HTTPException(status_code=403, detail="Local Context Control access is required.")
    suffix = extension.lower()
    if suffix not in SUPPORTED_EXTENSIONS:
        raise HTTPException(status_code=415, detail="This file format cannot be indexed.")
    try:
        with TemporaryDirectory() as directory:
            root = Path(directory)
            document = root / ("document" + suffix)
            size = 0
            with document.open("wb") as target:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > EXTRACTION_FILE_LIMIT:
                        raise HTTPException(status_code=413, detail="The original exceeds the 25 MB file limit.")
                    target.write(chunk)
            content = (await run_in_threadpool(read_document_text, document, root)).strip()
    except HTTPException:
        raise
    except Exception as exc:
        logger.info("Local document extraction failed for %s (%s)", suffix, type(exc).__name__)
        raise HTTPException(status_code=422, detail="The local parser could not extract readable text from this file.") from exc
    if len(content) > EXTRACTION_TEXT_LIMIT:
        content = content[:EXTRACTION_TEXT_LIMIT] + "\n\n[Extract limited to the first 200,000 characters]"
    response.headers["Cache-Control"] = "no-store"
    return {"content": content}


def register_context_control(app: FastAPI) -> None:
    """Add the extraction route and, when the frontend is present, serve it at `/context-control`."""
    app.add_api_route("/context-control/api/extract", extract_local_document, methods=["POST"])
    if CONTEXT_CONTROL_PATH.is_dir():
        app.mount("/context-control", StaticFiles(directory=CONTEXT_CONTROL_PATH, html=True), name="context-control")
