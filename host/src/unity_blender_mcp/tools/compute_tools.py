"""Module C: Headless compute tools (Blender CLI pool + controlled Python runner/eval)."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from typing import Any, Callable, Sequence

from ..config import AppConfig, expand_env_path
from ..jobs import JobManager
from ..security import PathSandbox
from ..state import RuntimeState


class ComputeEngine:
    """Manages bounded-concurrency Blender CLI and Python subprocess execution."""

    def __init__(
        self,
        get_config: Callable[[], AppConfig],
        state: RuntimeState,
        jobs: JobManager,
    ) -> None:
        self._get_config = get_config
        self._state = state
        self._jobs = jobs
        cfg = get_config()
        self._blender_limit = cfg.compute.blender_max_concurrency
        self._blender_sem = asyncio.Semaphore(self._blender_limit)
        self._python_limit = cfg.compute.python_max_concurrency
        self._python_sem = asyncio.Semaphore(self._python_limit)
        self._active_blender_scripts: list[str] = []
        self._state.update_blender(
            running_count=0,
            max_concurrency=self._blender_limit,
            blender_exe=cfg.compute.blender_exe,
        )

    def sync_config(self, cfg: AppConfig) -> None:
        """Update metadata and semaphore if concurrency changed while idle."""
        if cfg.compute.blender_max_concurrency != self._blender_limit and not self._active_blender_scripts:
            self._blender_limit = cfg.compute.blender_max_concurrency
            self._blender_sem = asyncio.Semaphore(self._blender_limit)
        if cfg.compute.python_max_concurrency != self._python_limit:
            self._python_limit = cfg.compute.python_max_concurrency
            self._python_sem = asyncio.Semaphore(self._python_limit)
        self._state.update_blender(
            max_concurrency=self._blender_limit,
            blender_exe=cfg.compute.blender_exe,
        )

    def _resolve_blender_exe(self) -> Path:
        cfg = self._get_config()
        raw = expand_env_path(cfg.compute.blender_exe)
        p = Path(raw)
        if p.is_dir():
            # Convenience: if user pointed to Blender install folder (e.g. E:\BLENDER), find blender.exe
            for cand in (p / "blender.exe", p / "blender"):
                if cand.is_file():
                    return cand
        return p

    def _build_python_file_cmd(self, script_path: Path, args: Sequence[str] | None) -> list[str]:
        cfg = self._get_config()
        raw = expand_env_path(cfg.compute.python_exe.strip())
        if raw:
            cmd = [raw, "-u", str(script_path)]
        elif getattr(sys, "frozen", False):
            cmd = [sys.executable, "--exec-python-file", str(script_path)]
        else:
            cmd = [sys.executable, "-u", str(script_path)]
        if args:
            cmd.extend(str(a) for a in args)
        return cmd

    def _build_python_eval_cmd(self, code: str) -> list[str]:
        cfg = self._get_config()
        raw = expand_env_path(cfg.compute.python_exe.strip())
        if raw:
            return [raw, "-u", "-c", code]
        if getattr(sys, "frozen", False):
            return [sys.executable, "--exec-python-code", code]
        return [sys.executable, "-u", "-c", code]

    async def detect_blender_version(self) -> str:
        """Run `blender --version` safely with stdin=DEVNULL and cache into RuntimeState."""
        exe = self._resolve_blender_exe()
        self._state.update_blender(blender_exe=str(exe))
        if not exe.exists():
            self._state.update_blender(blender_version="not found")
            return "not found"
        try:
            creationflags = 0x08000000 if os.name == "nt" else 0
            proc = await asyncio.create_subprocess_exec(
                str(exe),
                "--version",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                **({"creationflags": creationflags} if os.name == "nt" else {}),
            )
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=15.0)
            first_line = (
                out.decode("utf-8", errors="replace").splitlines()[0].strip()
                if out
                else "unknown"
            )
            self._state.update_blender(blender_version=first_line)
            return first_line
        except Exception as exc:
            msg = f"error: {exc}"
            self._state.update_blender(blender_version=msg)
            return msg

    async def blender_run_script(
        self,
        sandbox: PathSandbox,
        script_path: str,
        script_args: Sequence[str] | None = None,
        timeout_sec: float = 180.0,
        async_job: bool = False,
        factory_startup: bool = True,
    ) -> dict[str, Any]:
        """Run a headless Blender Python script with anti-hang flags & concurrency semaphore.

        Iron Rule #1:
        - Always injects `--background` and `--python-exit-code 1`
        - Defaults to `--factory-startup`
        - Subprocess ALWAYS launched with `stdin=DEVNULL`
        """
        resolved = sandbox.resolve(script_path, must_exist=True)
        if not resolved.path_real.is_file():
            raise FileNotFoundError(f"Blender script not found: {resolved.virtual_path}")

        exe = self._resolve_blender_exe()
        if not exe.exists():
            raise FileNotFoundError(
                f"Configured blender_exe not found: {exe}. Update compute.blender_exe in Settings/config.toml."
            )

        cmd: list[str] = [str(exe), "--background"]
        if factory_startup:
            cmd.append("--factory-startup")
        cmd.extend(["--python-exit-code", "1", "--python", str(resolved.path_real)])
        if script_args:
            cmd.append("--")
            cmd.extend(str(a) for a in script_args)

        label = resolved.virtual_path

        def _on_start() -> None:
            self._active_blender_scripts.append(label)
            self._state.update_blender(
                running_count=len(self._active_blender_scripts),
                active_scripts=list(self._active_blender_scripts),
            )

        def _on_end() -> None:
            try:
                self._active_blender_scripts.remove(label)
            except ValueError:
                pass
            self._state.update_blender(
                running_count=len(self._active_blender_scripts),
                active_scripts=list(self._active_blender_scripts),
            )

        job_id = self._jobs.submit_subprocess(
            kind="blender",
            target=label,
            cmd=cmd,
            cwd=resolved.path_real.parent,
            timeout_sec=max(5.0, float(timeout_sec)),
            semaphore=self._blender_sem,
            on_start=_on_start,
            on_end=_on_end,
        )

        if async_job:
            return {
                "job_id": job_id,
                "status": "queued",
                "target": label,
                "async": True,
                "flags_enforced": {
                    "background": True,
                    "factory_startup": bool(factory_startup),
                    "python_exit_code": 1,
                    "stdin_devnull": True,
                },
            }

        return await self._jobs.wait_job(job_id)

    async def python_run_script(
        self,
        sandbox: PathSandbox,
        script_path: str,
        args: Sequence[str] | None = None,
        cwd: str | None = None,
        timeout_sec: float = 60.0,
        async_job: bool = False,
    ) -> dict[str, Any]:
        """Run a Python script under the configured controlled Python interpreter."""
        resolved = sandbox.resolve(script_path, must_exist=True)
        if not resolved.path_real.is_file():
            raise FileNotFoundError(f"Python script not found: {resolved.virtual_path}")

        if cwd:
            cwd_res = sandbox.resolve(cwd, must_exist=True)
            work_dir = cwd_res.path_real
        else:
            work_dir = resolved.path_real.parent

        cmd = self._build_python_file_cmd(resolved.path_real, args)

        job_id = self._jobs.submit_subprocess(
            kind="python",
            target=resolved.virtual_path,
            cmd=cmd,
            cwd=work_dir,
            timeout_sec=max(2.0, float(timeout_sec)),
            semaphore=self._python_sem,
        )

        if async_job:
            return {
                "job_id": job_id,
                "status": "queued",
                "target": resolved.virtual_path,
                "async": True,
            }

        return await self._jobs.wait_job(job_id)

    async def python_eval(
        self,
        sandbox: PathSandbox,
        code: str,
        cwd: str | None = None,
        timeout_sec: float = 30.0,
    ) -> dict[str, Any]:
        """Execute a short isolated Python snippet for geometry/JSON/math verification."""
        if cwd:
            cwd_res = sandbox.resolve(cwd, must_exist=True)
            work_dir: Path | None = cwd_res.path_real
        else:
            roots = sandbox.roots
            work_dir = next(iter(roots.values())) if roots else None

        cmd = self._build_python_eval_cmd(code)
        job_id = self._jobs.submit_subprocess(
            kind="python_eval",
            target=code.strip().splitlines()[0][:60] if code.strip() else "<empty>",
            cmd=cmd,
            cwd=work_dir,
            timeout_sec=max(1.0, min(float(timeout_sec), 120.0)),
            semaphore=self._python_sem,
        )
        return await self._jobs.wait_job(job_id)
