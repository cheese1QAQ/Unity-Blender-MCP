"""Built-in self-updater: checks GitHub Releases, verifies SHA256, and swaps frozen Windows binaries safely."""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import subprocess
import sys
import tempfile
import webbrowser
import zipfile
from pathlib import Path
from typing import Any, Callable

import httpx

from . import __version__
from .state import RuntimeState

DEFAULT_REPO = "cheese1QAQ/Unity-Blender-MCP"
WINDOWS_ASSET_NAME = "Unity-Blender-MCP-windows-x64.zip"
CHECKSUMS_ASSET_NAME = "SHA256SUMS.txt"

_SEMVER_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")


def parse_semver(version_str: str) -> tuple[int, int, int]:
    m = _SEMVER_RE.search(version_str or "")
    if not m:
        return (0, 0, 0)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def is_newer_version(latest: str, current: str = __version__) -> bool:
    return parse_semver(latest) > parse_semver(current)


def parse_sha256sums(text: str, filename: str) -> str | None:
    """Extract expected lowercase SHA256 hex digest for `filename` from SHA256SUMS.txt."""
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) >= 2:
            digest = parts[0].strip().lower()
            name = parts[-1].strip().lstrip("*")
            if name == filename and len(digest) == 64:
                return digest
    return None


def compute_file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(256 * 1024), b""):
            h.update(chunk)
    return h.hexdigest().lower()


def build_windows_apply_script(
    *,
    pid: int,
    staged_dir: Path,
    install_dir: Path,
    exe_name: str = "Unity-Blender-MCP.exe",
    cleanup_dir: Path | None = None,
) -> str:
    """Generate a PowerShell script that waits for PID exit, swaps binaries while preserving config.toml/logs, and relaunches."""
    def _q(p: Path) -> str:
        return str(p).replace("'", "''")

    cleanup_line = (
        f"Remove-Item -LiteralPath '{_q(cleanup_dir)}' -Recurse -Force -ErrorAction SilentlyContinue"
        if cleanup_dir
        else ""
    )
    return f"""$ErrorActionPreference = 'Stop'
$targetPid = {int(pid)}
$staged = '{_q(staged_dir)}'
$install = '{_q(install_dir)}'
$exePath = Join-Path $install '{exe_name}'

# Wait up to 20s for running app to exit cleanly and release DLL/exe locks
for ($i = 0; $i -lt 80; $i++) {{
    if (-not (Get-Process -Id $targetPid -ErrorAction SilentlyContinue)) {{ break }}
    Start-Sleep -Milliseconds 250
}}
if (Get-Process -Id $targetPid -ErrorAction SilentlyContinue) {{
    Stop-Process -Id $targetPid -Force -ErrorAction SilentlyContinue
    Start-Sleep -Milliseconds 500
}}

# Replace binaries and _internal while preserving user config.toml & logs
$internalDst = Join-Path $install '_internal'
$internalSrc = Join-Path $staged '_internal'
if (Test-Path $internalSrc) {{
    if (Test-Path $internalDst) {{
        Remove-Item -LiteralPath $internalDst -Recurse -Force
    }}
    Copy-Item -LiteralPath $internalSrc -Destination $internalDst -Recurse -Force
}}

Get-ChildItem -LiteralPath $staged -File | ForEach-Object {{
    if ($_.Name -ieq 'config.toml') {{ return }}
    Copy-Item -LiteralPath $_.FullName -Destination (Join-Path $install $_.Name) -Force
}}

Start-Process -FilePath $exePath -WorkingDirectory $install
Start-Sleep -Seconds 1
{cleanup_line}
"""


class AppUpdater:
    """Manages GitHub Release update checks, verified downloads, and Windows self-replacement."""

    def __init__(
        self,
        state: RuntimeState,
        *,
        repo: str = DEFAULT_REPO,
        api_base: str = "https://api.github.com",
        request_app_exit: Callable[[], None] | None = None,
    ) -> None:
        self._state = state
        self._repo = repo
        self._api_base = api_base.rstrip("/")
        self._request_app_exit = request_app_exit
        self._lock = asyncio.Lock()
        self._download_url: str = ""
        self._checksums_url: str = ""
        self._release_url: str = f"https://github.com/{repo}/releases/latest"
        self._latest_tag: str = ""
        self._state.update_updater(
            current_version=__version__,
            status="idle",
            can_self_update=bool(getattr(sys, "frozen", False) and os.name == "nt"),
        )

    @property
    def release_url(self) -> str:
        return self._release_url

    def open_release_page(self) -> None:
        try:
            webbrowser.open(self._release_url)
        except Exception:
            pass

    async def check_for_updates(self) -> dict[str, Any]:
        if self._lock.locked():
            return {"busy": True}
        async with self._lock:
            self._state.update_updater(status="checking", error="", progress=0.0)
            url = f"{self._api_base}/repos/{self._repo}/releases/latest"
            headers = {
                "Accept": "application/vnd.github+json",
                "User-Agent": f"Unity-Blender-MCP/{__version__}",
            }
            try:
                async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
                    resp = await client.get(url, headers=headers)
                    resp.raise_for_status()
                    data = resp.json()

                tag = str(data.get("tag_name", "")).strip()
                html_url = str(data.get("html_url") or self._release_url)
                notes = str(data.get("body") or "").strip()
                assets = data.get("assets") or []

                win_url = ""
                sums_url = ""
                for asset in assets:
                    if not isinstance(asset, dict):
                        continue
                    aname = str(asset.get("name", ""))
                    durl = str(asset.get("browser_download_url", ""))
                    if aname == WINDOWS_ASSET_NAME:
                        win_url = durl
                    elif aname == CHECKSUMS_ASSET_NAME:
                        sums_url = durl

                self._latest_tag = tag
                self._release_url = html_url
                self._download_url = win_url
                self._checksums_url = sums_url

                has_update = is_newer_version(tag, __version__)
                status = "available" if has_update else "up_to_date"
                self._state.update_updater(
                    status=status,
                    latest_version=tag,
                    release_notes=notes[:1500],
                    release_url=html_url,
                    has_asset=bool(win_url),
                    error="",
                )
                return {
                    "current_version": __version__,
                    "latest_version": tag,
                    "has_update": has_update,
                    "release_url": html_url,
                    "has_asset": bool(win_url),
                }
            except Exception as exc:
                self._state.update_updater(status="error", error=f"检查更新失败: {exc}")
                return {"error": str(exc)}

    async def download_and_install(self) -> dict[str, Any]:
        """Download Windows ZIP, verify SHA256, stage extraction, and launch detached swap helper."""
        if not self._download_url:
            chk = await self.check_for_updates()
            if not self._download_url:
                err = chk.get("error") or f"未在最新 Release 中找到 {WINDOWS_ASSET_NAME}"
                self._state.update_updater(status="error", error=err)
                return {"ok": False, "error": err}

        async with self._lock:
            tag = self._latest_tag or "latest"
            work_dir = Path(tempfile.gettempdir()) / f"ubmcp_update_{tag.lstrip('v')}"
            zip_path = work_dir / WINDOWS_ASSET_NAME
            staged_dir = work_dir / "staged"
            work_dir.mkdir(parents=True, exist_ok=True)

            self._state.update_updater(
                status="downloading",
                progress=0.0,
                downloaded_mb=0.0,
                total_mb=0.0,
                error="",
            )

            headers = {"User-Agent": f"Unity-Blender-MCP/{__version__}"}
            try:
                async with httpx.AsyncClient(
                    timeout=httpx.Timeout(connect=15.0, read=60.0, write=30.0, pool=15.0),
                    follow_redirects=True,
                ) as client:
                    # 1. Stream download Windows ZIP
                    async with client.stream("GET", self._download_url, headers=headers) as resp:
                        resp.raise_for_status()
                        total = int(resp.headers.get("content-length") or 0)
                        received = 0
                        with zip_path.open("wb") as fh:
                            async for chunk in resp.aiter_bytes(chunk_size=128 * 1024):
                                if not chunk:
                                    continue
                                fh.write(chunk)
                                received += len(chunk)
                                prog = (received / total) if total > 0 else 0.0
                                self._state.update_updater(
                                    progress=min(0.95, prog),
                                    downloaded_mb=round(received / (1024 * 1024), 2),
                                    total_mb=round(total / (1024 * 1024), 2),
                                )

                    # 2. Verify SHA256SUMS.txt if present
                    self._state.update_updater(status="verifying", progress=0.96)
                    if self._checksums_url:
                        sums_resp = await client.get(self._checksums_url, headers=headers)
                        sums_resp.raise_for_status()
                        expected = parse_sha256sums(sums_resp.text, WINDOWS_ASSET_NAME)
                        if expected:
                            actual = compute_file_sha256(zip_path)
                            if actual != expected:
                                raise ValueError(
                                    f"SHA256 校验失败: expected {expected[:12]}..., got {actual[:12]}..."
                                )

                # 3. Extract archive safely into staged_dir
                self._state.update_updater(status="extracting", progress=0.98)
                if staged_dir.exists():
                    import shutil

                    shutil.rmtree(staged_dir, ignore_errors=True)
                staged_dir.mkdir(parents=True, exist_ok=True)
                staged_root = staged_dir.resolve()
                with zipfile.ZipFile(zip_path, "r") as zf:
                    for member in zf.infolist():
                        target = (staged_root / member.filename).resolve()
                        if staged_root != target and staged_root not in target.parents:
                            raise ValueError(f"检测到非法压缩包路径: {member.filename}")
                    zf.extractall(staged_dir)

                # Flatten single top-level folder if archive contains one
                if not (staged_dir / "Unity-Blender-MCP.exe").is_file():
                    subdirs = [p for p in staged_dir.iterdir() if p.is_dir()]
                    if len(subdirs) == 1 and (subdirs[0] / "Unity-Blender-MCP.exe").is_file():
                        staged_dir = subdirs[0]

                if not (staged_dir / "Unity-Blender-MCP.exe").is_file():
                    raise FileNotFoundError("更新包内缺少 Unity-Blender-MCP.exe")

                # 4. In frozen Windows mode, spawn detached PowerShell updater & request app exit
                if getattr(sys, "frozen", False) and os.name == "nt":
                    install_dir = Path(sys.executable).resolve().parent
                    helper_ps1 = Path(tempfile.gettempdir()) / "ubmcp_apply_update.ps1"
                    script_text = build_windows_apply_script(
                        pid=os.getpid(),
                        staged_dir=staged_dir,
                        install_dir=install_dir,
                        exe_name=Path(sys.executable).name,
                        cleanup_dir=work_dir,
                    )
                    helper_ps1.write_text(script_text, encoding="utf-8-sig")

                    flags = 0x00000200 | 0x08000000  # CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
                    subprocess.Popen(
                        [
                            "powershell.exe",
                            "-NoProfile",
                            "-WindowStyle",
                            "Hidden",
                            "-ExecutionPolicy",
                            "Bypass",
                            "-File",
                            str(helper_ps1),
                        ],
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        creationflags=flags,
                        close_fds=True,
                    )
                    self._state.update_updater(status="restarting", progress=1.0)
                    if self._request_app_exit is not None:
                        self._request_app_exit()
                    return {"ok": True, "restarting": True, "staged_dir": str(staged_dir)}

                # Non-frozen mode: report staged directory cleanly
                self._state.update_updater(
                    status="ready_manual",
                    progress=1.0,
                    error=f"源码运行模式已下载校验至 {staged_dir}，请使用 git pull 或运行该目录中的新版。",
                )
                return {"ok": True, "restarting": False, "staged_dir": str(staged_dir)}

            except Exception as exc:
                self._state.update_updater(status="error", error=f"更新失败: {exc}")
                return {"ok": False, "error": str(exc)}
