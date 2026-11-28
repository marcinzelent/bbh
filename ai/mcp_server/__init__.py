"""MCP Server exposing VaultGraph's controlled tool surface to Untrusted Agents."""
from ai.mcp_server.server import VaultGraphMCPDispatcher, run_mcp_server

__all__ = ["VaultGraphMCPDispatcher", "run_mcp_server"]
