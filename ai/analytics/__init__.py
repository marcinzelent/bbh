"""Offline embedded ClickHouse (`chDB`) observability, vector search, and distillation flywheel."""
from __future__ import annotations

from typing import Any

__all__ = ["ClickHouseObservabilityStore", "is_chdb_available"]


def __getattr__(name: str) -> Any:
    if name in __all__:
        from ai.analytics import clickhouse_store

        return getattr(clickhouse_store, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

