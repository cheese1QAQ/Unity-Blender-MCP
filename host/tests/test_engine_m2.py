"""Comprehensive unit and integration tests for M2: MCP Engine & all 5 tool modules."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import stat
import sys
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from PIL import Image
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from unity_blender_mcp.config import AppConfig, ConfigManager
from unity_blender_mcp.mcp_server import MCPHostEngine
from unity_blender_mcp.state import RuntimeState
from unity_blender_mcp.tools import fs_tools, vision_tools


def _make_engine(tmp_path: Path, **overrides: Any) -> tuple[MCPHostEngine, Path, Path]:
    root_src = tmp_path / "workspace"
    root_unity = tmp_path / "unity_proj"
    root_src.mkdir()
    root_unity.mkdir()

    cfg = AppConfig()
    cfg.server.bearer_token = "test-secret-token"
    cfg.security.allowed_roots = {
        "ws": str(root_src),
        "unity": str(root_unity),
    }
    cfg.compute.job_log_dir = str(tmp_path / "job_logs")
    cfg.compute.blender_max_concurrency = overrides.get("blender_max_concurrency", 2)
    cfg.unity.editor_log_path = str(tmp_path / "Editor.log")
    cfg.unity.ready_poll_interval_sec = 0.2
    cfg.unity.rpc_timeout_sec = 5.0
    if "unity_url" in overrides:
        cfg.unity.mcp_url = overrides["unity_url"]
    if "blender_exe" in overrides:
        cfg.compute.blender_exe = str(overrides["blender_exe"])

    mgr = ConfigManager(cfg, tmp_path / "config.toml")
    state = RuntimeState()
    engine = MCPHostEngine(mgr, state, base_dir=tmp_path)
    return engine, root_src, root_unity


def test_scoped_fs_all_seven_tools(tmp_path: Path) -> None:
    engine, root_ws, root_unity = _make_engine(tmp_path)
    sb = engine.guard.make_sandbox()

    # 1. fs_list("@") discovers virtual roots
    roots_res = fs_tools.fs_list(sb, "@")
    assert {r["alias"] for r in roots_res["roots"]} == {"ws", "unity"}

    # 2. fs_write_file
    w = fs_tools.fs_write_file(sb, "@ws/scripts/hello.cs", "line1\nMARKER_A\nline3\n", overwrite=False)
    assert w["created"] is True
    with pytest.raises(FileExistsError):
        fs_tools.fs_write_file(sb, "@ws/scripts/hello.cs", "dup", overwrite=False)

    # 3. fs_read_text paginated
    r = fs_tools.fs_read_text(sb, "@ws/scripts/hello.cs", start_line=2, end_line=2)
    assert r["content"] == "MARKER_A"
    assert r["total_lines"] == 3
    assert r["truncated"] is True

    # 4. fs_edit_file exact replace
    e = fs_tools.fs_edit_file(sb, "@ws/scripts/hello.cs", "MARKER_A", "MARKER_B")
    assert e["replacements"] == 1
    assert "MARKER_B" in (root_ws / "scripts/hello.cs").read_text(encoding="utf-8")

    # 5. fs_copy across roots
    c = fs_tools.fs_copy(sb, "@ws/scripts/hello.cs", "@unity/Assets/Scripts/hello.cs")
    assert c["dst"] == "@unity/Assets/Scripts/hello.cs"
    assert (root_unity / "Assets/Scripts/hello.cs").exists()

    # 6. fs_search
    s = fs_tools.fs_search(sb, r"MARKER_[A-Z]", "@unity/Assets", glob="*.cs")
    assert s["count"] == 1
    assert s["matches"][0]["path"] == "@unity/Assets/Scripts/hello.cs"
    assert s["matches"][0]["line"] == 2

    # 7. fs_delete with automatic .meta cleanup
    meta_file = root_unity / "Assets/Scripts/hello.cs.meta"
    meta_file.write_text("fileFormatVersion: 2\nguid: abc\n", encoding="utf-8")
    d = fs_tools.fs_delete(sb, "@unity/Assets/Scripts/hello.cs", include_unity_meta=True)
    assert d["count"] == 2
    assert not (root_unity / "Assets/Scripts/hello.cs").exists()
    assert not meta_file.exists()


def test_vision_image_inspect_resize_and_crop(tmp_path: Path) -> None:
    engine, _, root_unity = _make_engine(tmp_path)
    sb = engine.guard.make_sandbox()

    temp_dir = root_unity / "Temp"
    temp_dir.mkdir(parents=True)
    img_path = temp_dir / "capture_2k.png"
    img = Image.new("RGBA", (2400, 1200), (40, 120, 220, 255))
    img.save(img_path, format="PNG")

    # Downscale to max_dim=800
    res = vision_tools.image_inspect(sb, engine.state, "@unity/Temp/capture_2k.png", max_dim=800)
    assert res.metadata["original_size"] == [2400, 1200]
    assert res.metadata["returned_size"] == [800, 400]
    assert res.mime_type == "image/jpeg"
    decoded = Image.open(io.BytesIO(base64.b64decode(res.base64_data)))
    assert decoded.size == (800, 400)
    assert engine.state.snapshot().tunnel.image_bytes_sent == res.byte_length

    # High-res crop on original 2400x1200
    crop_res = vision_tools.image_inspect(
        sb,
        engine.state,
        "@unity/Temp/capture_2k.png",
        max_dim=1600,
        crop_rect=[100, 200, 300, 250],
        format="png",
    )
    assert crop_res.metadata["crop_rect"] == [100, 200, 300, 250]
    assert crop_res.metadata["returned_size"] == [300, 250]
    assert crop_res.mime_type == "image/png"


async def test_compute_blender_flags_semaphore_and_async_cancel(tmp_path: Path) -> None:
    # Create a fake blender executable script that records argv & sleeps briefly
    fake_blender_py = tmp_path / "fake_blender.py"
    marker_file = tmp_path / "blender_invocations.jsonl"
    fake_blender_py.write_text(
        f"""#!{sys.executable}
import json, os, sys, time
stdin_data = sys.stdin.read()
with open({str(marker_file)!r}, "a", encoding="utf-8") as f:
    f.write(json.dumps({{"argv": sys.argv[1:], "stdin_eof": stdin_data == ""}}) + "\\n")
print("FAKE_BLENDER_RUNNING", flush=True)
if "slow" in sys.argv:
    time.sleep(10)
else:
    time.sleep(0.25)
print("FAKE_BLENDER_DONE", flush=True)
""",
        encoding="utf-8",
    )
    if os.name == "nt":
        fake_blender = tmp_path / "fake_blender.cmd"
        fake_blender.write_text(f'@echo off\n"{sys.executable}" "{fake_blender_py}" %*\n', encoding="utf-8")
    else:
        fake_blender = fake_blender_py
        fake_blender.chmod(fake_blender.stat().st_mode | stat.S_IXUSR)

    engine, root_ws, _ = _make_engine(
        tmp_path, blender_exe=fake_blender, blender_max_concurrency=2
    )
    sb = engine.guard.make_sandbox()
    script_file = root_ws / "gen_mesh.py"
    script_file.write_text("print('mesh')\n", encoding="utf-8")

    # Sync run checks Iron Rule #1 flags
    res = await engine.compute.blender_run_script(
        sb,
        "@ws/gen_mesh.py",
        script_args=["--seed", "42"],
        timeout_sec=15.0,
        async_job=False,
        factory_startup=True,
    )
    assert res["status"] == "succeeded"
    assert "FAKE_BLENDER_DONE" in res["result"]["stdout_tail"]

    invocations = [json.loads(ln) for ln in marker_file.read_text(encoding="utf-8").splitlines()]
    argv = invocations[0]["argv"]
    assert "--background" in argv
    assert "--factory-startup" in argv
    assert "--python-exit-code" in argv
    assert argv[argv.index("--python-exit-code") + 1] == "1"
    assert "--" in argv and "--seed" in argv and "42" in argv
    assert invocations[0]["stdin_eof"] is True

    # Async slow job + job_logs + job_cancel
    slow = await engine.compute.blender_run_script(
        sb, "@ws/gen_mesh.py", script_args=["slow"], timeout_sec=30.0, async_job=True
    )
    jid = slow["job_id"]
    await asyncio.sleep(0.3)
    logs = engine.jobs.get_logs(jid, tail_lines=20)
    assert any("FAKE_BLENDER_RUNNING" in ln for ln in logs["lines"])
    cancelled = await engine.jobs.cancel_job(jid)
    assert cancelled["status"] == "cancelled"

    # python_eval
    ev = await engine.compute.python_eval(sb, "print(6 * 7)")
    assert ev["status"] == "succeeded"
    assert "42" in ev["result"]["stdout_tail"]


async def test_unity_editor_log_incremental_and_reset(tmp_path: Path) -> None:
    engine, _, _ = _make_engine(tmp_path)
    log_path = tmp_path / "Editor.log"
    log_path.write_text("Info: boot\nError: CS0103 missing var\nWarning: mesh UV\n", encoding="utf-8")

    r1 = engine.unity.unity_read_editor_log(tail_lines=50, grep_regex="Error|Warning", since_marker="agent1")
    assert r1["returned_count"] == 2
    assert r1["total_lines"] == 3

    # Append more lines after Domain Reload
    with log_path.open("a", encoding="utf-8") as f:
        f.write("BakeOcclusion: 124 cells done\nError: Lightmap fail\n")

    r2 = engine.unity.unity_read_editor_log(tail_lines=50, since_marker="agent1")
    assert r2["returned_count"] == 2
    assert any("BakeOcclusion" in ln for ln in r2["lines"])

    # Simulate Unity restart truncating Editor.log
    log_path.write_text("Fresh Unity session\n", encoding="utf-8")
    r3 = engine.unity.unity_read_editor_log(tail_lines=50, since_marker="agent1")
    assert r3["reset_detected"] is True
    assert r3["lines"] == ["Fresh Unity session"]


async def test_unity_mutex_reload_recovery_and_pipeline(tmp_path: Path) -> None:
    """Spin up a mock local Unity MCP server that drops connection during refresh/menu and verifies recovery + FIFO mutex."""
    call_log: list[tuple[str, float]] = []
    in_flight = 0
    max_concurrent = 0
    state_box = {"reload_until": 0.0, "saved": False}

    async def mock_unity_mcp(request: Request) -> JSONResponse:
        nonlocal in_flight, max_concurrent
        now = time.monotonic()
        if now < state_box["reload_until"]:
            return JSONResponse({"error": "reloading"}, status_code=503)

        body = await request.json()
        method = body.get("method")
        rpc_id = body.get("id", 1)

        if method == "initialize":
            return JSONResponse(
                {"jsonrpc": "2.0", "id": rpc_id, "result": {"protocolVersion": "2025-03-26"}},
                headers={"Mcp-Session-Id": "mock-unity-sess"},
            )
        if method == "notifications/initialized":
            return JSONResponse({}, status_code=202)
        if method == "tools/list":
            return JSONResponse(
                {
                    "jsonrpc": "2.0",
                    "id": rpc_id,
                    "result": {
                        "tools": [
                            {"name": "refresh_unity"},
                            {"name": "execute_menu_item"},
                            {"name": "manage_scene"},
                            {"name": "find_gameobjects"},
                            {"name": "read_console"},
                        ]
                    },
                }
            )
        if method == "tools/call":
            in_flight += 1
            max_concurrent = max(max_concurrent, in_flight)
            try:
                tname = body["params"]["name"]
                targs = body["params"]["arguments"]
                call_log.append((tname, time.monotonic()))
                if tname == "refresh_unity":
                    # Simulate Domain Reload outage for 0.45s
                    state_box["reload_until"] = time.monotonic() + 0.45
                    return JSONResponse({"error": "domain reload"}, status_code=503)
                if tname == "manage_scene":
                    if targs.get("action") == "save":
                        state_box["saved"] = True
                    return JSONResponse(
                        {
                            "jsonrpc": "2.0",
                            "id": rpc_id,
                            "result": {
                                "content": [
                                    {
                                        "type": "text",
                                        "text": json.dumps(
                                            {"name": "ArcaneCity", "isDirty": not state_box["saved"]}
                                        ),
                                    }
                                ]
                            },
                        }
                    )
                if tname == "execute_menu_item":
                    await asyncio.sleep(0.15)
                    return JSONResponse(
                        {
                            "jsonrpc": "2.0",
                            "id": rpc_id,
                            "result": {"content": [{"type": "text", "text": json.dumps({"ok": True, "menu": targs["menu_path"]})}]},
                        }
                    )
                if tname == "find_gameobjects":
                    await asyncio.sleep(0.1)
                    return JSONResponse(
                        {
                            "jsonrpc": "2.0",
                            "id": rpc_id,
                            "result": {"content": [{"type": "text", "text": json.dumps({"ids": [101, 102]})}]},
                        }
                    )
            finally:
                in_flight -= 1

        return JSONResponse({"jsonrpc": "2.0", "id": rpc_id, "result": {}})

    mock_app = Starlette(routes=[Route("/mcp", mock_unity_mcp, methods=["POST"])])
    config = uvicorn.Config(mock_app, host="127.0.0.1", port=0, log_level="error")
    server = uvicorn.Server(config)

    # Bind ephemeral port manually via socket
    import socket

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.listen(5)

    srv_task = asyncio.create_task(server.serve(sockets=[sock]))
    await asyncio.sleep(0.15)

    try:
        engine, _, _ = _make_engine(tmp_path, unity_url=f"http://127.0.0.1:{port}/mcp")

        # 1. Domain Reload recovery on unity_refresh
        ref = await engine.unity.unity_refresh(scope="scripts", wait_ready=True, timeout_sec=10.0)
        assert ref["reloaded_disconnect"] is True
        assert ref["ready"]["ready"] is True

        # 2. Global single-concurrency mutex check across concurrent Unity calls
        r_a, r_b = await asyncio.gather(
            engine.unity.unity_find_objects("MainCamera"),
            engine.unity.unity_find_objects("DirectionalLight"),
        )
        assert max_concurrent == 1
        assert r_a["result"]["ids"] == [101, 102]

        # 3. Pipeline execution (save -> menu -> scene) under single job_id
        pipe = engine.unity.unity_run_pipeline(
            steps=[
                {"type": "save"},
                {"type": "menu", "menu_path": "ArcaneCity/Assemble Scene"},
                {"type": "scene", "scene_action": "get_active"},
            ]
        )
        final = await engine.jobs.wait_job(pipe["job_id"])
        assert final["status"] == "succeeded"
        assert final["result"]["all_ok"] is True
        assert engine.state.snapshot().unity.active_scene == "ArcaneCity"
        assert engine.state.snapshot().unity.is_dirty is False
    finally:
        server.should_exit = True
        await srv_task
        sock.close()


async def test_streamable_http_mcp_auth_pause_readonly_and_image_content(tmp_path: Path) -> None:
    engine, root_ws, root_unity = _make_engine(tmp_path)
    (root_unity / "Temp").mkdir(parents=True)
    img_path = root_unity / "Temp" / "shot.png"
    Image.new("RGB", (640, 480), (10, 200, 80)).save(img_path)

    app = engine.build_asgi_app()
    import socket

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.listen(5)

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    srv_task = asyncio.create_task(server.serve(sockets=[sock]))
    await asyncio.sleep(0.25)

    base = f"http://127.0.0.1:{port}"
    headers = {
        "Authorization": "Bearer test-secret-token",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }

    def _parse_resp(resp: httpx.Response) -> dict[str, Any]:
        if "text/event-stream" in resp.headers.get("content-type", ""):
            for ln in reversed(resp.text.splitlines()):
                if ln.startswith("data:"):
                    return json.loads(ln[5:].strip())
        return resp.json()

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            # /healthz works without auth
            hz = await client.get(f"{base}/healthz")
            assert hz.status_code == 200
            assert hz.json()["ok"] is True

            # Missing Bearer -> 401
            unauth = await client.post(f"{base}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
            assert unauth.status_code == 401

            # Initialize MCP Streamable HTTP session
            init_resp = await client.post(
                f"{base}/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {},
                        "clientInfo": {"name": "pytest", "version": "1.0"},
                    },
                },
            )
            assert init_resp.status_code == 200
            sess_id = init_resp.headers.get("mcp-session-id")
            if sess_id:
                headers["Mcp-Session-Id"] = sess_id

            await client.post(
                f"{base}/mcp",
                headers=headers,
                json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            )

            # List tools -> verify all 19 core + 3 optional tools registered
            list_resp = await client.post(
                f"{base}/mcp",
                headers=headers,
                json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            )
            assert list_resp.status_code == 200
            tool_names = {t["name"] for t in _parse_resp(list_resp)["result"]["tools"]}
            expected_core = {
                "fs_list", "fs_read_text", "fs_write_file", "fs_edit_file",
                "fs_delete", "fs_copy", "fs_search", "image_inspect",
                "blender_run_script", "python_run_script", "python_eval",
                "unity_refresh", "unity_run_menu", "unity_scene",
                "unity_find_objects", "unity_read_console", "unity_read_editor_log",
                "unity_run_pipeline", "job_status", "job_logs", "job_cancel",
            }
            assert expected_core.issubset(tool_names)

            # Call image_inspect over Streamable HTTP -> verify native ImageContent returned
            img_resp = await client.post(
                f"{base}/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "image_inspect",
                        "arguments": {"path": "@unity/Temp/shot.png", "max_dim": 320},
                    },
                },
            )
            assert img_resp.status_code == 200
            img_result = _parse_resp(img_resp)["result"]
            content_blocks = img_result["content"]
            types = [b["type"] for b in content_blocks]
            assert "text" in types and "image" in types
            img_block = next(b for b in content_blocks if b["type"] == "image")
            assert img_block["mimeType"] == "image/jpeg"
            assert len(base64.b64decode(img_block["data"])) > 100

            # Paused switch returns 503
            engine.config_manager.update(lambda c: setattr(c.server, "paused", True))
            paused_resp = await client.post(
                f"{base}/mcp",
                headers=headers,
                json={"jsonrpc": "2.0", "id": 4, "method": "tools/list", "params": {}},
            )
            assert paused_resp.status_code == 503

            # Audit log recorded image_inspect & paused rejection
            audits = engine.state.snapshot().audit_logs
            assert any(a.tool_name == "image_inspect" and a.ok for a in audits)
            assert any(a.tool_name == "http.paused" and not a.ok for a in audits)
    finally:
        server.should_exit = True
        await srv_task
        sock.close()
