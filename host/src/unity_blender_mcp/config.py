"""Configuration models, TOML persistence, and thread-safe live config manager."""

from __future__ import annotations

import os
import re
import secrets
import threading
import tomllib
from pathlib import Path
from typing import Any, Callable, Literal

import tomli_w
from pydantic import BaseModel, Field

_WIN_ENV_RE = re.compile(r"%([^%]+)%")


def expand_env_path(raw: str) -> str:
    """Expand both POSIX ($VAR / ~) and Windows (%VAR%) environment variables."""
    if not raw:
        return raw

    def _replace_win(match: re.Match[str]) -> str:
        name = match.group(1)
        val = os.environ.get(name)
        if val is not None:
            return val
        # Case-insensitive fallback (Windows env vars are case-insensitive)
        upper = name.upper()
        for k, v in os.environ.items():
            if k.upper() == upper:
                return v
        return match.group(0)

    expanded = _WIN_ENV_RE.sub(_replace_win, raw)
    expanded = os.path.expandvars(expanded)
    expanded = os.path.expanduser(expanded)
    return expanded


def generate_token(nbytes: int = 32) -> str:
    """Generate a cryptographically secure URL-safe bearer token."""
    return secrets.token_urlsafe(nbytes)


class ServerConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = Field(default=8765, ge=1, le=65535)
    bearer_token: str = Field(default_factory=generate_token)
    read_only: bool = False
    paused: bool = False
    max_request_bytes: int = Field(default=20 * 1024 * 1024, ge=65536)


class SecurityConfig(BaseModel):
    allowed_roots: dict[str, str] = Field(default_factory=dict)


class ComputeConfig(BaseModel):
    blender_exe: str = "E:/BLENDER/blender.exe"
    blender_max_concurrency: int = Field(default=2, ge=1, le=16)
    python_exe: str = ""
    enable_python_eval: bool = True
    job_log_dir: str = "./logs/jobs"
    python_max_concurrency: int = Field(default=4, ge=1, le=16)


class UnityConfig(BaseModel):
    mcp_url: str = "http://127.0.0.1:8081/mcp"
    editor_log_path: str = "%LOCALAPPDATA%/Unity/Editor/Editor.log"
    rpc_timeout_sec: float = Field(default=25.0, ge=2.0, le=300.0)
    ready_timeout_sec: float = Field(default=180.0, ge=5.0, le=1800.0)
    ready_poll_interval_sec: float = Field(default=1.5, ge=0.2, le=30.0)


class BlenderLiveConfig(BaseModel):
    enabled: bool = False
    mcp_url: str = "http://127.0.0.1:9876/mcp"
    timeout_sec: float = Field(default=30.0, ge=2.0, le=300.0)


class CloudflareTunnelConfig(BaseModel):
    executable: str = "cloudflared"
    token: str = ""
    public_url: str = ""


class RelayTunnelConfig(BaseModel):
    ws_url: str = ""
    public_url: str = ""
    host_token: str = ""
    host_id: str = "win-workstation-01"
    heartbeat_sec: float = Field(default=15.0, ge=5.0, le=120.0)


class TunnelConfig(BaseModel):
    mode: Literal["local", "cloudflare", "relay"] = "local"
    cloudflare: CloudflareTunnelConfig = Field(default_factory=CloudflareTunnelConfig)
    relay: RelayTunnelConfig = Field(default_factory=RelayTunnelConfig)


class UIConfig(BaseModel):
    window_title: str = "Unity-Blender-MCP Monitor"
    window_width: int = Field(default=1160, ge=800, le=3840)
    window_height: int = Field(default=720, ge=560, le=2160)
    font_size: float = Field(default=15.0, ge=12.0, le=36.0)
    font_path: str = ""


class AppConfig(BaseModel):
    server: ServerConfig = Field(default_factory=ServerConfig)
    security: SecurityConfig = Field(default_factory=SecurityConfig)
    compute: ComputeConfig = Field(default_factory=ComputeConfig)
    unity: UnityConfig = Field(default_factory=UnityConfig)
    blender_live: BlenderLiveConfig = Field(default_factory=BlenderLiveConfig)
    tunnel: TunnelConfig = Field(default_factory=TunnelConfig)
    ui: UIConfig = Field(default_factory=UIConfig)

    def local_mcp_url(self) -> str:
        return f"http://{self.server.host}:{self.server.port}/mcp"

    def resolved_editor_log_path(self) -> Path:
        return Path(expand_env_path(self.unity.editor_log_path))

    def resolved_job_log_dir(self, base_dir: Path | None = None) -> Path:
        raw = Path(expand_env_path(self.compute.job_log_dir))
        if raw.is_absolute() or base_dir is None:
            return raw
        return (base_dir / raw).resolve()


def load_config(path: str | Path, create_if_missing: bool = False) -> AppConfig:
    """Load AppConfig from a TOML file; optionally create with secure defaults."""
    cfg_path = Path(path)
    if not cfg_path.exists():
        cfg = AppConfig()
        if create_if_missing:
            save_config(cfg, cfg_path)
        return cfg

    with cfg_path.open("rb") as f:
        data = tomllib.load(f)

    cfg = AppConfig.model_validate(data)
    if not cfg.server.bearer_token or cfg.server.bearer_token.startswith("change-me"):
        cfg.server.bearer_token = generate_token()
    return cfg


def save_config(cfg: AppConfig, path: str | Path) -> None:
    """Atomically persist AppConfig to a TOML file."""
    cfg_path = Path(path)
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = cfg.model_dump(mode="python")
    serialized = tomli_w.dumps(payload)
    tmp_path = cfg_path.with_suffix(cfg_path.suffix + ".tmp")
    tmp_path.write_text(serialized, encoding="utf-8")
    os.replace(tmp_path, cfg_path)


class ConfigManager:
    """Thread-safe holder for live AppConfig with change callbacks and persistence."""

    def __init__(self, config: AppConfig, config_path: Path | None = None) -> None:
        self._lock = threading.RLock()
        self._config = config.model_copy(deep=True)
        self._path = config_path
        self._listeners: list[Callable[[AppConfig], None]] = []

    @property
    def path(self) -> Path | None:
        return self._path

    def get(self) -> AppConfig:
        with self._lock:
            return self._config.model_copy(deep=True)

    def add_listener(self, cb: Callable[[AppConfig], None]) -> None:
        with self._lock:
            self._listeners.append(cb)

    def update(self, mutator: Callable[[AppConfig], None], persist: bool = True) -> AppConfig:
        with self._lock:
            updated = self._config.model_copy(deep=True)
            mutator(updated)
            # Re-validate after mutation
            validated = AppConfig.model_validate(updated.model_dump(mode="python"))
            self._config = validated
            if persist and self._path is not None:
                save_config(validated, self._path)
            listeners = list(self._listeners)
            snap = validated.model_copy(deep=True)
        for cb in listeners:
            cb(snap)
        return snap

    def replace(self, new_config: AppConfig, persist: bool = True) -> AppConfig:
        with self._lock:
            validated = AppConfig.model_validate(new_config.model_dump(mode="python"))
            self._config = validated
            if persist and self._path is not None:
                save_config(validated, self._path)
            listeners = list(self._listeners)
            snap = validated.model_copy(deep=True)
        for cb in listeners:
            cb(snap)
        return snap
