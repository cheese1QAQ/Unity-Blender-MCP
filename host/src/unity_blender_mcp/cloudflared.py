"""Cloudflare Tunnel (cloudflared.exe) subprocess manager with Quick & Named Tunnel support."""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import time
from typing import Callable

from .config import AppConfig, expand_env_path
from .jobs import kill_process_tree
from .state import RuntimeState

_QUICK_URL_RE = re.compile(r"(https://[a-zA-Z0-9-]+\.trycloudflare\.com)")


class CloudflaredManager:
    """Spawns and monitors cloudflared tunnel process and extracts public MCP URL."""

    def __init__(
        self,
        get_config: Callable[[], AppConfig],
        state: RuntimeState,
    ) -> None:
        self._get_config = get_config
        self._state = state
        self._stop_event = asyncio.Event()
        self._runner_task: asyncio.Task[None] | None = None
        self._proc: asyncio.subprocess.Process | None = None
        self._restarts = 0

    async def start(self) -> None:
        if self._runner_task is not None and not self._runner_task.done():
            return
        self._stop_event.clear()
        self._runner_task = asyncio.create_task(self._run_loop(), name="cloudflared-manager")

    async def stop(self) -> None:
        self._stop_event.set()
        if self._proc and self._proc.pid:
            kill_process_tree(self._proc.pid)
        if self._runner_task is not None:
            self._runner_task.cancel()
            try:
                await self._runner_task
            except asyncio.CancelledError:
                pass
            self._runner_task = None
        self._proc = None
        self._state.update_tunnel(state="disconnected", clear_rtt=True)

    def _resolve_executable(self, raw_exe: str) -> str | None:
        expanded = expand_env_path(raw_exe.strip())
        if not expanded:
            expanded = "cloudflared"
        if os.path.isfile(expanded):
            return expanded
        return shutil.which(expanded)

    async def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            cfg = self._get_config()
            cf = cfg.tunnel.cloudflare
            exe = self._resolve_executable(cf.executable)
            if not exe:
                self._state.update_tunnel(
                    mode="cloudflare",
                    state="error",
                    last_error=(
                        f"cloudflared executable '{cf.executable}' not found. "
                        "Install cloudflared or set tunnel.cloudflare.executable in Settings."
                    ),
                )
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=5.0)
                except asyncio.TimeoutError:
                    pass
                continue

            local_origin = f"http://{cfg.server.host}:{cfg.server.port}"
            if cf.token.strip():
                cmd = [exe, "tunnel", "--no-autoupdate", "run", "--token", cf.token.strip()]
                known_public = cf.public_url.strip()
            else:
                cmd = [exe, "tunnel", "--no-autoupdate", "--url", local_origin]
                known_public = ""

            self._state.update_tunnel(
                mode="cloudflare",
                state="connecting",
                public_url=known_public,
                reconnect_count=self._restarts,
                last_error="",
            )

            try:
                creationflags = 0x08000000 if os.name == "nt" else 0
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.STDOUT,
                    **({"creationflags": creationflags} if os.name == "nt" else {}),
                )
                self._proc = proc
                assert proc.stdout is not None
                while not self._stop_event.is_set():
                    raw = await proc.stdout.readline()
                    if not raw:
                        break
                    line = raw.decode("utf-8", errors="replace").strip()
                    if not line:
                        continue
                    m = _QUICK_URL_RE.search(line)
                    if m:
                        pub = f"{m.group(1)}/mcp"
                        self._state.update_tunnel(
                            mode="cloudflare",
                            state="connected",
                            public_url=pub,
                            last_heartbeat_ts=time.time(),
                            last_error="",
                        )
                    elif "Registered tunnel connection" in line or "Connection registered" in line:
                        self._state.update_tunnel(
                            mode="cloudflare",
                            state="connected",
                            public_url=known_public or self._state.snapshot().tunnel.public_url,
                            last_heartbeat_ts=time.time(),
                            last_error="",
                        )

                rc = await proc.wait()
                self._proc = None
                if self._stop_event.is_set():
                    break
                self._restarts += 1
                self._state.update_tunnel(
                    mode="cloudflare",
                    state="disconnected",
                    reconnect_count=self._restarts,
                    last_error=f"cloudflared exited with code {rc} (restarting in 5s)",
                )
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=5.0)
                except asyncio.TimeoutError:
                    pass
            except asyncio.CancelledError:
                if self._proc and self._proc.pid:
                    kill_process_tree(self._proc.pid)
                raise
            except Exception as exc:
                self._restarts += 1
                self._state.update_tunnel(
                    mode="cloudflare",
                    state="error",
                    reconnect_count=self._restarts,
                    last_error=str(exc),
                )
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=5.0)
                except asyncio.TimeoutError:
                    pass
