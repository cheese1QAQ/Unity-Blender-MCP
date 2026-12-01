"""Optional Module E extension: passthrough to an interactive local Blender MCP server."""

from __future__ import annotations

import json
from typing import Any, Callable

import httpx

from ..config import AppConfig


class BlenderLiveBridge:
    """Optional Streamable HTTP passthrough client for interactive Blender MCP."""

    def __init__(self, get_config: Callable[[], AppConfig]) -> None:
        self._get_config = get_config
        self._session_id: str | None = None
        self._rpc_id = 0

    def _require_enabled(self) -> AppConfig:
        cfg = self._get_config()
        if not cfg.blender_live.enabled:
            raise PermissionError(
                "Interactive Blender Live MCP passthrough is disabled. "
                "Enable [blender_live] enabled = true in config.toml or Settings."
            )
        return cfg

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        cfg = self._require_enabled()
        url = cfg.blender_live.mcp_url
        timeout = cfg.blender_live.timeout_sec
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        async with httpx.AsyncClient(timeout=timeout) as client:
            if not self._session_id:
                self._rpc_id += 1
                init_resp = await client.post(
                    url,
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": self._rpc_id,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-03-26",
                            "capabilities": {},
                            "clientInfo": {"name": "unity-blender-mcp-host", "version": "0.1.0"},
                        },
                    },
                )
                init_resp.raise_for_status()
                self._session_id = init_resp.headers.get("mcp-session-id")

            if self._session_id:
                headers["Mcp-Session-Id"] = self._session_id

            self._rpc_id += 1
            resp = await client.post(
                url,
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": self._rpc_id,
                    "method": "tools/call",
                    "params": {"name": name, "arguments": arguments},
                },
            )
            resp.raise_for_status()
            ctype = resp.headers.get("content-type", "").lower()
            if "text/event-stream" in ctype:
                for line in reversed(resp.text.splitlines()):
                    if line.startswith("data:"):
                        return json.loads(line[5:].strip())
            return resp.json()
