"""v0.1.5 regression tests for built-in GitHub Releases auto-updater."""

from __future__ import annotations

import asyncio
import hashlib
import io
import socket
import zipfile
from pathlib import Path

import pytest
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response

from unity_blender_mcp import __version__
from unity_blender_mcp.state import RuntimeState
from unity_blender_mcp.updater import (
    CHECKSUMS_ASSET_NAME,
    WINDOWS_ASSET_NAME,
    AppUpdater,
    build_windows_apply_script,
    compute_file_sha256,
    is_newer_version,
    parse_semver,
    parse_sha256sums,
)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _make_release_zip(*, nested_dir: str = "Unity-Blender-MCP-windows-x64", extra_entries: dict[str, bytes] | None = None) -> bytes:
    buf = io.BytesIO()
    prefix = f"{nested_dir}/" if nested_dir else ""
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{prefix}Unity-Blender-MCP.exe", b"MZ-FAKE-PE-BINARY-v9.9.9")
        zf.writestr(f"{prefix}_internal/dummy.txt", b"internal-payload")
        for name, content in (extra_entries or {}).items():
            zf.writestr(name, content)
    return buf.getvalue()


def test_semver_and_sha256_helpers(tmp_path: Path) -> None:
    assert parse_semver("v0.1.5") == (0, 1, 5)
    assert parse_semver("1.2.10-rc1") == (1, 2, 10)
    assert parse_semver("invalid") == (0, 0, 0)

    assert is_newer_version("v0.1.6", "0.1.5") is True
    assert is_newer_version("v0.2.0", "0.1.5") is True
    assert is_newer_version("v0.1.5", "0.1.5") is False
    assert is_newer_version("v0.1.4", "0.1.5") is False

    sample = tmp_path / "sample.bin"
    sample.write_bytes(b"unity-blender-mcp-checksum-test")
    digest = compute_file_sha256(sample)
    assert len(digest) == 64

    sums_text = f"""
{digest}  *{WINDOWS_ASSET_NAME}
{'0' * 64}  other-file.tar.gz
"""
    assert parse_sha256sums(sums_text, WINDOWS_ASSET_NAME) == digest
    assert parse_sha256sums(sums_text, "missing.zip") is None


def test_windows_apply_script_preserves_config_and_swaps_binaries() -> None:
    script = build_windows_apply_script(
        pid=12345,
        staged_dir=Path("C:/Temp/ubmcp/staged"),
        install_dir=Path("C:/Users/O'Connor/Unity-Blender-MCP"),
        cleanup_dir=Path("C:/Temp/ubmcp"),
    )
    assert "$targetPid = 12345" in script
    assert "C:/Users/O''Connor/Unity-Blender-MCP" in script
    assert "$_.Name -ieq 'config.toml'" in script
    assert "_internal" in script
    assert "Start-Process -FilePath $exePath -WorkingDirectory $install" in script
    assert "Remove-Item -LiteralPath 'C:/Temp/ubmcp'" in script


@pytest.mark.asyncio
async def test_updater_check_download_verify_and_errors() -> None:
    port = _free_port()
    base = f"http://127.0.0.1:{port}"

    valid_zip = _make_release_zip()
    valid_sha = hashlib.sha256(valid_zip).hexdigest()
    slip_zip = _make_release_zip(extra_entries={"../../evil.txt": b"pwn"})
    slip_sha = hashlib.sha256(slip_zip).hexdigest()

    scenario = {
        "tag": "v9.9.9",
        "zip_bytes": valid_zip,
        "sums_text": f"{valid_sha}  {WINDOWS_ASSET_NAME}\n",
        "body": "### What's New\n- Built-in auto-updater\n- SHA256 verification",
    }

    app = Starlette()

    async def latest_release(_req: Request) -> Response:
        return JSONResponse(
            {
                "tag_name": scenario["tag"],
                "html_url": f"https://github.com/cheese1QAQ/Unity-Blender-MCP/releases/tag/{scenario['tag']}",
                "body": scenario["body"],
                "assets": [
                    {
                        "name": WINDOWS_ASSET_NAME,
                        "browser_download_url": f"{base}/download/{WINDOWS_ASSET_NAME}",
                    },
                    {
                        "name": CHECKSUMS_ASSET_NAME,
                        "browser_download_url": f"{base}/download/{CHECKSUMS_ASSET_NAME}",
                    },
                ],
            }
        )

    async def download_zip(_req: Request) -> Response:
        data: bytes = scenario["zip_bytes"]
        return Response(
            content=data,
            media_type="application/zip",
            headers={"Content-Length": str(len(data))},
        )

    async def download_sums(_req: Request) -> Response:
        return PlainTextResponse(scenario["sums_text"])

    app.add_route("/repos/cheese1QAQ/Unity-Blender-MCP/releases/latest", latest_release)
    app.add_route(f"/download/{WINDOWS_ASSET_NAME}", download_zip)
    app.add_route(f"/download/{CHECKSUMS_ASSET_NAME}", download_sums)

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    srv_task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.02)

    try:
        state = RuntimeState()
        updater = AppUpdater(state, api_base=base)

        # 1. Check finds newer release v9.9.9
        chk = await updater.check_for_updates()
        assert chk["has_update"] is True
        assert chk["latest_version"] == "v9.9.9"
        assert chk["has_asset"] is True
        snap = state.snapshot().updater
        assert snap.status == "available"
        assert snap.current_version == __version__
        assert "SHA256 verification" in snap.release_notes

        # 2. Download + SHA256 verify + safe extract (nested dir flattened)
        res = await updater.download_and_install()
        assert res["ok"] is True
        assert res["restarting"] is False
        staged = Path(res["staged_dir"])
        assert (staged / "Unity-Blender-MCP.exe").is_file()
        assert (staged / "_internal" / "dummy.txt").read_bytes() == b"internal-payload"
        assert state.snapshot().updater.status == "ready_manual"

        # 3. SHA256 mismatch fails cleanly
        scenario["sums_text"] = f"{'f' * 64}  {WINDOWS_ASSET_NAME}\n"
        bad_res = await updater.download_and_install()
        assert bad_res["ok"] is False
        assert "SHA256" in bad_res["error"]
        assert state.snapshot().updater.status == "error"

        # 4. Zip-slip archive is rejected cleanly
        scenario["zip_bytes"] = slip_zip
        scenario["sums_text"] = f"{slip_sha}  {WINDOWS_ASSET_NAME}\n"
        slip_res = await updater.download_and_install()
        assert slip_res["ok"] is False
        assert "非法压缩包路径" in slip_res["error"]
        assert state.snapshot().updater.status == "error"

        # 5. Up-to-date release reports up_to_date
        scenario["tag"] = f"v{__version__}"
        same_chk = await updater.check_for_updates()
        assert same_chk["has_update"] is False
        assert state.snapshot().updater.status == "up_to_date"
    finally:
        server.should_exit = True
        await srv_task
