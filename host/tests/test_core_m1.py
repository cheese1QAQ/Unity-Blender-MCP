"""Unit tests for M1 core: config, PathSandbox, AccessGuard, and RuntimeState."""

from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest

from unity_blender_mcp.config import (
    AppConfig,
    ConfigManager,
    expand_env_path,
    load_config,
    save_config,
)
from unity_blender_mcp.security import (
    AccessGuard,
    PathSandbox,
    ReadOnlyError,
    SecurityError,
    ServicePausedError,
)
from unity_blender_mcp.state import JobSnapshot, RuntimeState


def test_config_roundtrip_and_env_expansion(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "AppDataLocal"))
    assert expand_env_path("%LOCALAPPDATA%/Unity/Editor/Editor.log").startswith(
        str(tmp_path / "AppDataLocal")
    )

    cfg_path = tmp_path / "config.toml"
    cfg = load_config(cfg_path, create_if_missing=True)
    assert cfg_path.exists()
    assert len(cfg.server.bearer_token) >= 32

    cfg.security.allowed_roots["proj"] = str(tmp_path / "proj")
    cfg.server.read_only = True
    save_config(cfg, cfg_path)

    loaded = load_config(cfg_path)
    assert loaded.security.allowed_roots["proj"] == str(tmp_path / "proj")
    assert loaded.server.read_only is True
    assert loaded.server.bearer_token == cfg.server.bearer_token


def test_config_manager_listener_and_persistence(tmp_path: Path) -> None:
    cfg_path = tmp_path / "live.toml"
    mgr = ConfigManager(AppConfig(), cfg_path)
    seen: list[bool] = []
    mgr.add_listener(lambda c: seen.append(c.server.paused))

    mgr.update(lambda c: setattr(c.server, "paused", True))
    assert seen == [True]
    assert load_config(cfg_path).server.paused is True


def test_path_sandbox_virtual_and_traversal_and_symlink(tmp_path: Path) -> None:
    root_a = tmp_path / "project_a"
    root_b = tmp_path / "project_a_extra"  # prefix collision trap!
    outside = tmp_path / "secret"
    root_a.mkdir()
    root_b.mkdir()
    outside.mkdir()
    (root_a / "hello.txt").write_text("hi", encoding="utf-8")
    (outside / "secret.txt").write_text("topsecret", encoding="utf-8")

    # Symlink inside root_a pointing outside (may require Developer Mode on Windows)
    escape_link = root_a / "escape_link"
    has_symlink = False
    try:
        os.symlink(outside, escape_link)
        has_symlink = True
    except OSError:
        has_symlink = False

    sb = PathSandbox({"proj": str(root_a)})

    # Virtual @alias resolution
    r = sb.resolve("@proj/hello.txt", must_exist=True)
    assert r.alias == "proj"
    assert r.path_real == (root_a / "hello.txt").resolve()
    assert r.virtual_path == "@proj/hello.txt"

    # Non-existent file inside root is allowed when must_exist=False
    r_new = sb.resolve("@proj/sub/new_file.cs")
    assert r_new.virtual_path == "@proj/sub/new_file.cs"

    # Absolute path inside root
    r_abs = sb.resolve(str(root_a / "hello.txt"), must_exist=True)
    assert r_abs.virtual_path == "@proj/hello.txt"

    # Prefix collision trap must be rejected
    with pytest.raises(SecurityError):
        sb.resolve(str(root_b / "x.txt"))

    # .. traversal blocked
    with pytest.raises(SecurityError):
        sb.resolve("@proj/../secret/secret.txt")

    # Symlink escape blocked (existing and non-existing child)
    if has_symlink:
        with pytest.raises(SecurityError):
            sb.resolve("@proj/escape_link/secret.txt")
        with pytest.raises(SecurityError):
            sb.resolve("@proj/escape_link/new_evil.txt")

    # Relative path without @alias blocked
    with pytest.raises(SecurityError):
        sb.resolve("hello.txt")


def test_access_guard_bearer_pause_readonly_eval() -> None:
    cfg = AppConfig()
    cfg.server.bearer_token = "tok_secret_123"
    guard = AccessGuard(lambda: cfg)

    assert guard.verify_bearer_header("Bearer tok_secret_123") is True
    assert guard.verify_bearer_header("bearer tok_secret_123") is True
    assert guard.verify_bearer_header("Bearer wrong") is False
    assert guard.verify_bearer_header(None) is False

    # Read-only blocks mutations but allows reads
    cfg.server.read_only = True
    guard.check_tool_allowed("fs_read_text", {"path": "@proj/a"})
    guard.check_tool_allowed("unity_scene", {"action": "get_active"})
    with pytest.raises(ReadOnlyError):
        guard.check_tool_allowed("fs_write_file", {"path": "@proj/a"})
    with pytest.raises(ReadOnlyError):
        guard.check_tool_allowed("unity_scene", {"action": "save"})

    # Paused blocks everything
    cfg.server.paused = True
    with pytest.raises(ServicePausedError):
        guard.check_tool_allowed("fs_read_text")

    # python_eval toggle
    cfg.server.paused = False
    cfg.server.read_only = False
    cfg.compute.enable_python_eval = False
    with pytest.raises(SecurityError):
        guard.check_tool_allowed("python_eval")


def test_runtime_state_concurrent_snapshots() -> None:
    st = RuntimeState(max_audit=100)
    errors: list[Exception] = []

    def writer() -> None:
        try:
            for i in range(150):
                st.record_audit(
                    tool_name="fs_list",
                    args_summary=f"path=@proj/{i}",
                    duration_ms=1.5,
                    ok=True,
                )
                st.upsert_job(
                    JobSnapshot(
                        job_id=f"j-{i % 5}",
                        kind="blender",
                        target="gen.py",
                        status="running",
                        created_at=1.0,
                    )
                )
                st.append_job_log(f"j-{i % 5}", f"line {i}")
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    def reader() -> None:
        try:
            for _ in range(150):
                snap = st.snapshot()
                assert len(snap.audit_logs) <= 100
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=writer), threading.Thread(target=reader)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    final_snap = st.snapshot()
    assert len(final_snap.audit_logs) == 100
    assert final_snap.audit_logs[-1].seq == 150
