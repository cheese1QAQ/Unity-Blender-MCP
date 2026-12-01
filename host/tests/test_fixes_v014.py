"""Regression tests for v0.1.4 fixes: frozen python_eval, Blender Live TCP bridge, unity_screenshot."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import socket
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from PIL import Image
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from unity_blender_mcp.config import AppConfig, ConfigManager
from unity_blender_mcp.main import _maybe_run_internal_python
from unity_blender_mcp.mcp_server import MCPHostEngine
from unity_blender_mcp.state import RuntimeState
from unity_blender_mcp.tools.blender_live import BlenderLiveBridge


def test_internal_frozen_python_code_and_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rc1 = _maybe_run_internal_python(["--exec-python-code", "print('EVAL_OK', 6 * 7)"])
    assert rc1 == 0
    assert "EVAL_OK 42" in capsys.readouterr().out

    script = tmp_path / "demo.py"
    script.write_text("import sys; print('FILE_OK', sys.argv[1])\n", encoding="utf-8")
    rc2 = _maybe_run_internal_python(["--exec-python-file", str(script), "hello_arg"])
    assert rc2 == 0
    assert "FILE_OK hello_arg" in capsys.readouterr().out


async def test_blender_live_tcp_json_and_http_fallback(tmp_path: Path) -> None:
    """Start a mock raw TCP JSON BlenderMCP server and verify both tcp:// and http:// auto-fallback."""

    async def handle_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            raw = await reader.read(65536)
            req = json.loads(raw.decode("utf-8"))
            ctype = req.get("type")
            if ctype == "get_scene_info":
                resp = {"status": "success", "result": {"name": "LiveScene", "object_count": 3}}
            elif ctype == "execute_code":
                resp = {"status": "success", "result": {"executed": True, "result": "42\n"}}
            else:
                resp = {"status": "error", "message": f"Unknown: {ctype}"}
            writer.write(json.dumps(resp).encode("utf-8"))
            await writer.drain()
        except Exception:
            # Simulates Blender rejecting non-JSON HTTP POST by closing connection or sending JSON error
            writer.write(json.dumps({"status": "error", "message": "Invalid JSON"}).encode("utf-8"))
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(handle_client, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    try:
        state = RuntimeState()
        cfg = AppConfig()
        cfg.blender_live.enabled = True
        # Deliberately pass legacy http:// URL pointing to raw TCP server to verify auto-fallback!
        cfg.blender_live.mcp_url = f"http://127.0.0.1:{port}/mcp"

        bridge = BlenderLiveBridge(lambda: cfg, state)
        res_exec = await bridge.call_tool("execute_blender_code", {"code": "print(42)"})
        assert res_exec["status"] == "success"
        assert res_exec["result"]["executed"] is True

        probe = await bridge.probe_health()
        assert probe["online"] is True
        assert probe["protocol"] == "tcp"
        assert state.snapshot().blender.live_status == "online"
        assert state.snapshot().blender.live_scene == "LiveScene"
    finally:
        server.close()
        await server.wait_closed()


async def test_unity_screenshot_returns_inline_image(tmp_path: Path) -> None:
    buf = io.BytesIO()
    Image.new("RGB", (128, 96), (20, 180, 220)).save(buf, format="PNG")
    fake_b64 = base64.b64encode(buf.getvalue()).decode("ascii")

    async def mock_unity(request: Request) -> JSONResponse:
        body = await request.json()
        method = body.get("method")
        rpc_id = body.get("id", 1)
        if method == "initialize":
            return JSONResponse(
                {"jsonrpc": "2.0", "id": rpc_id, "result": {"protocolVersion": "2025-03-26"}},
                headers={"Mcp-Session-Id": "u-shot"},
            )
        if method == "notifications/initialized":
            return JSONResponse({}, status_code=202)
        if method == "tools/list":
            return JSONResponse(
                {"jsonrpc": "2.0", "id": rpc_id, "result": {"tools": [{"name": "manage_camera"}]}}
            )
        if method == "tools/call":
            assert body["params"]["name"] == "manage_camera"
            assert body["params"]["arguments"]["action"] == "screenshot"
            assert body["params"]["arguments"]["include_image"] is True
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "result": {
                        "content": [
                            {"type": "text", "text": json.dumps({"ok": True})},
                            {"type": "image", "data": fake_b64, "mimeType": "image/png"},
                        ]
                    },
                }
            )
        return JSONResponse({"jsonrpc": "2.0", "id": rpc_id, "result": {}})

    app = Starlette(routes=[Route("/mcp", mock_unity, methods=["POST"])])
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.listen(5)
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    task = asyncio.create_task(srv.serve(sockets=[sock]))
    await asyncio.sleep(0.15)

    try:
        cfg = AppConfig()
        cfg.unity.mcp_url = f"http://127.0.0.1:{port}/mcp"
        cfg.compute.job_log_dir = str(tmp_path / "logs")
        engine = MCPHostEngine(ConfigManager(cfg), RuntimeState(), base_dir=tmp_path)
        meta, b64, mime = await engine.unity.unity_screenshot(max_resolution=640)
        assert meta["source"] == "unity_mcp_inline"
        assert b64 == fake_b64
        assert mime == "image/png"
    finally:
        srv.should_exit = True
        await task
        sock.close()
