"""Background asyncio host runtime bridging uvicorn MCP server, tunnels, and Dear ImGui UI."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import uvicorn

from .config import AppConfig, ConfigManager, generate_token
from .mcp_server import MCPHostEngine
from .state import RuntimeState
from .updater import AppUpdater


class HostRuntime:
    """Runs MCP HTTP server & tunnel clients on a dedicated background asyncio thread."""

    def __init__(
        self,
        config_manager: ConfigManager,
        base_dir: Path | None = None,
    ) -> None:
        self.config_manager = config_manager
        self.base_dir = base_dir or Path.cwd()
        self.state = RuntimeState()
        self.engine = MCPHostEngine(config_manager, self.state, base_dir=self.base_dir)

        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._uvicorn_server: uvicorn.Server | None = None
        self._stop_event = threading.Event()
        self._ready_event = threading.Event()
        self.ui_exit_requested = threading.Event()
        self._tunnel_controller: Any = None  # Attached dynamically (Cloudflare / Relay)
        self.updater = AppUpdater(self.state, request_app_exit=self.ui_exit_requested.set)
        self._last_tunnel_sig: str = self._tunnel_signature(config_manager.get())
        self.config_manager.add_listener(self._on_config_changed)

    @staticmethod
    def _tunnel_signature(cfg: AppConfig) -> str:
        return cfg.tunnel.model_dump_json()

    def _on_config_changed(self, cfg: AppConfig) -> None:
        sig = self._tunnel_signature(cfg)
        if sig != self._last_tunnel_sig:
            self._last_tunnel_sig = sig
            self.trigger_restart_tunnel()
        self.trigger_probe_blender_live()

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._ready_event.clear()
        self._thread = threading.Thread(
            target=self._thread_main,
            name="unity-blender-mcp-asyncio",
            daemon=True,
        )
        self._thread.start()
        self._ready_event.wait(timeout=10.0)

    def _thread_main(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_until_complete(self._async_main())
        finally:
            try:
                pending = asyncio.all_tasks(loop)
                for t in pending:
                    t.cancel()
                if pending:
                    loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            finally:
                loop.close()
                self._loop = None

    async def _async_main(self) -> None:
        cfg = self.config_manager.get()
        app = self.engine.build_asgi_app()
        uv_cfg = uvicorn.Config(
            app,
            host=cfg.server.host,
            port=cfg.server.port,
            log_level="warning",
            access_log=False,
            log_config=None,
        )
        self._uvicorn_server = uvicorn.Server(uv_cfg)

        self.state.set_server(
            status="running",
            local_url=cfg.local_mcp_url(),
            paused=cfg.server.paused,
            read_only=cfg.server.read_only,
        )

        # Initialize optional tunnel controller (M4 modules)
        try:
            from .tunnel_manager import TunnelManager

            self._tunnel_controller = TunnelManager(self.config_manager, self.state)
            await self._tunnel_controller.start()
        except ImportError:
            self.state.update_tunnel(
                mode=cfg.tunnel.mode,
                state="disabled" if cfg.tunnel.mode == "local" else "disconnected",
                public_url=cfg.local_mcp_url() if cfg.tunnel.mode == "local" else "",
            )

        bg_tasks = [
            asyncio.create_task(self._health_watcher(), name="health-watcher"),
            asyncio.create_task(self._metrics_sampler(), name="metrics-sampler"),
            asyncio.create_task(self._startup_update_check(), name="startup-update-check"),
        ]

        self._ready_event.set()
        try:
            await self._uvicorn_server.serve()
        except Exception as exc:
            self.state.set_server(status=f"error: {exc}")
        finally:
            for t in bg_tasks:
                t.cancel()
            await asyncio.gather(*bg_tasks, return_exceptions=True)
            if self._tunnel_controller is not None:
                try:
                    await self._tunnel_controller.stop()
                except Exception:
                    pass
            await self.engine.jobs.kill_all()
            self.state.set_server(status="stopped")

    async def _health_watcher(self) -> None:
        """Periodically verify Blender CLI, Live Blender MCP, and Unity MCP so LED lamps never go stale."""
        await asyncio.sleep(0.3)
        try:
            await self.engine.compute.detect_blender_version()
        except Exception:
            pass
        while not self._stop_event.is_set():
            try:
                await self.engine.blender_live.probe_health()
            except Exception:
                pass
            try:
                # Only probe Unity when mutex is idle so we never queue behind heavy jobs
                if not self.state.snapshot().unity.lock_holder:
                    await self.engine.unity.probe_health()
            except Exception:
                pass
            await asyncio.sleep(10.0)

    async def _startup_update_check(self) -> None:
        """Silently check GitHub Releases once shortly after startup."""
        await asyncio.sleep(3.0)
        if not self._stop_event.is_set():
            try:
                await self.updater.check_for_updates()
            except Exception:
                pass

    async def _metrics_sampler(self) -> None:
        while not self._stop_event.is_set():
            self.state.sample_metrics()
            await asyncio.sleep(1.0)

    def _submit(self, coro: Any) -> None:
        loop = self._loop
        if loop is not None and loop.is_running():
            asyncio.run_coroutine_threadsafe(coro, loop)

    # --- Non-blocking UI Control Commands (safe from 60 FPS ImGui thread) ---
    def toggle_pause(self) -> bool:
        updated = self.config_manager.update(
            lambda c: setattr(c.server, "paused", not c.server.paused)
        )
        return updated.server.paused

    def toggle_read_only(self) -> bool:
        updated = self.config_manager.update(
            lambda c: setattr(c.server, "read_only", not c.server.read_only)
        )
        return updated.server.read_only

    def rotate_bearer_token(self) -> str:
        new_tok = generate_token()
        self.config_manager.update(lambda c: setattr(c.server, "bearer_token", new_tok))
        return new_tok

    def trigger_kill_all(self) -> None:
        self._submit(self.engine.jobs.kill_all())

    def trigger_cancel_job(self, job_id: str) -> None:
        self._submit(self.engine.jobs.cancel_job(job_id))

    def trigger_probe_unity(self) -> None:
        self._submit(self.engine.unity.probe_health())

    def trigger_detect_blender(self) -> None:
        self._submit(self.engine.compute.detect_blender_version())
        self._submit(self.engine.blender_live.probe_health())

    def trigger_probe_blender_live(self) -> None:
        self._submit(self.engine.blender_live.probe_health())

    def trigger_restart_tunnel(self) -> None:
        if self._tunnel_controller is not None:
            self._submit(self._tunnel_controller.restart())

    def trigger_check_update(self) -> None:
        self._submit(self.updater.check_for_updates())

    def trigger_download_and_install(self) -> None:
        self._submit(self.updater.download_and_install())

    def open_release_page(self) -> None:
        self.updater.open_release_page()

    def get_effective_mcp_url(self) -> str:
        snap = self.state.snapshot()
        if snap.tunnel.public_url:
            return snap.tunnel.public_url
        return snap.local_url

    def open_editor_log(self) -> bool:
        log_path = self.config_manager.get().resolved_editor_log_path()
        if not log_path.exists():
            return False
        try:
            if os.name == "nt":
                os.startfile(str(log_path))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(log_path)], stdin=subprocess.DEVNULL)
            else:
                subprocess.Popen(["xdg-open", str(log_path)], stdin=subprocess.DEVNULL)
            return True
        except OSError:
            return False

    def shutdown(self) -> None:
        self._stop_event.set()
        if self._uvicorn_server is not None:
            self._uvicorn_server.should_exit = True
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=5.0)
