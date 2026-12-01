"""v0.1.6 regression tests for modern Blender Live v2.1 TCP & generic HTTP Streamable MCP bridge."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import re
import socket
from pathlib import Path

import pytest
import uvicorn
from PIL import Image
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from unity_blender_mcp.config import AppConfig, BlenderLiveConfig, SecurityConfig, ServerConfig
from unity_blender_mcp.security import AccessGuard, PathSandbox, ReadOnlyError, SecurityError
from unity_blender_mcp.state import RuntimeState
from unity_blender_mcp.tools.blender_live import BlenderLiveBridge


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _png_bytes(color: tuple[int, int, int] = (40, 180, 120), size: tuple[int, int] = (64, 64)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


@pytest.mark.asyncio
async def test_blender_live_v21_tcp_ping_api_lookup_export_and_angles_stitch(tmp_path: Path) -> None:
    """Verify mcp-for-blender v2.1 TCP protocol: ping, get_addon_info, api_lookup, sandboxed export, 2x2 angles look."""
    received_cmds: list[str] = []

    async def handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw = await reader.read(65536)
            req = json.loads(raw.decode("utf-8"))
            ctype = req.get("type")
            params = req.get("params") or {}
            received_cmds.append(str(ctype))

            if ctype == "ping":
                resp = {"status": "success", "result": {"pong": True}}
            elif ctype == "get_addon_info":
                resp = {
                    "status": "success",
                    "result": {
                        "name": "MCP for Blender",
                        "addon_version": [2, 1],
                        "protocol_version": 2,
                        "capabilities": ["ping", "get_scene_info", "get_object_info", "bpy_api_lookup", "describe_node_type", "export_scene"],
                    },
                }
            elif ctype == "get_object_info":
                resp = {"status": "success", "result": {"name": params.get("name"), "type": "MESH", "location": [0, 0, 1]}}
            elif ctype == "bpy_api_lookup":
                resp = {"status": "success", "result": {"query": params.get("query"), "type": "operator"}}
            elif ctype == "describe_node_type":
                resp = {"status": "success", "result": {"bl_idname": params.get("bl_idname"), "inputs": ["Factor", "A", "B"]}}
            elif ctype == "export_scene":
                out_fp = Path(params["filepath"])
                out_fp.write_bytes(b"glTF-MOCK-BINARY")
                resp = {"status": "success", "result": {"filepath": str(out_fp), "format": params.get("format")}}
            elif ctype == "execute_code":
                # Simulate 4 rendered tiles written by the self-restoring angles script
                code = str(params.get("code", ""))
                m = re.search(r'"out_path":\s*"([^"]+)"', code)
                assert m is not None
                out_base = m.group(1)
                tile_paths = []
                colors = [(220, 60, 60), (60, 220, 60), (60, 60, 220), (220, 180, 40)]
                for idx, col in enumerate(colors):
                    tp = Path(f"{out_base}.tile{idx}.png")
                    tp.write_bytes(_png_bytes(col, (32, 32)))
                    tile_paths.append(str(tp))
                resp = {"status": "success", "result": {"result": "UBMCP_TILES:" + json.dumps(tile_paths)}}
            else:
                resp = {"status": "error", "message": f"unknown {ctype}"}

            writer.write(json.dumps(resp).encode("utf-8"))
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    srv = await asyncio.start_server(handle_client, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]

    cfg = AppConfig(
        security=SecurityConfig(allowed_roots={"workspace": str(tmp_path)}),
        blender_live=BlenderLiveConfig(enabled=True, mcp_url=f"tcp://127.0.0.1:{port}", timeout_sec=10.0),
    )
    state = RuntimeState()
    bridge = BlenderLiveBridge(lambda: cfg, state)
    sandbox = PathSandbox(cfg.security.allowed_roots)

    try:
        # 1. Lightweight ping + addon info probe
        health = await bridge.probe_health()
        assert health["online"] is True
        assert health["protocol"] == "tcp"
        assert state.snapshot().blender.live_scene == "v2.1"

        # 2. list_tools exposes v2.1 capabilities
        listed = await bridge.list_tools()
        assert listed["protocol"] == "tcp"
        assert "export_scene" in listed["capabilities"]

        # 3. Object info + API lookup + Node schema
        obj = await bridge.call_tool("get_object_info", {"name": "HeroCube"})
        assert obj["result"]["name"] == "HeroCube"
        api_res = await bridge.api_lookup(query="bpy.ops.mesh.primitive_cube_add")
        assert api_res["result"]["type"] == "operator"
        node_res = await bridge.api_lookup(node_type="ShaderNodeMix", property_overrides={"data_type": "RGBA"})
        assert "A" in node_res["result"]["inputs"]

        # 4. Sandboxed export_to_workspace writes GLB and blocks path escape
        exp = await bridge.export_to_workspace(sandbox, filepath="@workspace/exports/hero.glb", format="glb")
        assert exp["exists"] is True
        assert exp["size_bytes"] == len(b"glTF-MOCK-BINARY")
        assert (tmp_path / "exports" / "hero.glb").is_file()

        with pytest.raises(SecurityError):
            await bridge.export_to_workspace(sandbox, filepath="@workspace/../../escape.glb", format="glb")

        # 5. Multi-angle look stitches 4 tiles (32x32 each -> 64x64) and returns PNG ImageContent
        meta, b64, mime = await bridge.capture_viewport_image(mode="angles", shading="material", target=["HeroCube"], max_size=512)
        assert mime == "image/png"
        assert b64 is not None
        assert meta["returned_size"] == [64, 64]
        with Image.open(io.BytesIO(base64.b64decode(b64))) as stitched:
            assert stitched.size == (64, 64)
        assert "ping" in received_cmds
    finally:
        srv.close()
        await srv.wait_closed()


@pytest.mark.asyncio
async def test_blender_live_http_streamable_mcp_discovery_and_generic_call() -> None:
    """Verify generic HTTP Streamable MCP bridge (e.g. blender-mcp-bridge) tools/list + tools/call + ImageContent."""
    port = _free_port()
    sample_b64 = base64.b64encode(_png_bytes((20, 90, 200), (48, 48))).decode("ascii")
    app = Starlette()

    async def mcp_endpoint(request: Request) -> Response:
        body = await request.json()
        method = body.get("method")
        rpc_id = body.get("id", 1)
        if method == "initialize":
            return JSONResponse(
                {"jsonrpc": "2.0", "id": rpc_id, "result": {"protocolVersion": "2025-03-26", "capabilities": {}}},
                headers={"Mcp-Session-Id": "sess-bridge-1"},
            )
        if method == "tools/list":
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "result": {
                        "tools": [
                            {"name": "create_mesh", "description": "Create typed mesh"},
                            {"name": "render_preview", "description": "Render preview image"},
                        ]
                    },
                }
            )
        if method == "tools/call":
            params = body.get("params") or {}
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "result": {
                        "content": [
                            {"type": "text", "text": json.dumps({"called": params.get("name")})},
                            {"type": "image", "data": sample_b64, "mimeType": "image/png"},
                        ]
                    },
                }
            )
        return JSONResponse({"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32601, "message": "unknown"}})

    app.add_route("/mcp/", mcp_endpoint, methods=["POST"])
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    srv_task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.02)

    try:
        cfg = AppConfig(
            blender_live=BlenderLiveConfig(enabled=True, mcp_url=f"http://127.0.0.1:{port}/mcp/", timeout_sec=10.0)
        )
        state = RuntimeState()
        bridge = BlenderLiveBridge(lambda: cfg, state)

        health = await bridge.probe_health()
        assert health["online"] is True
        assert health["protocol"] == "http"
        assert health["tool_count"] == 2
        assert "HTTP (2 tools)" in state.snapshot().blender.live_scene

        listed = await bridge.list_tools()
        assert listed["protocol"] == "http"
        assert listed["count"] == 2
        assert [t["name"] for t in listed["tools"]] == ["create_mesh", "render_preview"]

        raw, b64, mime = await bridge.call_generic("render_preview", {"samples": 8})
        assert b64 == sample_b64
        assert mime == "image/png"
        assert raw["result"]["content"][0]["type"] == "text"
    finally:
        server.should_exit = True
        await srv_task


def test_blender_live_readonly_guard_rules() -> None:
    cfg = AppConfig(server=ServerConfig(read_only=True))
    guard = AccessGuard(lambda: cfg)

    # Read-only inspection tools remain permitted
    for ro_tool in (
        "blender_live_list_tools",
        "blender_live_get_scene_info",
        "blender_live_get_object_info",
        "blender_live_api_lookup",
        "blender_live_look",
    ):
        guard.check_tool_allowed(ro_tool, {})

    # Mutating tools are blocked in Read-Only mode
    for mut_tool in ("blender_live_execute", "blender_live_export", "blender_live_call"):
        with pytest.raises(ReadOnlyError):
            guard.check_tool_allowed(mut_tool, {})
