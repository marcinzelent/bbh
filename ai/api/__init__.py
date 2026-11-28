"""FastAPI service exposing Knowledge Graph, Ingestion, Graph View, Query, and Approval endpoints."""
from ai.api.app import create_app

__all__ = ["create_app"]
