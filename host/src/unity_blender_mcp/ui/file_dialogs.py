"""Non-blocking native OS file and folder picker dialogs for Dear ImGui."""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
from typing import Callable


def _run_powershell_sta(script: str) -> str:
    creationflags = 0x08000000  # CREATE_NO_WINDOW
    proc = subprocess.run(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-STA",
            "-Command",
            script,
        ],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        creationflags=creationflags,
        timeout=300,
        check=False,
    )
    return (proc.stdout or "").strip()


def _pick_folder_sync(title: str, initial_dir: str = "") -> str:
    if os.name == "nt":
        init_esc = initial_dir.replace("'", "''")
        title_esc = title.replace("'", "''")
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$d = New-Object System.Windows.Forms.FolderBrowserDialog; "
            f"$d.Description = '{title_esc}'; "
            "$d.ShowNewFolderButton = $true; "
            + (f"if (Test-Path '{init_esc}') {{ $d.SelectedPath = '{init_esc}' }}; " if init_esc else "")
            + "if ($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { Write-Output $d.SelectedPath }"
        )
        return _run_powershell_sta(ps)

    if shutil.which("zenity"):
        proc = subprocess.run(
            ["zenity", "--file-selection", "--directory", f"--title={title}"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
        )
        return (proc.stdout or "").strip()
    return ""


def _pick_file_sync(title: str, filter_spec: str = "All files (*.*)|*.*", initial_dir: str = "") -> str:
    if os.name == "nt":
        init_esc = initial_dir.replace("'", "''")
        title_esc = title.replace("'", "''")
        flt_esc = filter_spec.replace("'", "''")
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$d = New-Object System.Windows.Forms.OpenFileDialog; "
            f"$d.Title = '{title_esc}'; "
            f"$d.Filter = '{flt_esc}'; "
            + (f"if (Test-Path '{init_esc}') {{ $d.InitialDirectory = '{init_esc}' }}; " if init_esc else "")
            + "if ($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { Write-Output $d.FileName }"
        )
        return _run_powershell_sta(ps)

    if shutil.which("zenity"):
        proc = subprocess.run(
            ["zenity", "--file-selection", f"--title={title}"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
        )
        return (proc.stdout or "").strip()
    return ""


class AsyncDialogPicker:
    """Dispatches native OS file/folder pickers on a daemon thread and delivers results to UI."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._busy = False
        self._pending_results: list[tuple[str, str]] = []

    @property
    def busy(self) -> bool:
        with self._lock:
            return self._busy

    def pick_folder(self, key: str, title: str, initial_dir: str = "") -> bool:
        return self._launch(key, lambda: _pick_folder_sync(title, initial_dir))

    def pick_file(
        self,
        key: str,
        title: str,
        filter_spec: str = "All files (*.*)|*.*",
        initial_dir: str = "",
    ) -> bool:
        return self._launch(key, lambda: _pick_file_sync(title, filter_spec, initial_dir))

    def _launch(self, key: str, worker: Callable[[], str]) -> bool:
        with self._lock:
            if self._busy:
                return False
            self._busy = True

        def _run() -> None:
            result = ""
            try:
                result = worker()
            except Exception:
                result = ""
            finally:
                with self._lock:
                    if result:
                        self._pending_results.append((key, result))
                    self._busy = False

        threading.Thread(target=_run, name=f"file-dialog-{key}", daemon=True).start()
        return True

    def drain(self) -> list[tuple[str, str]]:
        with self._lock:
            if not self._pending_results:
                return []
            items = list(self._pending_results)
            self._pending_results.clear()
            return items
