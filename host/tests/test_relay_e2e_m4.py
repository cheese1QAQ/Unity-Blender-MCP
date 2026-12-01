"""M4 tests: Cloudflared URL extraction + Self-Hosted Relay WSS reverse-tunnel E2E tests."""

from __future__ import annotations

import asyncio
import base64
import json
import socket
import subprocess
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from PIL import Image

from unity_blender_mcp.cloudflared import _QUICK_URL_RE
from unity_blender_mcp.config import AppConfig, ConfigManager
from unity_blender_mcp.mcp_server import MCPHostEngine
from unity_blender_mcp.state import RuntimeState
from unity_blender_mcp.tunnel_client import RelayTunnelClient


def test_cloudflared_quick_url_regex() -> None:
    sample = "2026-12-01T05:00:00Z INF |  https://bright-forest-1234.trycloudflare.com  |"
    m = _QUICK_URL_RE.search(sample)
    assert m is not None
    assert m.group(1) == "https://bright-forest-1234.trycloudflare.com"


def _docker_relay_available() -> bool:
    try:
        res = subprocess.run(
            ["docker", "image", "inspect", "unity-blender-mcp-relay:local"],
            capture_output=True,
            timeout=5,
            check=False,
        )
        return res.returncode == 0
    except Exception:
        return False


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.mark.skipif(not _docker_relay_available(), reason="Docker image unity-blender-mcp-relay:local not built")
async def test_relay_docker_end_to_end_large_image_and_async_job(tmp_path: Path) -> None:
    """Full E2E: Remote MCP Client -> Go Relay (Docker) -> WSS Tunnel -> Host -> image_inspect (large) & async job."""
    relay_port = _free_port()
    host_port = _free_port()
    host_token = "e2e-host-secret-token"
    client_token = "e2e-client-bearer-token"
    container_name = f"ubmcp-relay-e2e-{relay_port}"

    # 1. Start Go Relay container
    proc = subprocess.run(
        [
            "docker", "run", "-d", "--rm",
            "--name", container_name,
            "-p", f"127.0.0.1:{relay_port}:8080",
            "-e", f"RELAY_HOST_TOKEN={host_token}",
            "-e", f"RELAY_CLIENT_TOKEN={client_token}",
            "-e", "RELAY_HEARTBEAT_SEC=5",
            "unity-blender-mcp-relay:local",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert proc.returncode == 0

    root_ws = tmp_path / "ws"
    root_ws.mkdir()
    # Create a large noisy 2200x1400 image so JPEG > 400KB (tests multi-chunk res_chunk transfer!)
    rng_bytes = bytes((i * 37 + (i // 2200) * 19) % 256 for i in range(2200 * 1400 * 3))
    big_img = Image.frombytes("RGB", (2200, 1400), rng_bytes)
    big_img.save(root_ws / "render_2k.png")
    (root_ws / "slow_task.py").write_text(
        "import time\nprint('STEP_1', flush=True)\ntime.sleep(0.3)\nprint('STEP_2_DONE', flush=True)\n",
        encoding="utf-8",
    )

    cfg = AppConfig()
    cfg.server.host = "127.0.0.1"
    cfg.server.port = host_port
    cfg.server.bearer_token = client_token
    cfg.security.allowed_roots = {"ws": str(root_ws)}
    cfg.compute.job_log_dir = str(tmp_path / "job_logs")
    cfg.tunnel.mode = "relay"
    cfg.tunnel.relay.ws_url = f"ws://127.0.0.1:{relay_port}/ws/host"
    cfg.tunnel.relay.public_url = f"http://127.0.0.1:{relay_port}/mcp"
    cfg.tunnel.relay.host_token = host_token
    cfg.tunnel.relay.host_id = "e2e-win-01"
    cfg.tunnel.relay.heartbeat_sec = 5.0

    mgr = ConfigManager(cfg, tmp_path / "config.toml")
    state = RuntimeState()
    engine = MCPHostEngine(mgr, state, base_dir=tmp_path)
    app = engine.build_asgi_app()

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", host_port))
    sock.listen(5)
    uv_srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=host_port, log_level="error"))
    srv_task = asyncio.create_task(uv_srv.serve(sockets=[sock]))
    tunnel_cli = RelayTunnelClient(mgr.get, state)

    def _parse(resp: httpx.Response) -> dict[str, Any]:
        if "text/event-stream" in resp.headers.get("content-type", ""):
            for ln in reversed(resp.text.splitlines()):
                if ln.startswith("data:"):
                    return json.loads(ln[5:].strip())
        return resp.json()

    try:
        # Wait for Relay /healthz to come up
        relay_base = f"http://127.0.0.1:{relay_port}"
        async with httpx.AsyncClient(timeout=15.0) as client:
            for _ in range(30):
                try:
                    hz = await client.get(f"{relay_base}/healthz")
                    if hz.status_code == 200:
                        break
                except Exception:
                    await asyncio.sleep(0.15)

            # Before host connects: host_online == False, /mcp returns 503
            hz0 = (await client.get(f"{relay_base}/healthz")).json()
            assert hz0["host_online"] is False

            # Start outbound WSS tunnel client
            await tunnel_cli.start()
            for _ in range(40):
                hz1 = (await client.get(f"{relay_base}/healthz")).json()
                if hz1["host_online"]:
                    break
                await asyncio.sleep(0.15)
            assert hz1["host_online"] is True
            assert state.snapshot().tunnel.state == "connected"

            # Unauthenticated /mcp rejected at Relay edge with 401
            bad_auth = await client.post(
                f"{relay_base}/mcp",
                json={"jsonrpc": "2.0", "id": 1, "method": "initialize"},
            )
            assert bad_auth.status_code == 401

            headers = {
                "Authorization": f"Bearer {client_token}",
                "Content-Type": "application/json",
                "Accept": "application/json, text/event-stream",
            }
            # MCP initialize through Go Relay -> WSS -> Host
            init_r = await client.post(
                f"{relay_base}/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {},
                        "clientInfo": {"name": "remote-e2e", "version": "1.0"},
                    },
                },
            )
            assert init_r.status_code == 200
            if "mcp-session-id" in init_r.headers:
                headers["Mcp-Session-Id"] = init_r.headers["mcp-session-id"]

            await client.post(
                f"{relay_base}/mcp",
                headers=headers,
                json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            )

            # Call image_inspect over Relay with large PNG -> multi-chunk Base64 ImageContent
            img_r = await client.post(
                f"{relay_base}/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "image_inspect",
                        "arguments": {"path": "@ws/render_2k.png", "max_dim": 1600, "format": "png"},
                    },
                },
            )
            assert img_r.status_code == 200
            blocks = _parse(img_r)["result"]["content"]
            img_block = next(b for b in blocks if b["type"] == "image")
            decoded_bytes = base64.b64decode(img_block["data"])
            assert len(decoded_bytes) > 50_000

            # Submit async_job python_run_script over Relay and poll job_status + job_logs
            sub_r = await client.post(
                f"{relay_base}/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "python_run_script",
                        "arguments": {"script_path": "@ws/slow_task.py", "async_job": True},
                    },
                },
            )
            assert sub_r.status_code == 200
            job_payload = json.loads(_parse(sub_r)["result"]["content"][0]["text"])
            job_id = job_payload["job_id"]

            status_data: dict[str, Any] = {}
            for _ in range(30):
                st_r = await client.post(
                    f"{relay_base}/mcp",
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 4,
                        "method": "tools/call",
                        "params": {"name": "job_status", "arguments": {"job_id": job_id}},
                    },
                )
                status_data = json.loads(_parse(st_r)["result"]["content"][0]["text"])
                if status_data["status"] == "succeeded":
                    break
                await asyncio.sleep(0.15)
            assert status_data["status"] == "succeeded"

            logs_r = await client.post(
                f"{relay_base}/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {"name": "job_logs", "arguments": {"job_id": job_id, "tail_lines": 50}},
                },
            )
            logs_data = json.loads(_parse(logs_r)["result"]["content"][0]["text"])
            assert any("STEP_2_DONE" in ln for ln in logs_data["lines"])
    finally:
        await tunnel_cli.stop()
        uv_srv.should_exit = True
        await srv_task
        sock.close()
        subprocess.run(["docker", "rm", "-f", container_name], capture_output=True, check=False)
