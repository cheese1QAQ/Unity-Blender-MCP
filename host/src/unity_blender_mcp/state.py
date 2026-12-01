"""Thread-safe shared runtime state between background asyncio engine and 60 FPS ImGui UI."""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Literal

JobStatus = Literal["queued", "running", "succeeded", "failed", "cancelled", "timed_out"]
TunnelConnState = Literal["disabled", "disconnected", "connecting", "connected", "error"]
UnityConnState = Literal["unknown", "online", "compiling", "busy", "offline"]


@dataclass
class AuditEntry:
    seq: int
    timestamp: float
    tool_name: str
    args_summary: str
    duration_ms: float
    ok: bool
    error: str = ""
    client_id: str = ""


@dataclass
class JobSnapshot:
    job_id: str
    kind: str  # "blender" | "python" | "unity_menu" | "unity_pipeline"
    target: str
    status: JobStatus
    created_at: float
    started_at: float | None = None
    finished_at: float | None = None
    exit_code: int | None = None
    progress: str = ""
    error: str = ""
    log_path: str = ""
    recent_logs: list[str] = field(default_factory=list)

    @property
    def elapsed_sec(self) -> float:
        start = self.started_at or self.created_at
        end = self.finished_at or time.time()
        return max(0.0, end - start)


@dataclass
class TunnelSnapshot:
    mode: str = "local"
    state: TunnelConnState = "disabled"
    public_url: str = ""
    rtt_ms: float | None = None
    reconnect_count: int = 0
    last_heartbeat_ts: float | None = None
    last_error: str = ""
    active_sessions: int = 0
    total_requests: int = 0
    image_bytes_sent: int = 0


@dataclass
class UnitySnapshot:
    status: UnityConnState = "unknown"
    mcp_url: str = ""
    active_scene: str = ""
    is_dirty: bool | None = None
    lock_holder: str = ""
    lock_queue: list[str] = field(default_factory=list)
    last_check_ts: float | None = None
    last_error: str = ""
    editor_log_path: str = ""
    editor_log_offset: int = 0


@dataclass
class BlenderPoolSnapshot:
    running_count: int = 0
    max_concurrency: int = 2
    blender_exe: str = ""
    blender_version: str = ""
    active_scripts: list[str] = field(default_factory=list)
    live_enabled: bool = False
    live_status: str = "disabled"  # "disabled" | "online" | "offline"
    live_scene: str = ""


@dataclass
class UpdaterSnapshot:
    current_version: str = ""
    latest_version: str = ""
    status: str = "idle"  # "idle" | "checking" | "up_to_date" | "available" | "downloading" | "verifying" | "extracting" | "restarting" | "ready_manual" | "error"
    progress: float = 0.0
    downloaded_mb: float = 0.0
    total_mb: float = 0.0
    release_notes: str = ""
    release_url: str = ""
    has_asset: bool = False
    can_self_update: bool = False
    error: str = ""


@dataclass
class MetricPoint:
    timestamp: float
    rtt_ms: float
    running_jobs: int
    total_requests: int


@dataclass
class StateSnapshot:
    server_status: str
    local_url: str
    started_at: float
    paused: bool
    read_only: bool
    tunnel: TunnelSnapshot
    unity: UnitySnapshot
    blender: BlenderPoolSnapshot
    updater: UpdaterSnapshot
    jobs: list[JobSnapshot]
    audit_logs: list[AuditEntry]
    metrics: list[MetricPoint]


class RuntimeState:
    """Lock-protected state container optimized for non-blocking UI snapshots."""

    def __init__(self, max_audit: int = 2000, max_job_tail: int = 300) -> None:
        self._lock = threading.RLock()
        self._started_at = time.time()
        self._server_status = "starting"
        self._local_url = "http://127.0.0.1:8765/mcp"
        self._paused = False
        self._read_only = False

        self._tunnel = TunnelSnapshot()
        self._unity = UnitySnapshot()
        self._blender = BlenderPoolSnapshot()
        self._updater = UpdaterSnapshot()

        self._jobs: dict[str, JobSnapshot] = {}
        self._job_log_deques: dict[str, deque[str]] = {}
        self._max_job_tail = max_job_tail

        self._audit_seq = 0
        self._audit_logs: deque[AuditEntry] = deque(maxlen=max_audit)
        self._metrics: deque[MetricPoint] = deque(maxlen=180)

    # --- Server ---
    def set_server(
        self,
        *,
        status: str | None = None,
        local_url: str | None = None,
        paused: bool | None = None,
        read_only: bool | None = None,
    ) -> None:
        with self._lock:
            if status is not None:
                self._server_status = status
            if local_url is not None:
                self._local_url = local_url
            if paused is not None:
                self._paused = paused
            if read_only is not None:
                self._read_only = read_only

    # --- Tunnel ---
    def update_tunnel(
        self,
        *,
        mode: str | None = None,
        state: TunnelConnState | None = None,
        public_url: str | None = None,
        rtt_ms: float | None = None,
        clear_rtt: bool = False,
        reconnect_count: int | None = None,
        last_heartbeat_ts: float | None = None,
        last_error: str | None = None,
    ) -> None:
        with self._lock:
            if mode is not None:
                self._tunnel.mode = mode
            if state is not None:
                self._tunnel.state = state
            if public_url is not None:
                self._tunnel.public_url = public_url
            if clear_rtt:
                self._tunnel.rtt_ms = None
            elif rtt_ms is not None:
                self._tunnel.rtt_ms = rtt_ms
            if reconnect_count is not None:
                self._tunnel.reconnect_count = reconnect_count
            if last_heartbeat_ts is not None:
                self._tunnel.last_heartbeat_ts = last_heartbeat_ts
            if last_error is not None:
                self._tunnel.last_error = last_error

    def record_request_start(self) -> None:
        with self._lock:
            self._tunnel.active_sessions += 1
            self._tunnel.total_requests += 1

    def record_request_end(self) -> None:
        with self._lock:
            self._tunnel.active_sessions = max(0, self._tunnel.active_sessions - 1)

    def add_image_bytes(self, nbytes: int) -> None:
        with self._lock:
            self._tunnel.image_bytes_sent += max(0, nbytes)

    # --- Unity ---
    def update_unity(
        self,
        *,
        status: UnityConnState | None = None,
        mcp_url: str | None = None,
        active_scene: str | None = None,
        is_dirty: bool | None = None,
        lock_holder: str | None = None,
        lock_queue: list[str] | None = None,
        last_check_ts: float | None = None,
        last_error: str | None = None,
        editor_log_path: str | None = None,
        editor_log_offset: int | None = None,
    ) -> None:
        with self._lock:
            if status is not None:
                self._unity.status = status
            if mcp_url is not None:
                self._unity.mcp_url = mcp_url
            if active_scene is not None:
                self._unity.active_scene = active_scene
            if is_dirty is not None:
                self._unity.is_dirty = is_dirty
            if lock_holder is not None:
                self._unity.lock_holder = lock_holder
            if lock_queue is not None:
                self._unity.lock_queue = list(lock_queue)
            if last_check_ts is not None:
                self._unity.last_check_ts = last_check_ts
            if last_error is not None:
                self._unity.last_error = last_error
            if editor_log_path is not None:
                self._unity.editor_log_path = editor_log_path
            if editor_log_offset is not None:
                self._unity.editor_log_offset = editor_log_offset

    # --- Blender ---
    def update_blender(
        self,
        *,
        running_count: int | None = None,
        max_concurrency: int | None = None,
        blender_exe: str | None = None,
        blender_version: str | None = None,
        active_scripts: list[str] | None = None,
        live_enabled: bool | None = None,
        live_status: str | None = None,
        live_scene: str | None = None,
    ) -> None:
        with self._lock:
            if running_count is not None:
                self._blender.running_count = running_count
            if max_concurrency is not None:
                self._blender.max_concurrency = max_concurrency
            if blender_exe is not None:
                self._blender.blender_exe = blender_exe
            if blender_version is not None:
                self._blender.blender_version = blender_version
            if active_scripts is not None:
                self._blender.active_scripts = list(active_scripts)
            if live_enabled is not None:
                self._blender.live_enabled = live_enabled
            if live_status is not None:
                self._blender.live_status = live_status
            if live_scene is not None:
                self._blender.live_scene = live_scene

    # --- Updater ---
    def update_updater(
        self,
        *,
        current_version: str | None = None,
        latest_version: str | None = None,
        status: str | None = None,
        progress: float | None = None,
        downloaded_mb: float | None = None,
        total_mb: float | None = None,
        release_notes: str | None = None,
        release_url: str | None = None,
        has_asset: bool | None = None,
        can_self_update: bool | None = None,
        error: str | None = None,
    ) -> None:
        with self._lock:
            if current_version is not None:
                self._updater.current_version = current_version
            if latest_version is not None:
                self._updater.latest_version = latest_version
            if status is not None:
                self._updater.status = status
            if progress is not None:
                self._updater.progress = progress
            if downloaded_mb is not None:
                self._updater.downloaded_mb = downloaded_mb
            if total_mb is not None:
                self._updater.total_mb = total_mb
            if release_notes is not None:
                self._updater.release_notes = release_notes
            if release_url is not None:
                self._updater.release_url = release_url
            if has_asset is not None:
                self._updater.has_asset = has_asset
            if can_self_update is not None:
                self._updater.can_self_update = can_self_update
            if error is not None:
                self._updater.error = error

    # --- Jobs ---
    def upsert_job(self, job: JobSnapshot) -> None:
        with self._lock:
            if job.job_id not in self._job_log_deques:
                self._job_log_deques[job.job_id] = deque(maxlen=self._max_job_tail)
            self._jobs[job.job_id] = JobSnapshot(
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
                log_path=job.log_path,
                recent_logs=list(self._job_log_deques[job.job_id]),
            )

    def append_job_log(self, job_id: str, line: str) -> None:
        with self._lock:
            dq = self._job_log_deques.setdefault(job_id, deque(maxlen=self._max_job_tail))
            dq.append(line)
            if job_id in self._jobs:
                self._jobs[job_id].recent_logs = list(dq)

    def get_job_snapshot(self, job_id: str) -> JobSnapshot | None:
        with self._lock:
            j = self._jobs.get(job_id)
            if j is None:
                return None
            return JobSnapshot(
                job_id=j.job_id,
                kind=j.kind,
                target=j.target,
                status=j.status,
                created_at=j.created_at,
                started_at=j.started_at,
                finished_at=j.finished_at,
                exit_code=j.exit_code,
                progress=j.progress,
                error=j.error,
                log_path=j.log_path,
                recent_logs=list(self._job_log_deques.get(job_id, ())),
            )

    # --- Audit ---
    def record_audit(
        self,
        *,
        tool_name: str,
        args_summary: str,
        duration_ms: float,
        ok: bool,
        error: str = "",
        client_id: str = "",
    ) -> AuditEntry:
        with self._lock:
            self._audit_seq += 1
            entry = AuditEntry(
                seq=self._audit_seq,
                timestamp=time.time(),
                tool_name=tool_name,
                args_summary=args_summary[:240],
                duration_ms=duration_ms,
                ok=ok,
                error=error[:400],
                client_id=client_id,
            )
            self._audit_logs.append(entry)
            return entry

    def sample_metrics(self) -> None:
        with self._lock:
            running_jobs = sum(
                1 for j in self._jobs.values() if j.status in ("queued", "running")
            )
            self._metrics.append(
                MetricPoint(
                    timestamp=time.time(),
                    rtt_ms=self._tunnel.rtt_ms or 0.0,
                    running_jobs=running_jobs,
                    total_requests=self._tunnel.total_requests,
                )
            )

    # --- Snapshot for UI ---
    def snapshot(self) -> StateSnapshot:
        with self._lock:
            jobs = sorted(
                (
                    JobSnapshot(
                        job_id=j.job_id,
                        kind=j.kind,
                        target=j.target,
                        status=j.status,
                        created_at=j.created_at,
                        started_at=j.started_at,
                        finished_at=j.finished_at,
                        exit_code=j.exit_code,
                        progress=j.progress,
                        error=j.error,
                        log_path=j.log_path,
                        recent_logs=list(self._job_log_deques.get(j.job_id, ())),
                    )
                    for j in self._jobs.values()
                ),
                key=lambda x: x.created_at,
                reverse=True,
            )
            return StateSnapshot(
                server_status=self._server_status,
                local_url=self._local_url,
                started_at=self._started_at,
                paused=self._paused,
                read_only=self._read_only,
                tunnel=TunnelSnapshot(
                    mode=self._tunnel.mode,
                    state=self._tunnel.state,
                    public_url=self._tunnel.public_url,
                    rtt_ms=self._tunnel.rtt_ms,
                    reconnect_count=self._tunnel.reconnect_count,
                    last_heartbeat_ts=self._tunnel.last_heartbeat_ts,
                    last_error=self._tunnel.last_error,
                    active_sessions=self._tunnel.active_sessions,
                    total_requests=self._tunnel.total_requests,
                    image_bytes_sent=self._tunnel.image_bytes_sent,
                ),
                unity=UnitySnapshot(
                    status=self._unity.status,
                    mcp_url=self._unity.mcp_url,
                    active_scene=self._unity.active_scene,
                    is_dirty=self._unity.is_dirty,
                    lock_holder=self._unity.lock_holder,
                    lock_queue=list(self._unity.lock_queue),
                    last_check_ts=self._unity.last_check_ts,
                    last_error=self._unity.last_error,
                    editor_log_path=self._unity.editor_log_path,
                    editor_log_offset=self._unity.editor_log_offset,
                ),
                blender=BlenderPoolSnapshot(
                    running_count=self._blender.running_count,
                    max_concurrency=self._blender.max_concurrency,
                    blender_exe=self._blender.blender_exe,
                    blender_version=self._blender.blender_version,
                    active_scripts=list(self._blender.active_scripts),
                    live_enabled=self._blender.live_enabled,
                    live_status=self._blender.live_status,
                    live_scene=self._blender.live_scene,
                ),
                updater=UpdaterSnapshot(
                    current_version=self._updater.current_version,
                    latest_version=self._updater.latest_version,
                    status=self._updater.status,
                    progress=self._updater.progress,
                    downloaded_mb=self._updater.downloaded_mb,
                    total_mb=self._updater.total_mb,
                    release_notes=self._updater.release_notes,
                    release_url=self._updater.release_url,
                    has_asset=self._updater.has_asset,
                    can_self_update=self._updater.can_self_update,
                    error=self._updater.error,
                ),
                jobs=jobs,
                audit_logs=list(self._audit_logs),
                metrics=list(self._metrics),
            )
