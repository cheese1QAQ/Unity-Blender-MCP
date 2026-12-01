"""Main entry point supporting Dear ImGui desktop monitor and --headless server mode."""

from __future__ import annotations

import argparse
import os
import signal
import sys
import time
from pathlib import Path

from .config import ConfigManager, load_config
from .runtime import HostRuntime


def _ensure_std_streams() -> None:
    """Prevent crashes in PyInstaller --windowed mode where sys.stdout/stderr are None."""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


def _default_config_path() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "config.toml"
    return Path.cwd() / "config.toml"


def cli_main(argv: list[str] | None = None) -> int:
    _ensure_std_streams()
    parser = argparse.ArgumentParser(
        prog="unity-blender-mcp",
        description="Unity-Blender-MCP Windows Host (Dear ImGui Monitor + MCP Streamable HTTP Engine)",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=_default_config_path(),
        help="Path to config.toml (auto-created with secure defaults if missing)",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="Run without Dear ImGui window (for CI, testing, or CLI-only operation)",
    )
    parser.add_argument(
        "--host",
        type=str,
        default=None,
        help="Override local server bind host",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Override local server listen port",
    )
    args = parser.parse_args(argv)

    cfg_path: Path = args.config.resolve()
    cfg = load_config(cfg_path, create_if_missing=True)
    if args.host is not None:
        cfg.server.host = args.host
    if args.port is not None:
        cfg.server.port = args.port

    config_mgr = ConfigManager(cfg, cfg_path)
    runtime = HostRuntime(config_mgr, base_dir=cfg_path.parent)
    runtime.start()

    if args.headless:
        print(f"[Unity-Blender-MCP] Headless host running at {cfg.local_mcp_url()}")
        print(f"[Unity-Blender-MCP] Config: {cfg_path}")
        print(f"[Unity-Blender-MCP] Bearer Token: {cfg.server.bearer_token}")
        stop = False

        def _handle_sig(_signum: int, _frame: object) -> None:
            nonlocal stop
            stop = True

        signal.signal(signal.SIGINT, _handle_sig)
        signal.signal(signal.SIGTERM, _handle_sig)
        try:
            while not stop:
                time.sleep(0.5)
        finally:
            runtime.shutdown()
        return 0

    from .ui.monitor_app import run_monitor_ui

    try:
        run_monitor_ui(runtime)
    finally:
        runtime.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(cli_main())
