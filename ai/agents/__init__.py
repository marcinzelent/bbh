"""External Untrusted Agent (`UA`) integrations living outside the local VaultGraph trust boundary."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ai.agents.gemini_ua import (
        DEFAULT_GEMINI_MODEL,
        GEMINI_MODELS,
        AgentRunResult,
        GeminiAPIError,
        GeminiRESTClient,
        GeminiUnavailableError,
        GeminiUntrustedAgent,
        InProcessMCPClient,
        StdioMCPClient,
        ToolCallTrace,
        resolve_gemini_model,
    )

__all__ = [
    "DEFAULT_GEMINI_MODEL",
    "GEMINI_MODELS",
    "AgentRunResult",
    "GeminiAPIError",
    "GeminiRESTClient",
    "GeminiUnavailableError",
    "GeminiUntrustedAgent",
    "InProcessMCPClient",
    "StdioMCPClient",
    "ToolCallTrace",
    "resolve_gemini_model",
]


def __getattr__(name: str) -> Any:
    if name in __all__:
        from ai.agents import gemini_ua

        return getattr(gemini_ua, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
