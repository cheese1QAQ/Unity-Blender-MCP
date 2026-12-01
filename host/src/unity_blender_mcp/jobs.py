"""Async job manager with log persistence, streaming tail, timeout kill, and process-tree cleanup."""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

import psutil

from .state import JobSnapshot, JobStatus, RuntimeState


def kill_process_tree(pid: int) -> None:
    """Terminate and kill a process and all its descendants (cross-platform Windows/Linux)."""
    try:
        parent = psutil.Process(pid)
    except psutil.NoSuchProcess:
        return
    children = []
    try:
        children = parent.children(recursive=True)
    except psutil.Error:
        pass

    for proc in children + [parent]:
        try:
            proc.terminate()
        except psutil.Error:
            pass

    _, alive = psutil.wait_procs(children + [parent], timeout=1.5)
    for proc in alive:
        try:
            proc.kill()
        except psutil.Error:
            pass


@dataclass
class _ManagedJob:
    job_id: str
    kind: str
    target: str
    log_path: Path
    status: JobStatus = "queued"
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None
    exit_code: int | None = None
    progress: str = ""
    error: str = ""
    result: Any = None
    task: asyncio.Task[Any] | None = None
    process: asyncio.subprocess.Process | None = None
    cancel_requested: bool = False


class JobLogger:
    """Per-job logger that writes lines to disk and mirrors them to RuntimeState."""

    def __init__(self, job: _ManagedJob, state: RuntimeState) -> None:
        self._job = job
        self._state = state
        self._job.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = self._job.log_path.open("a", encoding="utf-8", buffering=1)

    def write_line(self, line: str) -> None:
        clean = line.rstrip("\r\n")
        ts = time.strftime("%H:%M:%S")
        formatted = f"[{ts}] {clean}"
        try:
            self._fh.write(formatted + "\n")
            self._fh.flush()
        except OSError:
            pass
        self._state.append_job_log(self._job.job_id, formatted)

    def set_progress(self, progress: str) -> None:
        self._job.progress = progress
        self._sync_state()

    def _sync_state(self) -> None:
        self._state.upsert_job(
            JobSnapshot(
                job_id=self._job.job_id,
                kind=self._job.kind,
                target=self._job.target,
                status=self._job.status,
                created_at=self._job.created_at,
                started_at=self._job.started_at,
                finished_at=self._job.finished_at,
                exit_code=self._job.exit_code,
                progress=self._job.progress,
                error=self._job.error,
                log_path=str(self._job.log_path),
            )
        )

    def close(self) -> None:
        try:
            self._fh.close()
        except OSError:
            pass


class JobManager:
    """Tracks async and sync jobs, handles subprocess lifecycle, cancellation, and kill-all."""

    def __init__(self, state: RuntimeState, log_dir: Path) -> None:
        self._state = state
        self._log_dir = log_dir
        self._log_dir.mkdir(parents=True, exist_ok=True)
        self._jobs: dict[str, _ManagedJob] = {}
        self._lock = asyncio.Lock()

    def set_log_dir(self, log_dir: Path) -> None:
        self._log_dir = log_dir
        self._log_dir.mkdir(parents=True, exist_ok=True)

    def _new_job(self, kind: str, target: str) -> _ManagedJob:
        job_id = f"job_{uuid.uuid4().hex[:10]}"
        log_path = self._log_dir / f"{job_id}.log"
        job = _ManagedJob(job_id=job_id, kind=kind, target=target, log_path=log_path)
        self._jobs[job_id] = job
        self._sync(job)
        return job

    def _sync(self, job: _ManagedJob) -> None:
        self._state.upsert_job(
            JobSnapshot(
                job_id=job.job_id,
                kind=job.kind,
                target=job.target,
                status=job.status,
                created_at=job.created_at,
                started_at=job.started_at,
                finished_at=job.finished_at,
                exit_code=job.exit_code,
                progress=job.progress,
                error=job.error,
                log_path=str(job.log_path),
            )
        )

    def submit_coroutine(
        self,
        *,
        kind: str,
        target: str,
        coro_factory: Callable[[JobLogger], Awaitable[Any]],
        timeout_sec: float | None = None,
    ) -> str:
        job = self._new_job(kind=kind, target=target)

        async def _runner() -> Any:
            logger = JobLogger(job, self._state)
            job.status = "running"
            job.started_at = time.time()
            self._sync(job)
            logger.write_line(f"START kind={kind} target={target}")
            try:
                coro = coro_factory(logger)
                if timeout_sec is not None and timeout_sec > 0:
                    result = await asyncio.wait_for(coro, timeout=timeout_sec)
                else:
                    result = await coro
                job.result = result
                job.status = "succeeded"
                job.exit_code = 0
                job.progress = "completed"
                logger.write_line("DONE status=succeeded")
                return result
            except asyncio.TimeoutError:
                job.status = "timed_out"
                job.error = f"Job timed out after {timeout_sec}s"
                logger.write_line(f"TIMEOUT after {timeout_sec}s")
                return None
            except asyncio.CancelledError:
                job.status = "cancelled"
                job.error = "Cancelled by user or emergency stop"
                logger.write_line("CANCELLED")
                raise
            except Exception as exc:
                job.status = "failed"
                job.error = str(exc)
                job.exit_code = 1
                logger.write_line(f"ERROR {type(exc).__name__}: {exc}")
                return None
            finally:
                job.finished_at = time.time()
                self._sync(job)
                logger.close()

        job.task = asyncio.create_task(_runner(), name=f"job-{job.job_id}")
        return job.job_id

    def submit_subprocess(
        self,
        *,
        kind: str,
        target: str,
        cmd: list[str],
        cwd: str | Path | None = None,
        env: dict[str, str] | None = None,
        timeout_sec: float = 180.0,
        semaphore: asyncio.Semaphore | None = None,
        on_start: Callable[[], None] | None = None,
        on_end: Callable[[], None] | None = None,
    ) -> str:
        job = self._new_job(kind=kind, target=target)

        async def _runner() -> dict[str, Any]:
            logger = JobLogger(job, self._state)
            acquired = False
            started_cb_fired = False
            stdout_lines: list[str] = []
            stderr_lines: list[str] = []
            try:
                if semaphore is not None:
                    job.progress = "waiting for concurrency slot"
                    self._sync(job)
                    await semaphore.acquire()
                    acquired = True

                if job.cancel_requested:
                    raise asyncio.CancelledError()

                job.status = "running"
                job.started_at = time.time()
                job.progress = "running subprocess"
                self._sync(job)
                if on_start is not None:
                    on_start()
                    started_cb_fired = True

                logger.write_line(f"EXEC cwd={cwd or os.getcwd()} cmd={cmd}")

                creationflags = 0
                if os.name == "nt":
                    creationflags = getattr(asyncio.subprocess, "CREATE_NO_WINDOW", 0x08000000)

                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=str(cwd) if cwd is not None else None,
                    env=env,
                    **({"creationflags": creationflags} if os.name == "nt" else {}),
                )
                job.process = proc

                async def _pump(stream: asyncio.StreamReader | None, prefix: str, sink: list[str]) -> None:
                    if stream is None:
                        return
                    while True:
                        raw = await stream.readline()
                        if not raw:
                            break
                        text = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                        sink.append(text)
                        logger.write_line(f"{prefix}{text}")

                pump_out = asyncio.create_task(_pump(proc.stdout, "", stdout_lines))
                pump_err = asyncio.create_task(_pump(proc.stderr, "[stderr] ", stderr_lines))

                try:
                    await asyncio.wait_for(
                        asyncio.gather(proc.wait(), pump_out, pump_err),
                        timeout=timeout_sec,
                    )
                except asyncio.TimeoutError:
                    if proc.pid:
                        kill_process_tree(proc.pid)
                    try:
                        await asyncio.wait_for(asyncio.gather(pump_out, pump_err, return_exceptions=True), timeout=2.0)
                    except asyncio.TimeoutError:
                        pump_out.cancel()
                        pump_err.cancel()
                    job.status = "timed_out"
                    job.exit_code = -1
                    job.error = f"Process timed out after {timeout_sec}s and was terminated"
                    logger.write_line(f"TIMEOUT killed pid={proc.pid}")
                    result = {
                        "job_id": job.job_id,
                        "status": job.status,
                        "exit_code": job.exit_code,
                        "elapsed_sec": round(time.time() - (job.started_at or job.created_at), 3),
                        "stdout_tail": "\n".join(stdout_lines[-80:]),
                        "stderr_tail": "\n".join(stderr_lines[-80:]),
                        "log_path": str(job.log_path),
                        "error": job.error,
                    }
                    job.result = result
                    return result

                rc = proc.returncode if proc.returncode is not None else -1
                job.exit_code = rc
                job.status = "succeeded" if rc == 0 else "failed"
                if rc != 0:
                    job.error = f"Process exited with code {rc}"
                job.progress = f"exited ({rc})"
                logger.write_line(f"EXIT code={rc}")
                result = {
                    "job_id": job.job_id,
                    "status": job.status,
                    "exit_code": rc,
                    "elapsed_sec": round(time.time() - (job.started_at or job.created_at), 3),
                    "stdout_tail": "\n".join(stdout_lines[-80:]),
                    "stderr_tail": "\n".join(stderr_lines[-80:]),
                    "log_path": str(job.log_path),
                }
                if job.error:
                    result["error"] = job.error
                job.result = result
                return result

            except asyncio.CancelledError:
                if job.process and job.process.pid:
                    kill_process_tree(job.process.pid)
                job.status = "cancelled"
                job.exit_code = -1
                job.error = "Cancelled by user or emergency stop"
                logger.write_line("CANCELLED process killed")
                raise
            except Exception as exc:
                job.status = "failed"
                job.exit_code = -1
                job.error = f"{type(exc).__name__}: {exc}"
                logger.write_line(f"EXCEPTION {job.error}")
                result = {
                    "job_id": job.job_id,
                    "status": "failed",
                    "exit_code": -1,
                    "elapsed_sec": round(time.time() - (job.started_at or job.created_at), 3),
                    "stdout_tail": "\n".join(stdout_lines[-80:]),
                    "stderr_tail": "\n".join(stderr_lines[-80:]),
                    "log_path": str(job.log_path),
                    "error": job.error,
                }
                job.result = result
                return result
            finally:
                job.process = None
                job.finished_at = time.time()
                if started_cb_fired and on_end is not None:
                    on_end()
                if acquired and semaphore is not None:
                    semaphore.release()
                self._sync(job)
                logger.close()

        job.task = asyncio.create_task(_runner(), name=f"job-{job.job_id}")
        return job.job_id

    async def wait_job(self, job_id: str) -> dict[str, Any]:
        job = self._jobs.get(job_id)
        if job is None:
            raise KeyError(f"Unknown job_id: {job_id}")
        if job.task is not None:
            try:
                await job.task
            except asyncio.CancelledError:
                pass
        return self.get_status(job_id)

    def get_status(self, job_id: str) -> dict[str, Any]:
        job = self._jobs.get(job_id)
        if job is None:
            raise KeyError(f"Unknown job_id: {job_id}")
        elapsed = max(0.0, (job.finished_at or time.time()) - (job.started_at or job.created_at))
        payload: dict[str, Any] = {
            "job_id": job.job_id,
            "kind": job.kind,
            "target": job.target,
            "status": job.status,
            "elapsed_sec": round(elapsed, 3),
            "exit_code": job.exit_code,
            "progress": job.progress,
            "log_path": str(job.log_path),
        }
        if job.error:
            payload["error"] = job.error
        if job.result is not None and job.status in ("succeeded", "failed", "timed_out"):
            payload["result"] = job.result
        return payload

    def get_logs(self, job_id: str, tail_lines: int = 100) -> dict[str, Any]:
        job = self._jobs.get(job_id)
        if job is None:
            raise KeyError(f"Unknown job_id: {job_id}")
        tail_lines = max(1, min(int(tail_lines), 5000))
        if not job.log_path.exists():
            return {"job_id": job_id, "status": job.status, "total_lines": 0, "lines": []}
        lines = job.log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        return {
            "job_id": job_id,
            "status": job.status,
            "total_lines": len(lines),
            "lines": lines[-tail_lines:],
        }

    async def cancel_job(self, job_id: str) -> dict[str, Any]:
        job = self._jobs.get(job_id)
        if job is None:
            raise KeyError(f"Unknown job_id: {job_id}")
        job.cancel_requested = True
        if job.process and job.process.pid:
            kill_process_tree(job.process.pid)
        if job.task and not job.task.done():
            job.task.cancel()
            try:
                await asyncio.wait_for(job.task, timeout=3.0)
            except (asyncio.CancelledError, asyncio.TimeoutError):
                pass
        if job.status in ("queued", "running"):
            job.status = "cancelled"
            job.finished_at = time.time()
            job.error = "Cancelled"
            self._sync(job)
        return self.get_status(job_id)

    async def kill_all(self) -> int:
        active_ids = [
            jid for jid, job in self._jobs.items() if job.status in ("queued", "running")
        ]
        for jid in active_ids:
            try:
                await self.cancel_job(jid)
            except Exception:
                pass
        return len(active_ids)

    def dump_summary_json(self) -> str:
        return json.dumps([self.get_status(jid) for jid in self._jobs], ensure_ascii=False)
