"""Optional Module E extension: dual-protocol bridge for interactive local Blender MCP (TCP JSON + HTTP)."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import httpx
from PIL import Image

from ..config import AppConfig
from ..state import RuntimeState


def _parse_host_port(raw_url: str) -> tuple[str, int, bool]:
    """Return (host, port, explicit_tcp) parsed from tcp://host:port, host:port, or http://host:port/mcp."""
    text = (raw_url or "").strip()
    if not text:
        return "127.0.0.1", 9876, True
    if "://" not in text:
        if ":" in text:
            h, p = text.rsplit(":", 1)
            return h.strip() or "127.0.0.1", int(p), True
        return text, 9876, True
    parsed = urlparse(text)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (9876 if parsed.scheme == "tcp" else 80)
    return host, port, parsed.scheme.lower() == "tcp"


class BlenderLiveBridge:
    """Connects to interactive local Blender MCP via native BlenderMCP TCP JSON socket OR HTTP Streamable MCP."""

    def __init__(self, get_config: Callable[[], AppConfig], state: RuntimeState | None = None) -> None:
        self._get_config = get_config
        self._state = state
        self._session_id: str | None = None
        self._rpc_id = 0
        self._prefer_tcp: bool | None = None  # Cached protocol auto-detection

    def _require_enabled(self) -> AppConfig:
        cfg = self._get_config()
        if not cfg.blender_live.enabled:
            raise PermissionError(
                "Interactive Blender Live MCP passthrough is disabled. "
                "Enable [blender_live] enabled = true in config.toml or Blender Card Config."
            )
        return cfg

    async def _tcp_command(
        self, host: str, port: int, command_type: str, params: dict[str, Any], timeout_sec: float
    ) -> dict[str, Any]:
        """Send a single JSON command to BlenderMCP's native TCP socket server (default 127.0.0.1:9876)."""
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port), timeout=min(5.0, timeout_sec)
        )
        try:
            payload = json.dumps({"type": command_type, "params": params}).encode("utf-8")
            writer.write(payload)
            await writer.drain()

            buf = bytearray()
            deadline = time.monotonic() + timeout_sec
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"Blender Live TCP timed out after {timeout_sec}s on '{command_type}'")
                chunk = await asyncio.wait_for(reader.read(65536), timeout=remaining)
                if not chunk:
                    break
                buf.extend(chunk)
                try:
                    return json.loads(buf.decode("utf-8"))
                except json.JSONDecodeError:
                    continue

            if not buf:
                raise ConnectionError("Blender Live TCP closed connection without response")
            return json.loads(buf.decode("utf-8", errors="replace"))
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    async def _http_call(
        self, url: str, name: str, arguments: dict[str, Any], timeout_sec: float
    ) -> dict[str, Any]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        async with httpx.AsyncClient(timeout=timeout_sec) as client:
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
                            "clientInfo": {"name": "unity-blender-mcp-host", "version": "0.1.4"},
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

    async def probe_health(self) -> dict[str, Any]:
        """Probe interactive Blender Live endpoint (auto-detecting TCP JSON vs HTTP MCP)."""
        cfg = self._get_config()
        if not cfg.blender_live.enabled:
            if self._state:
                self._state.update_blender(live_enabled=False, live_status="disabled", live_scene="")
            return {"enabled": False, "online": False}

        url = cfg.blender_live.mcp_url
        host, port, explicit_tcp = _parse_host_port(url)

        # Try TCP JSON first if explicit tcp:// or cached tcp or port 9876
        if explicit_tcp or self._prefer_tcp is True or port == 9876:
            try:
                res = await self._tcp_command(host, port, "get_scene_info", {}, timeout_sec=3.0)
                if isinstance(res, dict) and res.get("status") == "success":
                    self._prefer_tcp = True
                    scene_name = str((res.get("result") or {}).get("name", ""))
                    if self._state:
                        self._state.update_blender(
                            live_enabled=True, live_status="online", live_scene=scene_name
                        )
                    return {"enabled": True, "online": True, "protocol": "tcp", "scene": scene_name}
            except Exception as exc:
                if explicit_tcp:
                    if self._state:
                        self._state.update_blender(live_enabled=True, live_status="offline", live_scene="")
                    return {"enabled": True, "online": False, "protocol": "tcp", "error": str(exc)}

        # Fallback to HTTP Streamable MCP
        if not explicit_tcp:
            try:
                res = await self._http_call(url, "get_scene_info", {}, timeout_sec=3.0)
                self._prefer_tcp = False
                if self._state:
                    self._state.update_blender(live_enabled=True, live_status="online", live_scene="HTTP MCP")
                return {"enabled": True, "online": True, "protocol": "http", "result": res}
            except Exception as exc:
                if self._state:
                    self._state.update_blender(live_enabled=True, live_status="offline", live_scene="")
                return {"enabled": True, "online": False, "error": str(exc)}

        if self._state:
            self._state.update_blender(live_enabled=True, live_status="offline", live_scene="")
        return {"enabled": True, "online": False}

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        cfg = self._require_enabled()
        url = cfg.blender_live.mcp_url
        timeout = cfg.blender_live.timeout_sec
        host, port, explicit_tcp = _parse_host_port(url)

        # Map MCP tool names to BlenderMCP TCP JSON command names
        tcp_name_map = {
            "execute_blender_code": "execute_code",
            "get_scene_info": "get_scene_info",
            "look": "get_viewport_screenshot",
        }
        tcp_cmd = tcp_name_map.get(name, name)

        use_tcp = explicit_tcp or self._prefer_tcp is True or port == 9876
        if use_tcp:
            try:
                res = await self._tcp_command(host, port, tcp_cmd, arguments, timeout_sec=timeout)
                self._prefer_tcp = True
                if self._state:
                    self._state.update_blender(live_enabled=True, live_status="online")
                return res
            except Exception as tcp_exc:
                if explicit_tcp:
                    if self._state:
                        self._state.update_blender(live_enabled=True, live_status="offline")
                    raise RuntimeError(
                        f"Blender Live TCP ({host}:{port}) failed on '{tcp_cmd}': {tcp_exc}"
                    ) from tcp_exc
                # If URL was http://..., try HTTP fallback cleanly
                try:
                    res = await self._http_call(url, name, arguments, timeout_sec=timeout)
                    self._prefer_tcp = False
                    if self._state:
                        self._state.update_blender(live_enabled=True, live_status="online")
                    return res
                except Exception as http_exc:
                    if self._state:
                        self._state.update_blender(live_enabled=True, live_status="offline")
                    raise RuntimeError(
                        f"Blender Live unreachable via TCP ({tcp_exc}) and HTTP ({http_exc})"
                    ) from http_exc

        # HTTP first, auto-fallback to TCP if server responded with non-HTTP protocol (e.g. raw JSON socket)
        try:
            res = await self._http_call(url, name, arguments, timeout_sec=timeout)
            self._prefer_tcp = False
            if self._state:
                self._state.update_blender(live_enabled=True, live_status="online")
            return res
        except (httpx.RemoteProtocolError, httpx.ReadError, httpx.ProtocolError):
            res = await self._tcp_command(host, port, tcp_cmd, arguments, timeout_sec=timeout)
            self._prefer_tcp = True
            if self._state:
                self._state.update_blender(live_enabled=True, live_status="online")
            return res

    async def capture_viewport_image(
        self, max_size: int = 1280, camera_name: str | None = None, shading: str = "SOLID"
    ) -> tuple[dict[str, Any], str | None, str | None]:
        """Capture viewport from interactive Blender Live and return (meta, base64_data, mime_type)."""
        cfg = self._require_enabled()
        host, port, explicit_tcp = _parse_host_port(cfg.blender_live.mcp_url)
        use_tcp = explicit_tcp or self._prefer_tcp is True or port == 9876

        if not use_tcp:
            args: dict[str, Any] = {"shading": shading}
            if camera_name:
                args["camera_name"] = camera_name
            raw = await self.call_tool("look", args)
            return {"protocol": "http", "result": raw}, None, None

        tmp_fd, tmp_name = tempfile.mkstemp(prefix="ubmcp_bld_view_", suffix=".png")
        os.close(tmp_fd)
        tmp_path = Path(tmp_name)
        try:
            res = await self._tcp_command(
                host,
                port,
                "get_viewport_screenshot",
                {"filepath": str(tmp_path), "max_size": max(256, min(int(max_size), 2048)), "format": "png"},
                timeout_sec=cfg.blender_live.timeout_sec,
            )
            if isinstance(res, dict) and res.get("status") == "error":
                # Fallback via execute_code OpenGL viewport render when addon lacks get_viewport_screenshot
                return {"protocol": "tcp", "result": res}, None, None

            if tmp_path.is_file() and tmp_path.stat().st_size > 0:
                with Image.open(tmp_path) as im:
                    w, h = im.size
                raw_bytes = tmp_path.read_bytes()
                if self._state:
                    self._state.add_image_bytes(len(raw_bytes))
                return (
                    {
                        "protocol": "tcp",
                        "returned_size": [w, h],
                        "bytes": len(raw_bytes),
                        "result": res,
                    },
                    base64.b64encode(raw_bytes).decode("ascii"),
                    "image/png",
                )
            return {"protocol": "tcp", "result": res}, None, None
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
