"""Optional Module E extension: modern dual-protocol bridge for interactive Blender MCP.

Supports both:
1. `ahujasid/mcp-for-blender` v2.1+ (and legacy v1) native TCP JSON socket (`127.0.0.1:9876`)
   with `ping`, `get_addon_info`, `get_scene_info`, `get_object_info`, `list_scene_items`,
   `bpy_api_lookup`, `describe_node_type`, `export_scene`, `execute_code`, and rich `look`
   (viewport / camera / multi-angle contact sheet / shading modes).
2. Generic HTTP Streamable MCP servers (e.g. `seehiong/blender-mcp-bridge` on
   `http://127.0.0.1:8008/mcp/`, `dcc-mcp-blender`, etc.) with `tools/list` discovery,
   arbitrary `tools/call` passthrough, and inline `ImageContent` extraction.
"""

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

from .. import __version__
from ..config import AppConfig
from ..security import PathSandbox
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


def _extract_mcp_image(raw_rpc: dict[str, Any]) -> tuple[str | None, str | None]:
    """Extract first inline MCP ImageContent (base64, mimeType) from a JSON-RPC tools/call response."""
    result = raw_rpc.get("result") if isinstance(raw_rpc, dict) else None
    if not isinstance(result, dict):
        return None, None
    content = result.get("content")
    if not isinstance(content, list):
        return None, None
    for item in content:
        if isinstance(item, dict) and item.get("type") == "image" and item.get("data"):
            mime = str(item.get("mimeType") or item.get("mime_type") or "image/png")
            return str(item["data"]), mime
    return None, None


def _build_tcp_look_script(
    *,
    out_path: str,
    mode: str,
    shading: str,
    camera_name: str | None,
    target: list[str] | None,
    max_size: int,
) -> str:
    """Build a self-restoring bpy script for camera / shading / multi-angle captures over TCP."""
    cfg_json = json.dumps(
        {
            "out_path": out_path,
            "mode": (mode or "viewport").lower(),
            "shading": (shading or "solid").lower(),
            "camera_name": camera_name,
            "target": target or [],
            "max_size": max(256, min(int(max_size), 2048)),
        }
    )
    return f"""
import json, math, os, bpy
from mathutils import Vector

_cfg = json.loads({cfg_json!r})
scene = bpy.context.scene
render = scene.render
_orig_fp = render.filepath
_orig_fmt = render.image_settings.file_format
_orig_rx, _orig_ry, _orig_pct = render.resolution_x, render.resolution_y, render.resolution_percentage
_orig_cam = scene.camera
_orig_samples = getattr(scene.cycles, "samples", None) if hasattr(scene, "cycles") else None
_tmp_cam_obj = None
_tmp_cam_data = None

def _target_bounds(names):
    objs = [bpy.data.objects.get(n) for n in names] if names else [o for o in scene.objects if o.visible_get() and o.type in ("MESH", "CURVE", "SURFACE", "FONT", "ARMATURE")]
    objs = [o for o in objs if o is not None]
    if not objs:
        return Vector((0, 0, 0)), 2.5
    mins = Vector((1e18, 1e18, 1e18))
    maxs = Vector((-1e18, -1e18, -1e18))
    for o in objs:
        for corner in o.bound_box:
            w = o.matrix_world @ Vector(corner)
            mins.x, mins.y, mins.z = min(mins.x, w.x), min(mins.y, w.y), min(mins.z, w.z)
            maxs.x, maxs.y, maxs.z = max(maxs.x, w.x), max(maxs.y, w.y), max(maxs.z, w.z)
    center = (mins + maxs) * 0.5
    radius = max(0.25, (maxs - mins).length * 0.5)
    return center, radius

def _find_view3d_override():
    for win in bpy.context.window_manager.windows:
        for area in win.screen.areas:
            if area.type == "VIEW_3D":
                for region in area.regions:
                    if region.type == "WINDOW":
                        return {{"window": win, "screen": win.screen, "area": area, "region": region}}, area.spaces.active
    return None, None

try:
    mode = _cfg["mode"]
    shading = _cfg["shading"]
    max_sz = _cfg["max_size"]
    render.image_settings.file_format = "PNG"
    render.resolution_percentage = 100

    if mode == "camera":
        if _cfg["camera_name"] and _cfg["camera_name"] in bpy.data.objects:
            scene.camera = bpy.data.objects[_cfg["camera_name"]]
        if scene.camera is None:
            raise RuntimeError("No active camera in Blender scene")
        aspect = (_orig_rx / _orig_ry) if _orig_ry else (16.0 / 9.0)
        if aspect >= 1.0:
            render.resolution_x = max_sz
            render.resolution_y = max(128, int(round(max_sz / aspect)))
        else:
            render.resolution_y = max_sz
            render.resolution_x = max(128, int(round(max_sz * aspect)))
        render.filepath = _cfg["out_path"]
        if shading == "rendered":
            if _orig_samples is not None:
                scene.cycles.samples = min(_orig_samples, 32)
            bpy.ops.render.render(write_still=True)
        else:
            ov, space = _find_view3d_override()
            if ov and space:
                old_type = space.shading.type
                old_xray = space.shading.show_xray
                old_persp = space.region_3d.view_perspective
                try:
                    if shading == "wireframe":
                        space.shading.type = "WIREFRAME"
                    elif shading == "xray":
                        space.shading.type = "SOLID"
                        space.shading.show_xray = True
                    elif shading == "material":
                        space.shading.type = "MATERIAL"
                    else:
                        space.shading.type = "SOLID"
                    space.region_3d.view_perspective = "CAMERA"
                    with bpy.context.temp_override(**ov):
                        bpy.ops.render.opengl(write_still=True)
                finally:
                    space.shading.type = old_type
                    space.shading.show_xray = old_xray
                    space.region_3d.view_perspective = old_persp
            else:
                bpy.ops.render.render(write_still=True)
        print("UBMCP_LOOK_OK:" + _cfg["out_path"])
    elif mode == "angles":
        center, radius = _target_bounds(_cfg["target"])
        dist = radius * 2.7
        dirs = [
            ("front", Vector((0.0, -1.0, 0.15))),
            ("right", Vector((1.0, 0.0, 0.15))),
            ("top", Vector((0.0, -0.05, 1.0))),
            ("three_quarter", Vector((0.75, -0.75, 0.55))),
        ]
        _tmp_cam_data = bpy.data.cameras.new("_ubmcp_look_cam")
        _tmp_cam_obj = bpy.data.objects.new("_ubmcp_look_cam", _tmp_cam_data)
        scene.collection.objects.link(_tmp_cam_obj)
        scene.camera = _tmp_cam_obj
        tile = max(256, min(512, max_sz // 2))
        render.resolution_x = tile
        render.resolution_y = tile
        ov, space = _find_view3d_override()
        old_type = space.shading.type if space else None
        old_xray = space.shading.show_xray if space else None
        old_persp = space.region_3d.view_perspective if space else None
        tile_paths = []
        try:
            if space and shading != "rendered":
                if shading == "wireframe":
                    space.shading.type = "WIREFRAME"
                elif shading == "xray":
                    space.shading.type = "SOLID"
                    space.shading.show_xray = True
                elif shading == "material":
                    space.shading.type = "MATERIAL"
                else:
                    space.shading.type = "SOLID"
                space.region_3d.view_perspective = "CAMERA"
            if shading == "rendered" and _orig_samples is not None:
                scene.cycles.samples = min(_orig_samples, 16)
            for idx, (label, dvec) in enumerate(dirs):
                eye = center + dvec.normalized() * dist
                _tmp_cam_obj.location = eye
                look_dir = (center - eye).to_track_quat("-Z", "Y")
                _tmp_cam_obj.rotation_euler = look_dir.to_euler()
                tp = _cfg["out_path"] + f".tile{{idx}}.png"
                render.filepath = tp
                if shading == "rendered" or not ov:
                    bpy.ops.render.render(write_still=True)
                else:
                    with bpy.context.temp_override(**ov):
                        bpy.ops.render.opengl(write_still=True)
                tile_paths.append(tp)
        finally:
            if space:
                space.shading.type = old_type
                space.shading.show_xray = old_xray
                space.region_3d.view_perspective = old_persp
        print("UBMCP_TILES:" + json.dumps(tile_paths))
    else:
        ov, space = _find_view3d_override()
        if not ov or not space:
            raise RuntimeError("No VIEW_3D area found for viewport capture")
        old_type = space.shading.type
        old_xray = space.shading.show_xray
        try:
            if shading == "wireframe":
                space.shading.type = "WIREFRAME"
            elif shading == "xray":
                space.shading.type = "SOLID"
                space.shading.show_xray = True
            elif shading == "material":
                space.shading.type = "MATERIAL"
            elif shading == "rendered":
                space.shading.type = "RENDERED"
            else:
                space.shading.type = "SOLID"
            render.resolution_x = max_sz
            render.resolution_y = max(256, int(round(max_sz * 9.0 / 16.0)))
            render.filepath = _cfg["out_path"]
            with bpy.context.temp_override(**ov):
                bpy.ops.render.opengl(write_still=True)
        finally:
            space.shading.type = old_type
            space.shading.show_xray = old_xray
        print("UBMCP_LOOK_OK:" + _cfg["out_path"])
finally:
    render.filepath = _orig_fp
    render.image_settings.file_format = _orig_fmt
    render.resolution_x, render.resolution_y, render.resolution_percentage = _orig_rx, _orig_ry, _orig_pct
    scene.camera = _orig_cam
    if _orig_samples is not None and hasattr(scene, "cycles"):
        scene.cycles.samples = _orig_samples
    if _tmp_cam_obj is not None:
        bpy.data.objects.remove(_tmp_cam_obj, do_unlink=True)
    if _tmp_cam_data is not None:
        bpy.data.cameras.remove(_tmp_cam_data, do_unlink=True)
"""


class BlenderLiveBridge:
    """Connects to interactive local Blender MCP via native TCP JSON socket (v1/v2.1+) OR HTTP Streamable MCP."""

    def __init__(self, get_config: Callable[[], AppConfig], state: RuntimeState | None = None) -> None:
        self._get_config = get_config
        self._state = state
        self._session_id: str | None = None
        self._rpc_id = 0
        self._prefer_tcp: bool | None = None  # Cached protocol auto-detection
        self._addon_info: dict[str, Any] = {}

    def _require_enabled(self) -> AppConfig:
        cfg = self._get_config()
        if not cfg.blender_live.enabled:
            raise PermissionError(
                "Interactive Blender Live MCP passthrough is disabled. "
                "Enable [blender_live] enabled = true in config.toml or Blender Card Config."
            )
        return cfg

    def _should_use_tcp(self, url: str) -> tuple[str, int, bool, bool]:
        host, port, explicit_tcp = _parse_host_port(url)
        use_tcp = explicit_tcp or self._prefer_tcp is True or port == 9876
        return host, port, explicit_tcp, use_tcp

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

    async def _http_rpc(
        self, url: str, method: str, params: dict[str, Any], timeout_sec: float
    ) -> dict[str, Any]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        async with httpx.AsyncClient(timeout=timeout_sec, follow_redirects=True) as client:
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
                            "clientInfo": {"name": "unity-blender-mcp-host", "version": __version__},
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
                json={"jsonrpc": "2.0", "id": self._rpc_id, "method": method, "params": params},
            )
            if resp.status_code in (400, 404) and self._session_id:
                # Re-initialize expired HTTP MCP session once
                self._session_id = None
                return await self._http_rpc(url, method, params, timeout_sec)
            resp.raise_for_status()
            ctype = resp.headers.get("content-type", "").lower()
            if "text/event-stream" in ctype:
                for line in reversed(resp.text.splitlines()):
                    if line.startswith("data:"):
                        return json.loads(line[5:].strip())
            return resp.json()

    async def _http_call(
        self, url: str, name: str, arguments: dict[str, Any], timeout_sec: float
    ) -> dict[str, Any]:
        return await self._http_rpc(
            url, "tools/call", {"name": name, "arguments": arguments}, timeout_sec
        )

    async def _http_list_tools(self, url: str, timeout_sec: float) -> dict[str, Any]:
        return await self._http_rpc(url, "tools/list", {}, timeout_sec)

    async def probe_health(self) -> dict[str, Any]:
        """Probe interactive Blender Live endpoint (lightweight v2.1 `ping` -> fallback `get_scene_info` / HTTP)."""
        cfg = self._get_config()
        if not cfg.blender_live.enabled:
            if self._state:
                self._state.update_blender(live_enabled=False, live_status="disabled", live_scene="")
            return {"enabled": False, "online": False}

        url = cfg.blender_live.mcp_url
        host, port, explicit_tcp, use_tcp = self._should_use_tcp(url)

        if use_tcp:
            try:
                # Prefer lightweight v2.1 ping (touches no bpy scene data)
                ping_res = await self._tcp_command(host, port, "ping", {}, timeout_sec=3.0)
                if isinstance(ping_res, dict) and ping_res.get("status") == "success":
                    self._prefer_tcp = True
                    label = "v2.1 TCP"
                    if not self._addon_info:
                        try:
                            info = await self._tcp_command(host, port, "get_addon_info", {}, timeout_sec=2.5)
                            if isinstance(info, dict) and info.get("status") == "success":
                                self._addon_info = info.get("result") or {}
                        except Exception:
                            pass
                    ver = self._addon_info.get("addon_version")
                    if isinstance(ver, list) and ver:
                        label = f"v{'.'.join(str(x) for x in ver)}"
                    if self._state:
                        self._state.update_blender(
                            live_enabled=True, live_status="online", live_scene=label
                        )
                    return {
                        "enabled": True,
                        "online": True,
                        "protocol": "tcp",
                        "addon_info": self._addon_info,
                    }

                # Fallback for legacy v1 addon that lacks `ping`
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

        # Fallback / primary HTTP Streamable MCP (e.g. blender-mcp-bridge on :8008/mcp/)
        if not explicit_tcp:
            try:
                res = await self._http_list_tools(url, timeout_sec=3.5)
                tools = ((res.get("result") or {}).get("tools")) if isinstance(res, dict) else None
                tool_count = len(tools) if isinstance(tools, list) else 0
                self._prefer_tcp = False
                label = f"HTTP ({tool_count} tools)" if tool_count else "HTTP MCP"
                if self._state:
                    self._state.update_blender(live_enabled=True, live_status="online", live_scene=label)
                return {"enabled": True, "online": True, "protocol": "http", "tool_count": tool_count}
            except Exception as exc:
                if self._state:
                    self._state.update_blender(live_enabled=True, live_status="offline", live_scene="")
                return {"enabled": True, "online": False, "error": str(exc)}

        if self._state:
            self._state.update_blender(live_enabled=True, live_status="offline", live_scene="")
        return {"enabled": True, "online": False}

    async def list_tools(self) -> dict[str, Any]:
        """Discover available upstream tools (MCP tools/list over HTTP, or v2.1 get_addon_info over TCP)."""
        cfg = self._require_enabled()
        url = cfg.blender_live.mcp_url
        timeout = min(15.0, cfg.blender_live.timeout_sec)
        host, port, explicit_tcp, use_tcp = self._should_use_tcp(url)

        if use_tcp:
            try:
                info = await self._tcp_command(host, port, "get_addon_info", {}, timeout_sec=timeout)
                self._prefer_tcp = True
                if isinstance(info, dict) and info.get("status") == "success":
                    self._addon_info = info.get("result") or {}
                    return {
                        "protocol": "tcp",
                        "endpoint": f"{host}:{port}",
                        "addon_info": self._addon_info,
                        "capabilities": self._addon_info.get("capabilities", []),
                    }
                return {
                    "protocol": "tcp",
                    "endpoint": f"{host}:{port}",
                    "legacy_v1": True,
                    "capabilities": ["get_scene_info", "get_object_info", "execute_code", "get_viewport_screenshot"],
                    "raw": info,
                }
            except Exception as tcp_exc:
                if explicit_tcp:
                    raise RuntimeError(f"Blender Live TCP ({host}:{port}) list_tools failed: {tcp_exc}") from tcp_exc

        res = await self._http_list_tools(url, timeout_sec=timeout)
        self._prefer_tcp = False
        tools = ((res.get("result") or {}).get("tools")) if isinstance(res, dict) else []
        summary = [
            {"name": t.get("name"), "description": (t.get("description") or "")[:160]}
            for t in (tools or [])
            if isinstance(t, dict)
        ]
        return {
            "protocol": "http",
            "endpoint": url,
            "count": len(summary),
            "tools": summary,
        }

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        cfg = self._require_enabled()
        url = cfg.blender_live.mcp_url
        timeout = cfg.blender_live.timeout_sec
        host, port, explicit_tcp, use_tcp = self._should_use_tcp(url)

        tcp_name_map = {
            "execute_blender_code": "execute_code",
            "get_scene_info": "get_scene_info",
            "get_object_info": "get_object_info",
            "list_scene_items": "list_scene_items",
            "bpy_api_lookup": "bpy_api_lookup",
            "describe_node_type": "describe_node_type",
            "export_scene": "export_scene",
            "get_addon_info": "get_addon_info",
            "ping": "ping",
            "look": "get_viewport_screenshot",
        }
        tcp_cmd = tcp_name_map.get(name, name)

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

    async def call_generic(
        self, name: str, arguments: dict[str, Any]
    ) -> tuple[dict[str, Any], str | None, str | None]:
        """Call any upstream Blender MCP tool (TCP or HTTP) and extract inline ImageContent if present."""
        raw = await self.call_tool(name, arguments)
        b64, mime = _extract_mcp_image(raw)
        if b64 and self._state:
            try:
                self._state.add_image_bytes(len(base64.b64decode(b64)))
            except Exception:
                pass
        return raw, b64, mime

    async def api_lookup(
        self,
        *,
        query: str | None = None,
        node_type: str | None = None,
        property_overrides: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Look up live Blender bpy RNA API or shader/geometry node socket schema (v2.1+ with script fallback)."""
        if node_type:
            res = await self.call_tool(
                "describe_node_type",
                {"bl_idname": node_type, "property_overrides": property_overrides or {}},
            )
            return res
        if query:
            return await self.call_tool("bpy_api_lookup", {"query": query})
        raise ValueError("Provide either 'query' (e.g. 'bpy.ops.mesh.primitive_cube_add') or 'node_type' (e.g. 'ShaderNodeMix').")

    async def export_to_workspace(
        self,
        sandbox: PathSandbox,
        *,
        filepath: str,
        format: str = "glb",
        object_names: list[str] | None = None,
        selection_only: bool = False,
        apply_modifiers: bool = True,
    ) -> dict[str, Any]:
        """Export scene or objects from live Blender to a sandbox-verified GLB/FBX path."""
        fmt = (format or "glb").lower().strip()
        if fmt not in ("glb", "fbx"):
            raise ValueError(f"Unsupported export format '{format}'. Use 'glb' or 'fbx'.")
        resolved = sandbox.resolve(filepath, must_exist=False)
        resolved.path_real.parent.mkdir(parents=True, exist_ok=True)
        params: dict[str, Any] = {
            "filepath": str(resolved.path_real),
            "format": fmt,
            "selection_only": bool(selection_only),
            "apply_modifiers": bool(apply_modifiers),
        }
        if object_names:
            params["object_names"] = list(object_names)
        raw = await self.call_tool("export_scene", params)
        exists = resolved.path_real.is_file()
        size_bytes = resolved.path_real.stat().st_size if exists else 0
        return {
            "virtual_path": resolved.virtual_path,
            "format": fmt,
            "exists": exists,
            "size_bytes": size_bytes,
            "result": raw,
        }

    async def capture_viewport_image(
        self,
        max_size: int = 1280,
        camera_name: str | None = None,
        shading: str = "solid",
        mode: str = "viewport",
        target: list[str] | None = None,
    ) -> tuple[dict[str, Any], str | None, str | None]:
        """Capture viewport, camera, or 4-angle contact sheet from live Blender as MCP ImageContent."""
        cfg = self._require_enabled()
        host, port, explicit_tcp, use_tcp = self._should_use_tcp(cfg.blender_live.mcp_url)
        norm_mode = (mode or "viewport").lower().strip()
        norm_shading = (shading or "solid").lower().strip()
        clamped_size = max(256, min(int(max_size), 2048))

        if not use_tcp:
            args: dict[str, Any] = {"mode": norm_mode, "shading": norm_shading, "max_size": clamped_size}
            if camera_name:
                args["camera_name"] = camera_name
            if target:
                args["target"] = list(target)
            raw = await self.call_tool("look", args)
            b64, mime = _extract_mcp_image(raw)
            if b64 and self._state:
                try:
                    self._state.add_image_bytes(len(base64.b64decode(b64)))
                except Exception:
                    pass
            return {"protocol": "http", "mode": norm_mode, "shading": norm_shading, "result": raw}, b64, mime

        tmp_fd, tmp_name = tempfile.mkstemp(prefix="ubmcp_bld_view_", suffix=".png")
        os.close(tmp_fd)
        tmp_path = Path(tmp_name)
        tile_paths: list[Path] = []
        try:
            # Fast path: standard viewport solid grab uses native GPUOffScreen.draw_view3d
            if norm_mode == "viewport" and norm_shading in ("solid", "") and not camera_name and not target:
                res = await self._tcp_command(
                    host,
                    port,
                    "get_viewport_screenshot",
                    {"filepath": str(tmp_path), "max_size": clamped_size, "format": "png"},
                    timeout_sec=cfg.blender_live.timeout_sec,
                )
            else:
                # Rich path: camera / 4-angle contact sheet / rendered / material / wireframe / xray
                script = _build_tcp_look_script(
                    out_path=str(tmp_path),
                    mode=norm_mode,
                    shading=norm_shading,
                    camera_name=camera_name,
                    target=target,
                    max_size=clamped_size,
                )
                res = await self._tcp_command(
                    host,
                    port,
                    "execute_code",
                    {"code": script},
                    timeout_sec=cfg.blender_live.timeout_sec,
                )
                # If angles mode produced 4 tiles, stitch into 2x2 grid into tmp_path
                stdout_txt = ""
                if isinstance(res, dict):
                    inner = res.get("result")
                    if isinstance(inner, dict):
                        stdout_txt = str(inner.get("result") or inner.get("stdout") or "")
                    elif isinstance(inner, str):
                        stdout_txt = inner
                for line in stdout_txt.splitlines():
                    if line.startswith("UBMCP_TILES:"):
                        raw_tiles = json.loads(line[len("UBMCP_TILES:") :])
                        tile_paths = [Path(p) for p in raw_tiles if Path(p).is_file()]
                        if tile_paths:
                            imgs = [Image.open(p).convert("RGB") for p in tile_paths]
                            try:
                                tw, th = imgs[0].size
                                grid = Image.new("RGB", (tw * 2, th * 2), (24, 26, 30))
                                positions = [(0, 0), (tw, 0), (0, th), (tw, th)]
                                for im, pos in zip(imgs, positions):
                                    grid.paste(im.resize((tw, th)), pos)
                                grid.save(tmp_path, format="PNG")
                            finally:
                                for im in imgs:
                                    im.close()
                        break

            if isinstance(res, dict) and res.get("status") == "error":
                return {"protocol": "tcp", "mode": norm_mode, "shading": norm_shading, "result": res}, None, None

            if tmp_path.is_file() and tmp_path.stat().st_size > 0:
                with Image.open(tmp_path) as im:
                    w, h = im.size
                raw_bytes = tmp_path.read_bytes()
                if self._state:
                    self._state.add_image_bytes(len(raw_bytes))
                return (
                    {
                        "protocol": "tcp",
                        "mode": norm_mode,
                        "shading": norm_shading,
                        "returned_size": [w, h],
                        "bytes": len(raw_bytes),
                        "result": res,
                    },
                    base64.b64encode(raw_bytes).decode("ascii"),
                    "image/png",
                )
            return {"protocol": "tcp", "mode": norm_mode, "shading": norm_shading, "result": res}, None, None
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            for tp in tile_paths:
                try:
                    tp.unlink(missing_ok=True)
                except OSError:
                    pass
