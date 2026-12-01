"""Module D: Unity Orchestrator with global FIFO mutex, Domain Reload recovery, and Editor.log tailing."""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Sequence

import httpx

from ..config import AppConfig
from ..jobs import JobLogger, JobManager
from ..state import RuntimeState


class UnityMutex:
    """Global single-concurrency FIFO mutex for all Unity Editor operations (Iron Rule #6)."""

    def __init__(self, state: RuntimeState) -> None:
        self._state = state
        self._lock = asyncio.Lock()
        self._holder: str = ""
        self._queue: deque[str] = deque()

    def _sync(self) -> None:
        self._state.update_unity(
            lock_holder=self._holder,
            lock_queue=list(self._queue),
        )

    @asynccontextmanager
    async def acquire(self, label: str) -> AsyncIterator[None]:
        self._queue.append(label)
        self._sync()
        try:
            await self._lock.acquire()
        except BaseException:
            try:
                self._queue.remove(label)
            except ValueError:
                pass
            self._sync()
            raise

        try:
            try:
                self._queue.remove(label)
            except ValueError:
                pass
            self._holder = label
            self._sync()
            yield
        finally:
            self._holder = ""
            self._lock.release()
            self._sync()


class EditorLogReader:
    """Direct reader for Windows %LOCALAPPDATA%\\Unity\\Editor\\Editor.log with incremental markers."""

    def __init__(self, get_config: Callable[[], AppConfig], state: RuntimeState) -> None:
        self._get_config = get_config
        self._state = state
        self._markers: dict[str, tuple[int, int]] = {}  # marker -> (line_no, file_size)

    def read(
        self,
        *,
        tail_lines: int = 120,
        grep_regex: str | None = None,
        since_marker: str | None = None,
    ) -> dict[str, Any]:
        cfg = self._get_config()
        log_path = cfg.resolved_editor_log_path()
        self._state.update_unity(editor_log_path=str(log_path))

        if not log_path.exists():
            return {
                "exists": False,
                "path": str(log_path),
                "total_lines": 0,
                "lines": [],
                "error": f"Editor.log not found at {log_path}",
            }

        raw_bytes = log_path.read_bytes()
        file_size = len(raw_bytes)
        all_lines = raw_bytes.decode("utf-8", errors="replace").splitlines()
        total_lines = len(all_lines)
        self._state.update_unity(editor_log_offset=total_lines)

        start_idx = 0
        reset_detected = False
        if since_marker is not None:
            key = str(since_marker)
            if key.isdigit():
                start_idx = min(int(key), total_lines)
            elif key in self._markers:
                prev_line, prev_size = self._markers[key]
                if file_size < prev_size or prev_line > total_lines:
                    # Unity restarted and truncated Editor.log
                    start_idx = 0
                    reset_detected = True
                else:
                    start_idx = prev_line
            else:
                # First time seeing this named marker -> read last tail_lines and save marker
                start_idx = max(0, total_lines - max(1, int(tail_lines)))
            # Advance named marker to current EOF for next incremental call
            if not key.isdigit():
                self._markers[key] = (total_lines, file_size)
            selected = all_lines[start_idx:]
        else:
            selected = all_lines

        if grep_regex:
            rx = re.compile(grep_regex, re.IGNORECASE)
            selected = [ln for ln in selected if rx.search(ln)]

        tail_n = max(1, min(int(tail_lines), 2000))
        truncated = len(selected) > tail_n
        output_lines = selected[-tail_n:]

        return {
            "exists": True,
            "path": str(log_path),
            "file_size_bytes": file_size,
            "total_lines": total_lines,
            "next_line_marker": str(total_lines),
            "reset_detected": reset_detected,
            "returned_count": len(output_lines),
            "truncated": truncated,
            "lines": output_lines,
        }


class UnityMCPClient:
    """Resilient MCP Streamable HTTP client targeting local Unity Editor MCP."""

    def __init__(self, get_config: Callable[[], AppConfig]) -> None:
        self._get_config = get_config
        self._session_id: str | None = None
        self._rpc_id = 0
        self._available_tools: set[str] = set()

    def reset_session(self) -> None:
        self._session_id = None
        self._available_tools.clear()

    def _next_id(self) -> int:
        self._rpc_id += 1
        return self._rpc_id

    @staticmethod
    def _parse_mcp_http_response(resp: httpx.Response) -> dict[str, Any]:
        ctype = resp.headers.get("content-type", "").lower()
        if "text/event-stream" in ctype:
            last_data: dict[str, Any] | None = None
            for line in resp.text.splitlines():
                if line.startswith("data:"):
                    payload = line[5:].strip()
                    if not payload:
                        continue
                    try:
                        parsed = json.loads(payload)
                        if isinstance(parsed, dict):
                            last_data = parsed
                    except json.JSONDecodeError:
                        continue
            if last_data is not None:
                return last_data
            raise RuntimeError(f"Empty SSE stream from Unity MCP (status={resp.status_code})")
        if not resp.text.strip():
            return {}
        return resp.json()

    async def _post_rpc(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        is_notification: bool = False,
        timeout_sec: float | None = None,
    ) -> dict[str, Any]:
        cfg = self._get_config()
        url = cfg.unity.mcp_url
        timeout = timeout_sec or cfg.unity.rpc_timeout_sec
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id

        body: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if not is_notification:
            body["id"] = self._next_id()
        if params is not None:
            body["params"] = params

        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(url, json=body, headers=headers)
            if "mcp-session-id" in resp.headers:
                self._session_id = resp.headers["mcp-session-id"]
            if resp.status_code in (400, 404) and self._session_id and method != "initialize":
                # Session invalidated (e.g. after Domain Reload)
                self.reset_session()
                raise ConnectionResetError(f"Unity MCP session expired (HTTP {resp.status_code})")
            resp.raise_for_status()
            if is_notification or resp.status_code == 202:
                return {}
            data = self._parse_mcp_http_response(resp)
            if "error" in data and data["error"]:
                err = data["error"]
                raise RuntimeError(f"Unity MCP error: {err}")
            return data.get("result", data)

    async def ensure_initialized(self, timeout_sec: float | None = None) -> None:
        if self._session_id is not None and self._available_tools:
            return
        await self._post_rpc(
            "initialize",
            {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "unity-blender-mcp-host", "version": "0.1.0"},
            },
            timeout_sec=timeout_sec,
        )
        try:
            await self._post_rpc("notifications/initialized", is_notification=True, timeout_sec=5.0)
        except Exception:
            pass
        tools_res = await self._post_rpc("tools/list", {}, timeout_sec=timeout_sec)
        tools = tools_res.get("tools", []) if isinstance(tools_res, dict) else []
        self._available_tools = {
            str(t.get("name")) for t in tools if isinstance(t, dict) and t.get("name")
        }

    async def call_tool(
        self,
        candidate_names: Sequence[str],
        arguments: dict[str, Any],
        *,
        timeout_sec: float | None = None,
    ) -> dict[str, Any]:
        for attempt in range(2):
            try:
                await self.ensure_initialized(timeout_sec=timeout_sec)
                chosen = next(
                    (n for n in candidate_names if n in self._available_tools),
                    candidate_names[0],
                )
                return await self._post_rpc(
                    "tools/call",
                    {"name": chosen, "arguments": arguments},
                    timeout_sec=timeout_sec,
                )
            except ConnectionResetError:
                self.reset_session()
                if attempt == 1:
                    raise
        raise RuntimeError("Unity MCP tool call failed after retry")

    async def ping(self, timeout_sec: float = 5.0) -> list[str]:
        self.reset_session()
        await self.ensure_initialized(timeout_sec=timeout_sec)
        return sorted(self._available_tools)


class UnityOrchestrator:
    """High-level Unity controller implementing all 7 Module D tools + pipeline orchestration."""

    def __init__(
        self,
        get_config: Callable[[], AppConfig],
        state: RuntimeState,
        jobs: JobManager,
        compute_runner: Any = None,
    ) -> None:
        self._get_config = get_config
        self._state = state
        self._jobs = jobs
        self._compute_runner = compute_runner
        self.mutex = UnityMutex(state)
        self.client = UnityMCPClient(get_config)
        self.editor_log = EditorLogReader(get_config, state)
        cfg = get_config()
        self._state.update_unity(
            mcp_url=cfg.unity.mcp_url,
            editor_log_path=str(cfg.resolved_editor_log_path()),
        )

    def sync_config(self, cfg: AppConfig) -> None:
        self._state.update_unity(
            mcp_url=cfg.unity.mcp_url,
            editor_log_path=str(cfg.resolved_editor_log_path()),
        )

    @staticmethod
    def _extract_result_payload(raw: dict[str, Any]) -> Any:
        """Unwrap MCP tools/call result content blocks into structured dict/text."""
        if not isinstance(raw, dict):
            return raw
        if "structuredContent" in raw and raw["structuredContent"] is not None:
            return raw["structuredContent"]
        content = raw.get("content")
        if isinstance(content, list) and content:
            texts: list[str] = []
            for item in content:
                if isinstance(item, dict) and item.get("type") == "text":
                    texts.append(str(item.get("text", "")))
            joined = "\n".join(texts).strip()
            if joined:
                try:
                    return json.loads(joined)
                except json.JSONDecodeError:
                    return {"text": joined}
        return raw

    def _update_scene_metadata(self, payload: Any) -> None:
        if not isinstance(payload, dict):
            return
        data = payload.get("data", payload)
        if not isinstance(data, dict):
            return
        name = data.get("name") or data.get("sceneName") or data.get("path")
        dirty = data.get("isDirty")
        if dirty is None:
            dirty = data.get("is_dirty")
        self._state.update_unity(
            active_scene=str(name) if name is not None else None,
            is_dirty=bool(dirty) if dirty is not None else None,
        )

    async def probe_health(self) -> dict[str, Any]:
        """Check Unity MCP reachability and update RuntimeState (used by UI Test button)."""
        cfg = self._get_config()
        self._state.update_unity(
            mcp_url=cfg.unity.mcp_url,
            editor_log_path=str(cfg.resolved_editor_log_path()),
        )
        try:
            tools = await self.client.ping(timeout_sec=5.0)
            self._state.update_unity(
                status="online",
                last_check_ts=time.time(),
                last_error="",
            )
            return {"online": True, "mcp_url": cfg.unity.mcp_url, "tool_count": len(tools), "tools": tools}
        except Exception as exc:
            self._state.update_unity(
                status="offline",
                last_check_ts=time.time(),
                last_error=str(exc),
            )
            return {"online": False, "mcp_url": cfg.unity.mcp_url, "error": str(exc)}

    async def wait_unity_ready(
        self,
        timeout_sec: float | None = None,
        poll_interval_sec: float | None = None,
        logger: JobLogger | None = None,
    ) -> dict[str, Any]:
        """Poll local Unity MCP until responsive after Domain Reload or main-thread freeze."""
        cfg = self._get_config()
        deadline = time.monotonic() + (timeout_sec or cfg.unity.ready_timeout_sec)
        interval = poll_interval_sec or cfg.unity.ready_poll_interval_sec
        attempts = 0
        start_ts = time.monotonic()
        last_err = ""
        self._state.update_unity(status="compiling")

        while time.monotonic() < deadline:
            attempts += 1
            try:
                tools = await self.client.ping(timeout_sec=min(8.0, cfg.unity.rpc_timeout_sec))
                elapsed = round(time.monotonic() - start_ts, 2)
                self._state.update_unity(
                    status="online",
                    last_check_ts=time.time(),
                    last_error="",
                )
                if logger:
                    logger.write_line(
                        f"Unity ready after {elapsed}s ({attempts} probe(s), {len(tools)} tools)"
                    )
                return {
                    "ready": True,
                    "attempts": attempts,
                    "elapsed_sec": elapsed,
                    "tool_count": len(tools),
                }
            except Exception as exc:
                last_err = str(exc)
                self._state.update_unity(
                    status="compiling",
                    last_check_ts=time.time(),
                    last_error=last_err,
                )
                if logger and (attempts == 1 or attempts % 5 == 0):
                    logger.write_line(f"Waiting for Unity ready (attempt {attempts}): {last_err}")
                await asyncio.sleep(interval)

        self._state.update_unity(status="offline", last_error=f"Timed out: {last_err}")
        raise TimeoutError(
            f"Unity Editor did not become ready within {timeout_sec or cfg.unity.ready_timeout_sec}s. "
            f"Last error: {last_err}"
        )

    # --- Tool 12: unity_refresh ---
    async def unity_refresh(
        self,
        scope: str = "all",
        compile: bool = True,
        wait_ready: bool = True,
        timeout_sec: float = 180.0,
        _held_lock: bool = False,
        _logger: JobLogger | None = None,
    ) -> dict[str, Any]:
        async def _impl() -> dict[str, Any]:
            self._state.update_unity(status="compiling")
            reloaded_disconnect = False
            raw_res: Any = None
            try:
                raw = await self.client.call_tool(
                    ("refresh_unity", "manage_editor", "unity_refresh"),
                    {
                        "mode": "force",
                        "scope": scope,
                        "compile": "request" if compile else "none",
                        "wait_for_ready": False,
                    },
                    timeout_sec=min(30.0, float(timeout_sec)),
                )
                raw_res = self._extract_result_payload(raw)
            except (httpx.HTTPError, ConnectionError, TimeoutError, RuntimeError) as exc:
                # Domain reload commonly drops active HTTP/WS connection — expected!
                reloaded_disconnect = True
                raw_res = {"disconnected_during_reload": True, "detail": str(exc)}
                if _logger:
                    _logger.write_line(f"unity_refresh disconnected during reload (recovering): {exc}")

            ready_info: dict[str, Any] | None = None
            if wait_ready:
                # Small pause so Unity actually begins Domain Reload before first probe
                await asyncio.sleep(1.0)
                ready_info = await self.wait_unity_ready(
                    timeout_sec=timeout_sec,
                    logger=_logger,
                )

            return {
                "scope": scope,
                "compile": compile,
                "reloaded_disconnect": reloaded_disconnect,
                "refresh_response": raw_res,
                "ready": ready_info,
            }

        if _held_lock:
            return await _impl()
        async with self.mutex.acquire(f"unity_refresh({scope})"):
            return await _impl()

    # --- Tool 14: unity_scene ---
    async def unity_scene(
        self,
        action: str = "get_active",
        parent: str | None = None,
        max_depth: int = 2,
        page_size: int = 50,
        _held_lock: bool = False,
    ) -> dict[str, Any]:
        async def _impl() -> dict[str, Any]:
            args: dict[str, Any] = {"action": action}
            if action == "get_hierarchy":
                args["max_depth"] = max(1, int(max_depth))
                args["page_size"] = max(1, min(int(page_size), 500))
                if parent:
                    args["parent"] = parent
            raw = await self.client.call_tool(
                ("manage_scene", "unity_scene"),
                args,
            )
            payload = self._extract_result_payload(raw)
            if action in ("get_active", "save"):
                self._update_scene_metadata(payload)
                if action == "save":
                    self._state.update_unity(is_dirty=False)
            self._state.update_unity(status="online", last_check_ts=time.time(), last_error="")
            return {"action": action, "result": payload}

        if _held_lock:
            return await _impl()
        async with self.mutex.acquire(f"unity_scene({action})"):
            return await _impl()

    # --- Tool 13: unity_run_menu ---
    async def unity_run_menu(
        self,
        menu_path: str,
        save_before: bool = False,
        async_job: bool = True,
        timeout_sec: float = 300.0,
        _held_lock: bool = False,
        _logger: JobLogger | None = None,
    ) -> dict[str, Any]:
        async def _execute_inner(logger: JobLogger | None) -> dict[str, Any]:
            if save_before:
                if logger:
                    logger.set_progress("saving active scene before menu execution")
                    logger.write_line("Calling unity_scene(action='save') to satisfy isDirty guard")
                await self.unity_scene(action="save", _held_lock=True)

            self._state.update_unity(status="busy")
            if logger:
                logger.set_progress(f"executing menu: {menu_path}")
                logger.write_line(f"Invoking Unity MenuItem: {menu_path}")

            disconnected = False
            menu_res: Any = None
            try:
                raw = await self.client.call_tool(
                    ("execute_menu_item", "manage_editor", "unity_run_menu"),
                    {"menu_path": menu_path},
                    timeout_sec=min(float(timeout_sec), self._get_config().unity.rpc_timeout_sec),
                )
                menu_res = self._extract_result_payload(raw)
            except (httpx.HTTPError, ConnectionError, TimeoutError, RuntimeError) as exc:
                # Iron Rule #2: Long Unity main-thread operations freeze socket > 30s
                disconnected = True
                menu_res = {"disconnected_while_busy": True, "detail": str(exc)}
                if logger:
                    logger.write_line(
                        f"Unity socket disconnected during heavy MenuItem ({exc}); polling wait_unity_ready..."
                    )

            ready_info: dict[str, Any] | None = None
            if disconnected:
                if logger:
                    logger.set_progress("waiting for Unity main thread to recover")
                ready_info = await self.wait_unity_ready(
                    timeout_sec=timeout_sec,
                    logger=logger,
                )
            else:
                self._state.update_unity(status="online", last_check_ts=time.time(), last_error="")

            return {
                "menu_path": menu_path,
                "save_before": save_before,
                "disconnected_and_recovered": disconnected,
                "result": menu_res,
                "ready": ready_info,
            }

        async def _locked_runner(logger: JobLogger | None) -> dict[str, Any]:
            if _held_lock:
                return await _execute_inner(logger)
            async with self.mutex.acquire(f"unity_run_menu({menu_path})"):
                return await _execute_inner(logger)

        if async_job and not _held_lock:
            job_id = self._jobs.submit_coroutine(
                kind="unity_menu",
                target=menu_path,
                coro_factory=_locked_runner,
                timeout_sec=max(10.0, float(timeout_sec)),
            )
            return {
                "job_id": job_id,
                "status": "queued",
                "menu_path": menu_path,
                "async": True,
            }

        return await _locked_runner(_logger)

    # --- Tool 15: unity_find_objects ---
    async def unity_find_objects(
        self,
        query: str,
        method: str = "by_name",
    ) -> dict[str, Any]:
        async with self.mutex.acquire(f"unity_find_objects({query})"):
            raw = await self.client.call_tool(
                ("find_gameobjects", "unity_find_objects"),
                {"search_term": query, "search_method": method},
            )
            payload = self._extract_result_payload(raw)
            self._state.update_unity(status="online", last_check_ts=time.time(), last_error="")
            return {"query": query, "method": method, "result": payload}

    # --- Tool 16: unity_read_console ---
    async def unity_read_console(
        self,
        types: Sequence[str] | None = None,
        count: int = 30,
    ) -> dict[str, Any]:
        types_list = list(types) if types else ["error", "warning"]
        async with self.mutex.acquire("unity_read_console"):
            raw = await self.client.call_tool(
                ("read_console", "unity_read_console"),
                {"types": types_list, "count": max(1, min(int(count), 500))},
            )
            payload = self._extract_result_payload(raw)
            self._state.update_unity(status="online", last_check_ts=time.time(), last_error="")
            return {"types": types_list, "count": count, "result": payload}

    # --- Tool 16b: unity_screenshot (Direct screenshot via Unity MCP manage_camera) ---
    async def unity_screenshot(
        self,
        *,
        camera: str | None = None,
        max_resolution: int = 1280,
        capture_source: str = "game_view",
        view_target: str | None = None,
        view_position: list[float] | None = None,
        view_rotation: list[float] | None = None,
    ) -> tuple[dict[str, Any], str | None, str | None]:
        """Capture a screenshot directly from Unity MCP (manage_camera) and return (meta, b64, mime)."""
        import base64
        import io
        from PIL import Image

        args: dict[str, Any] = {
            "action": "screenshot",
            "include_image": True,
            "max_resolution": max(256, min(int(max_resolution), 2048)),
            "capture_source": capture_source,
        }
        if camera:
            args["camera"] = camera
        if view_target:
            args["view_target"] = view_target
        if view_position:
            args["view_position"] = view_position
        if view_rotation:
            args["view_rotation"] = view_rotation

        async with self.mutex.acquire("unity_screenshot"):
            raw = await self.client.call_tool(
                ("manage_camera", "capture_screenshot", "unity_screenshot"),
                args,
            )
            self._state.update_unity(status="online", last_check_ts=time.time(), last_error="")

        # 1. Check if Unity MCP directly returned an ImageContent block
        if isinstance(raw, dict) and isinstance(raw.get("content"), list):
            for block in raw["content"]:
                if isinstance(block, dict) and block.get("type") == "image" and block.get("data"):
                    b64 = str(block["data"])
                    mime = str(block.get("mimeType") or block.get("mime_type") or "image/png")
                    try:
                        self._state.add_image_bytes(len(base64.b64decode(b64)))
                    except Exception:
                        pass
                    return {"source": "unity_mcp_inline", "capture_source": capture_source}, b64, mime

        payload = self._extract_result_payload(raw)
        # 2. Check if payload embeds base64 image string or saved file path
        data_dict = payload.get("data", payload) if isinstance(payload, dict) else {}
        if isinstance(data_dict, dict):
            for key in ("image_base64", "imageBase64", "base64", "image"):
                val = data_dict.get(key)
                if isinstance(val, str) and len(val) > 100:
                    b64 = val.split(",", 1)[-1] if val.startswith("data:") else val
                    mime = "image/jpeg" if "jpeg" in val[:40].lower() else "image/png"
                    try:
                        self._state.add_image_bytes(len(base64.b64decode(b64)))
                    except Exception:
                        pass
                    return {"source": "unity_mcp_field", "capture_source": capture_source}, b64, mime

            for pkey in ("path", "filePath", "file_path", "screenshot_path"):
                fpath = data_dict.get(pkey)
                if isinstance(fpath, str) and Path(fpath).is_file():
                    with Image.open(fpath) as im:
                        orig = list(im.size)
                        if max(im.size) > max_resolution:
                            scale = max_resolution / float(max(im.size))
                            im = im.resize(
                                (max(1, int(im.width * scale)), max(1, int(im.height * scale))),
                                Image.Resampling.LANCZOS,
                            )
                        if im.mode not in ("RGB", "L"):
                            im = im.convert("RGB")
                        buf = io.BytesIO()
                        im.save(buf, format="JPEG", quality=85, optimize=True)
                        raw_bytes = buf.getvalue()
                        self._state.add_image_bytes(len(raw_bytes))
                        return (
                            {
                                "source": "unity_mcp_file",
                                "original_size": orig,
                                "returned_size": list(im.size),
                                "bytes": len(raw_bytes),
                            },
                            base64.b64encode(raw_bytes).decode("ascii"),
                            "image/jpeg",
                        )

        return {"source": "unity_mcp_raw", "result": payload}, None, None

    # --- Tool 17: unity_read_editor_log ---
    def unity_read_editor_log(
        self,
        tail_lines: int = 120,
        grep_regex: str | None = None,
        since_marker: str | None = None,
    ) -> dict[str, Any]:
        """Direct lossless incremental read from Windows Unity Editor.log (no Unity RPC needed)."""
        return self.editor_log.read(
            tail_lines=tail_lines,
            grep_regex=grep_regex,
            since_marker=since_marker,
        )

    # --- Tool 18: unity_run_pipeline ---
    def unity_run_pipeline(
        self,
        steps: list[dict[str, Any]],
        stop_on_error: bool = True,
        sandbox: Any = None,
    ) -> dict[str, Any]:
        """Submit an ordered multi-step Unity/Blender pipeline tracked under a single job_id."""
        if not steps:
            raise ValueError("steps must be a non-empty list of step objects.")

        summary = f"pipeline({len(steps)} steps)"

        async def _run(logger: JobLogger) -> dict[str, Any]:
            step_results: list[dict[str, Any]] = []
            async with self.mutex.acquire(summary):
                for idx, step in enumerate(steps, start=1):
                    stype = str(step.get("type") or step.get("action") or "").strip().lower()
                    label = f"[{idx}/{len(steps)}] {stype}"
                    logger.set_progress(label)
                    logger.write_line(f"STEP {label}: {json.dumps(step, ensure_ascii=False)}")
                    t0 = time.monotonic()
                    try:
                        if stype == "refresh":
                            res = await self.unity_refresh(
                                scope=str(step.get("scope", "all")),
                                compile=bool(step.get("compile", True)),
                                wait_ready=bool(step.get("wait_ready", True)),
                                timeout_sec=float(step.get("timeout_sec", 180.0)),
                                _held_lock=True,
                                _logger=logger,
                            )
                        elif stype == "save":
                            res = await self.unity_scene(action="save", _held_lock=True)
                        elif stype == "scene":
                            res = await self.unity_scene(
                                action=str(step.get("scene_action", "get_active")),
                                parent=step.get("parent"),
                                max_depth=int(step.get("max_depth", 2)),
                                page_size=int(step.get("page_size", 50)),
                                _held_lock=True,
                            )
                        elif stype in ("menu", "run_menu"):
                            menu_path = str(step.get("menu_path", ""))
                            if not menu_path:
                                raise ValueError("menu step requires 'menu_path'")
                            res = await self.unity_run_menu(
                                menu_path=menu_path,
                                save_before=bool(step.get("save_before", False)),
                                async_job=False,
                                timeout_sec=float(step.get("timeout_sec", 300.0)),
                                _held_lock=True,
                                _logger=logger,
                            )
                        elif stype == "wait_ready":
                            res = await self.wait_unity_ready(
                                timeout_sec=float(step.get("timeout_sec", 180.0)),
                                logger=logger,
                            )
                        elif stype == "editor_log":
                            res = self.unity_read_editor_log(
                                tail_lines=int(step.get("tail_lines", 120)),
                                grep_regex=step.get("grep_regex"),
                                since_marker=step.get("since_marker"),
                            )
                        elif stype == "blender_script" and self._compute_runner is not None and sandbox is not None:
                            res = await self._compute_runner.blender_run_script(
                                sandbox=sandbox,
                                script_path=str(step["script_path"]),
                                script_args=step.get("script_args", []),
                                timeout_sec=float(step.get("timeout_sec", 180.0)),
                                async_job=False,
                                factory_startup=bool(step.get("factory_startup", True)),
                            )
                            if res.get("status") != "succeeded":
                                raise RuntimeError(f"Blender script failed: {res.get('error')}")
                        else:
                            raise ValueError(
                                f"Unsupported pipeline step type '{stype}'. "
                                "Supported: refresh, save, scene, menu, wait_ready, editor_log, blender_script."
                            )
                        step_results.append(
                            {
                                "step": idx,
                                "type": stype,
                                "ok": True,
                                "elapsed_sec": round(time.monotonic() - t0, 3),
                                "result": res,
                            }
                        )
                        logger.write_line(f"STEP {label} OK ({round(time.monotonic() - t0, 2)}s)")
                    except Exception as exc:
                        err_entry = {
                            "step": idx,
                            "type": stype,
                            "ok": False,
                            "elapsed_sec": round(time.monotonic() - t0, 3),
                            "error": str(exc),
                        }
                        step_results.append(err_entry)
                        logger.write_line(f"STEP {label} FAILED: {exc}")
                        if stop_on_error:
                            raise RuntimeError(f"Pipeline stopped at step {idx} ({stype}): {exc}") from exc

            return {
                "steps_total": len(steps),
                "steps_completed": len(step_results),
                "all_ok": all(s["ok"] for s in step_results),
                "results": step_results,
            }

        job_id = self._jobs.submit_coroutine(
            kind="unity_pipeline",
            target=summary,
            coro_factory=_run,
            timeout_sec=max(60.0, sum(float(s.get("timeout_sec", 180.0)) for s in steps)),
        )
        return {
            "job_id": job_id,
            "status": "queued",
            "steps_total": len(steps),
            "async": True,
        }
