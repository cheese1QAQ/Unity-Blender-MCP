"""MCP Streamable HTTP server, tool registration (19 core + optional live Blender), Bearer auth, and audit logging."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Awaitable, Callable

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ImageContent, TextContent
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from . import __version__
from .config import AppConfig, ConfigManager
from .jobs import JobManager
from .security import AccessGuard, SecurityError
from .state import RuntimeState
from .tools import fs_tools, vision_tools
from .tools.blender_live import BlenderLiveBridge
from .tools.compute_tools import ComputeEngine
from .tools.unity_tools import UnityOrchestrator


def _summarize_args(args: dict[str, Any]) -> str:
    parts: list[str] = []
    for k, v in args.items():
        if v is None:
            continue
        if k in ("content", "code", "replacement", "target") and isinstance(v, str):
            parts.append(f"{k}=<{len(v)} chars>")
        elif isinstance(v, list):
            parts.append(f"{k}=[{len(v)} items]")
        else:
            s = str(v)
            if len(s) > 64:
                s = s[:61] + "..."
            parts.append(f"{k}={s}")
    return ", ".join(parts)[:240]


class MCPHostEngine:
    """Owns all execution engines and builds the authenticated MCP Streamable HTTP ASGI app."""

    def __init__(
        self,
        config_manager: ConfigManager,
        state: RuntimeState,
        base_dir: Path | None = None,
    ) -> None:
        self.config_manager = config_manager
        self.state = state
        self.base_dir = base_dir or Path.cwd()
        self.guard = AccessGuard(self.config_manager.get)

        cfg = self.config_manager.get()
        self.jobs = JobManager(state, cfg.resolved_job_log_dir(self.base_dir))
        self.compute = ComputeEngine(self.config_manager.get, state, self.jobs)
        self.unity = UnityOrchestrator(
            self.config_manager.get,
            state,
            self.jobs,
            compute_runner=self.compute,
        )
        self.blender_live = BlenderLiveBridge(self.config_manager.get, state)

        self.state.set_server(
            status="starting",
            local_url=cfg.local_mcp_url(),
            paused=cfg.server.paused,
            read_only=cfg.server.read_only,
        )
        self.config_manager.add_listener(self._on_config_changed)

        self.mcp = MCPServer(
            name="Unity-Blender-MCP",
            version=__version__,
            instructions=(
                "Remote 3D world-building MCP server for Windows Unity Editor & Blender (headless CLI + modern live MCP v2.1 / HTTP bridge). "
                "Use virtual roots (@alias/...) for fs_*, image_inspect, and blender_live_export tools. "
                "Write Unity screenshots to Temp/ (never Assets/) or call unity_screenshot directly, and inspect them with image_inspect. "
                "Use async_job=true for long Blender/Unity tasks and poll job_status/job_logs."
            ),
        )
        self._register_tools()

    def _on_config_changed(self, cfg: AppConfig) -> None:
        self.state.set_server(
            local_url=cfg.local_mcp_url(),
            paused=cfg.server.paused,
            read_only=cfg.server.read_only,
        )
        self.jobs.set_log_dir(cfg.resolved_job_log_dir(self.base_dir))
        self.compute.sync_config(cfg)
        self.unity.sync_config(cfg)

    async def _run_audited(
        self,
        tool_name: str,
        args: dict[str, Any],
        coro_fn: Callable[[], Awaitable[Any]],
    ) -> Any:
        t0 = time.monotonic()
        summary = _summarize_args(args)
        try:
            self.guard.check_tool_allowed(tool_name, args)
            result = await coro_fn()
            elapsed = (time.monotonic() - t0) * 1000.0
            self.state.record_audit(
                tool_name=tool_name,
                args_summary=summary,
                duration_ms=round(elapsed, 2),
                ok=True,
            )
            return result
        except Exception as exc:
            elapsed = (time.monotonic() - t0) * 1000.0
            self.state.record_audit(
                tool_name=tool_name,
                args_summary=summary,
                duration_ms=round(elapsed, 2),
                ok=False,
                error=f"{type(exc).__name__}: {exc}",
            )
            raise

    def _register_tools(self) -> None:
        mcp = self.mcp

        # ==================== Module A: Scoped FS (7 tools) ====================
        @mcp.tool(
            name="fs_list",
            description=(
                "List directory entries (size, mtime) inside allowed_roots. "
                "Pass path='@' to discover configured virtual root aliases."
            ),
        )
        async def tool_fs_list(
            path: str = "@",
            recursive: bool = False,
            glob: str = "*",
            max_entries: int = 200,
        ) -> str:
            async def _fn() -> str:
                sb = self.guard.make_sandbox()
                res = fs_tools.fs_list(
                    sb, path=path, recursive=recursive, glob=glob, max_entries=max_entries
                )
                return json.dumps(res, ensure_ascii=False)

            return await self._run_audited(
                "fs_list",
                {"path": path, "recursive": recursive, "glob": glob, "max_entries": max_entries},
                _fn,
            )

        @mcp.tool(
            name="fs_read_text",
            description="Read paginated UTF-8 text lines from a file inside allowed_roots.",
        )
        async def tool_fs_read_text(
            path: str,
            start_line: int = 1,
            end_line: int = 400,
        ) -> str:
            async def _fn() -> str:
                sb = self.guard.make_sandbox()
                res = fs_tools.fs_read_text(sb, path=path, start_line=start_line, end_line=end_line)
                return json.dumps(res, ensure_ascii=False)

            return await self._run_audited(
                "fs_read_text",
                {"path": path, "start_line": start_line, "end_line": end_line},
                _fn,
            )

        @mcp.tool(
            name="fs_write_file",
            description="Create or overwrite a text file (.py/.cs/.shader/.json/etc.) inside allowed_roots.",
        )
        async def tool_fs_write_file(
            path: str,
            content: str,
            overwrite: bool = False,
        ) -> str:
            async def _fn() -> str:
                sb = self.guard.make_sandbox()
                res = fs_tools.fs_write_file(sb, path=path, content=content, overwrite=overwrite)
                return json.dumps(res, ensure_ascii=False)

            return await self._run_audited(
                "fs_write_file",
                {"path": path, "content": content, "overwrite": overwrite},
                _fn,
            )

        @mcp.tool(
            name="fs_edit_file",
            description="Perform exact substring replacement inside an existing file in allowed_roots.",
        )
        async def tool_fs_edit_file(
            path: str,
            target: str,
            replacement: str,
            replace_all: bool = False,
        ) -> str:
            async def _fn() -> str:
                sb = self.guard.make_sandbox()
                res = fs_tools.fs_edit_file(
                    sb, path=path, target=target, replacement=replacement, replace_all=replace_all
                )
                return json.dumps(res, ensure_ascii=False)

            return await self._run_audited(
                "fs_edit_file",
                {
                    "path": path,
                    "target": target,
                    "replacement": replacement,
                    "replace_all": replace_all,
                },
                _fn,
            )

        @mcp.tool(
            name="fs_delete",
            description=(
                "Delete a file or directory inside allowed_roots. "
                "When include_unity_meta=True (default), also removes sibling .meta file."
            ),
        )
        async def tool_fs_delete(
            path: str,
            include_unity_meta: bool = True,
        ) -> str:
            async def _fn() -> str:
                sb = self.guard.make_sandbox()
                res = fs_tools.fs_delete(sb, path=path, include_unity_meta=include_unity_meta)
                return json.dumps(res, ensure_ascii=False)

            return await self._run_audited(
                "fs_delete",
                {"path": path, "include_unity_meta": include_unity_meta},
                _fn,
            )

        @mcp.tool(
            name="fs_copy",
            description="Copy a file or directory across allowed_roots (e.g., sync code to Unity Assets or archive Temp screenshots).",
        )
        async def tool_fs_copy(
            src: str,
            dst: str,
            overwrite: bool = True,
        ) -> str:
            async def _fn() -> str:
                sb = self.guard.make_sandbox()
                res = fs_tools.fs_copy(sb, src=src, dst=dst, overwrite=overwrite)
                return json.dumps(res, ensure_ascii=False)

            return await self._run_audited(
                "fs_copy",
                {"src": src, "dst": dst, "overwrite": overwrite},
                _fn,
            )

        @mcp.tool(
            name="fs_search",
            description="Search text files inside an allowed directory by regex pattern.",
        )
        async def tool_fs_search(
            pattern: str,
            dir: str,
            glob: str = "*",
            max_matches: int = 100,
        ) -> str:
            async def _fn() -> str:
                sb = self.guard.make_sandbox()
                res = fs_tools.fs_search(
                    sb, pattern=pattern, dir=dir, glob=glob, max_matches=max_matches
                )
                return json.dumps(res, ensure_ascii=False)

            return await self._run_audited(
                "fs_search",
                {"pattern": pattern, "dir": dir, "glob": glob, "max_matches": max_matches},
                _fn,
            )

        # ==================== Module B: Visual Inspection (1 tool) ====================
        @mcp.tool(
            name="image_inspect",
            description=(
                "Inspect a rendered image from Blender or Unity Temp/ and return MCP ImageContent. "
                "Supports max_dim downscaling (default 1600) and full-resolution crop_rect=[x,y,w,h] zoom."
            ),
        )
        async def tool_image_inspect(
            path: str,
            max_dim: int = 1600,
            crop_rect: list[int] | None = None,
            format: str = "jpeg",
            quality: int = 85,
        ) -> list[TextContent | ImageContent]:
            async def _fn() -> list[TextContent | ImageContent]:
                sb = self.guard.make_sandbox()
                inspected = vision_tools.image_inspect(
                    sb,
                    self.state,
                    path=path,
                    max_dim=max_dim,
                    crop_rect=crop_rect,
                    format=format,
                    quality=quality,
                )
                return [
                    TextContent(type="text", text=json.dumps(inspected.metadata, ensure_ascii=False)),
                    ImageContent(
                        type="image",
                        data=inspected.base64_data,
                        mime_type=inspected.mime_type,
                    ),
                ]

            return await self._run_audited(
                "image_inspect",
                {
                    "path": path,
                    "max_dim": max_dim,
                    "crop_rect": crop_rect,
                    "format": format,
                    "quality": quality,
                },
                _fn,
            )

        # ==================== Module C: Headless Compute (3 tools) ====================
        @mcp.tool(
            name="blender_run_script",
            description=(
                "Run a headless Blender CLI Python script with bounded concurrency, timeout kill, "
                "and mandatory anti-hang flags (--background, --factory-startup, --python-exit-code 1, stdin=DEVNULL)."
            ),
        )
        async def tool_blender_run_script(
            script_path: str,
            script_args: list[str] | None = None,
            timeout_sec: float = 180.0,
            async_job: bool = False,
            factory_startup: bool = True,
        ) -> str:
            async def _fn() -> str:
                sb = self.guard.make_sandbox()
                res = await self.compute.blender_run_script(
                    sb,
                    script_path=script_path,
                    script_args=script_args or [],
                    timeout_sec=timeout_sec,
                    async_job=async_job,
                    factory_startup=factory_startup,
                )
                return json.dumps(res, ensure_ascii=False)

            return await self._run_audited(
                "blender_run_script",
                {
                    "script_path": script_path,
                    "script_args": script_args,
                    "timeout_sec": timeout_sec,
                    "async_job": async_job,
                    "factory_startup": factory_startup,
                },
                _fn,
            )

        @mcp.tool(
            name="python_run_script",
            description="Run a Python script under the configured controlled Python interpreter inside allowed_roots.",
        )
        async def tool_python_run_script(
            script_path: str,
            args: list[str] | None = None,
            cwd: str | None = None,
            timeout_sec: float = 60.0,
            async_job: bool = False,
        ) -> str:
            async def _fn() -> str:
                sb = self.guard.make_sandbox()
                res = await self.compute.python_run_script(
                    sb,
                    script_path=script_path,
                    args=args or [],
                    cwd=cwd,
                    timeout_sec=timeout_sec,
                    async_job=async_job,
                )
                return json.dumps(res, ensure_ascii=False)

            return await self._run_audited(
                "python_run_script",
                {
                    "script_path": script_path,
                    "args": args,
                    "cwd": cwd,
                    "timeout_sec": timeout_sec,
                    "async_job": async_job,
                },
                _fn,
            )

        @mcp.tool(
            name="python_eval",
            description="Run a short isolated Python snippet for geometry/math/JSON checks (toggleable in Settings).",
        )
        async def tool_python_eval(
            code: str,
            cwd: str | None = None,
            timeout_sec: float = 30.0,
        ) -> str:
            async def _fn() -> str:
                sb = self.guard.make_sandbox()
                res = await self.compute.python_eval(
                    sb, code=code, cwd=cwd, timeout_sec=timeout_sec
                )
                return json.dumps(res, ensure_ascii=False)

            return await self._run_audited(
                "python_eval",
                {"code": code, "cwd": cwd, "timeout_sec": timeout_sec},
                _fn,
            )

        # ==================== Module D: Unity Orchestrator (7 tools) ====================
        @mcp.tool(
            name="unity_refresh",
            description=(
                "Refresh Unity AssetDatabase & trigger script compilation under global Unity mutex, "
                "automatically recovering after Domain Reload disconnect."
            ),
        )
        async def tool_unity_refresh(
            scope: str = "all",
            compile: bool = True,
            wait_ready: bool = True,
            timeout_sec: float = 180.0,
        ) -> str:
            async def _fn() -> str:
                res = await self.unity.unity_refresh(
                    scope=scope,
                    compile=compile,
                    wait_ready=wait_ready,
                    timeout_sec=timeout_sec,
                )
                return json.dumps(res, ensure_ascii=False)

            return await self._run_audited(
                "unity_refresh",
                {
                    "scope": scope,
                    "compile": compile,
                    "wait_ready": wait_ready,
                    "timeout_sec": timeout_sec,
                },
                _fn,
            )

        @mcp.tool(
            name="unity_run_menu",
            description=(
                "Execute a Unity [MenuItem] under global Unity mutex. "
                "Supports save_before=True (avoids isDirty guard) and async_job=True (avoids 30s freeze disconnects)."
            ),
        )
        async def tool_unity_run_menu(
            menu_path: str,
            save_before: bool = False,
            async_job: bool = True,
            timeout_sec: float = 300.0,
        ) -> str:
            async def _fn() -> str:
                res = await self.unity.unity_run_menu(
                    menu_path=menu_path,
                    save_before=save_before,
                    async_job=async_job,
                    timeout_sec=timeout_sec,
                )
                return json.dumps(res, ensure_ascii=False)

            return await self._run_audited(
                "unity_run_menu",
                {
                    "menu_path": menu_path,
                    "save_before": save_before,
                    "async_job": async_job,
                    "timeout_sec": timeout_sec,
                },
                _fn,
            )

        @mcp.tool(
            name="unity_scene",
            description="Query active Unity scene & isDirty state, save scene, or inspect paginated scene hierarchy.",
        )
        async def tool_unity_scene(
            action: str = "get_active",
            parent: str | None = None,
            max_depth: int = 2,
            page_size: int = 50,
        ) -> str:
            async def _fn() -> str:
                res = await self.unity.unity_scene(
                    action=action, parent=parent, max_depth=max_depth, page_size=page_size
                )
                return json.dumps(res, ensure_ascii=False)

            return await self._run_audited(
                "unity_scene",
                {
                    "action": action,
                    "parent": parent,
                    "max_depth": max_depth,
                    "page_size": page_size,
                },
                _fn,
            )

        @mcp.tool(
            name="unity_find_objects",
            description="Find Unity scene GameObjects by name or component type.",
        )
        async def tool_unity_find_objects(
            query: str,
            method: str = "by_name",
        ) -> str:
            async def _fn() -> str:
                res = await self.unity.unity_find_objects(query=query, method=method)
                return json.dumps(res, ensure_ascii=False)

            return await self._run_audited(
                "unity_find_objects",
                {"query": query, "method": method},
                _fn,
            )

        @mcp.tool(
            name="unity_read_console",
            description="Read recent Unity Editor Console messages via Unity MCP.",
        )
        async def tool_unity_read_console(
            types: list[str] | None = None,
            count: int = 30,
        ) -> str:
            async def _fn() -> str:
                res = await self.unity.unity_read_console(types=types, count=count)
                return json.dumps(res, ensure_ascii=False)

            return await self._run_audited(
                "unity_read_console",
                {"types": types, "count": count},
                _fn,
            )

        @mcp.tool(
            name="unity_screenshot",
            description=(
                "Capture a screenshot directly from Unity Editor via Unity MCP manage_camera "
                "and return native MCP ImageContent (no workspace write needed)."
            ),
        )
        async def tool_unity_screenshot(
            camera: str | None = None,
            max_resolution: int = 1280,
            capture_source: str = "game_view",
            view_target: str | None = None,
            view_position: list[float] | None = None,
            view_rotation: list[float] | None = None,
        ) -> list[TextContent | ImageContent]:
            async def _fn() -> list[TextContent | ImageContent]:
                meta, b64, mime = await self.unity.unity_screenshot(
                    camera=camera,
                    max_resolution=max_resolution,
                    capture_source=capture_source,
                    view_target=view_target,
                    view_position=view_position,
                    view_rotation=view_rotation,
                )
                blocks: list[TextContent | ImageContent] = [
                    TextContent(type="text", text=json.dumps(meta, ensure_ascii=False))
                ]
                if b64 and mime:
                    blocks.append(ImageContent(type="image", data=b64, mime_type=mime))
                return blocks

            return await self._run_audited(
                "unity_screenshot",
                {
                    "camera": camera,
                    "max_resolution": max_resolution,
                    "capture_source": capture_source,
                    "view_target": view_target,
                },
                _fn,
            )

        @mcp.tool(
            name="unity_read_editor_log",
            description=(
                "Directly read Windows %LOCALAPPDATA%/Unity/Editor/Editor.log with regex filtering "
                "and incremental since_marker offsets (lossless across Domain Reloads)."
            ),
        )
        async def tool_unity_read_editor_log(
            tail_lines: int = 120,
            grep_regex: str | None = None,
            since_marker: str | None = None,
        ) -> str:
            async def _fn() -> str:
                res = self.unity.unity_read_editor_log(
                    tail_lines=tail_lines, grep_regex=grep_regex, since_marker=since_marker
                )
                return json.dumps(res, ensure_ascii=False)

            return await self._run_audited(
                "unity_read_editor_log",
                {
                    "tail_lines": tail_lines,
                    "grep_regex": grep_regex,
                    "since_marker": since_marker,
                },
                _fn,
            )

        @mcp.tool(
            name="unity_run_pipeline",
            description=(
                "Submit an ordered multi-step Unity/Blender pipeline (refresh/save/menu/scene/wait_ready/editor_log/blender_script) "
                "tracked under a single async job_id with automatic Domain Reload recovery."
            ),
        )
        async def tool_unity_run_pipeline(
            steps: list[dict[str, Any]],
            stop_on_error: bool = True,
        ) -> str:
            async def _fn() -> str:
                sb = self.guard.make_sandbox()
                res = self.unity.unity_run_pipeline(
                    steps=steps, stop_on_error=stop_on_error, sandbox=sb
                )
                return json.dumps(res, ensure_ascii=False)

            return await self._run_audited(
                "unity_run_pipeline",
                {"steps": steps, "stop_on_error": stop_on_error},
                _fn,
            )

        # ==================== Module E: Async Job Management (3 tools) ====================
        @mcp.tool(
            name="job_status",
            description="Check status, elapsed time, exit code, progress, and final result of an async job.",
        )
        async def tool_job_status(job_id: str) -> str:
            async def _fn() -> str:
                return json.dumps(self.jobs.get_status(job_id), ensure_ascii=False)

            return await self._run_audited("job_status", {"job_id": job_id}, _fn)

        @mcp.tool(
            name="job_logs",
            description="Read tailed stdout/stderr/progress log lines for a job_id.",
        )
        async def tool_job_logs(job_id: str, tail_lines: int = 100) -> str:
            async def _fn() -> str:
                return json.dumps(
                    self.jobs.get_logs(job_id, tail_lines=tail_lines), ensure_ascii=False
                )

            return await self._run_audited(
                "job_logs", {"job_id": job_id, "tail_lines": tail_lines}, _fn
            )

        @mcp.tool(
            name="job_cancel",
            description="Cancel a queued/running async job and kill its subprocess tree.",
        )
        async def tool_job_cancel(job_id: str) -> str:
            async def _fn() -> str:
                return json.dumps(await self.jobs.cancel_job(job_id), ensure_ascii=False)

            return await self._run_audited("job_cancel", {"job_id": job_id}, _fn)

        # ==================== Optional Extension: Modern Interactive Blender Live MCP ====================
        @mcp.tool(
            name="blender_live_execute",
            description="Execute Python (bpy) code on a local interactive Blender MCP session (TCP v1/v2.1 or HTTP MCP).",
        )
        async def tool_blender_live_execute(code: str) -> str:
            async def _fn() -> str:
                res = await self.blender_live.call_tool("execute_blender_code", {"code": code})
                return json.dumps(res, ensure_ascii=False)

            return await self._run_audited("blender_live_execute", {"code": code}, _fn)

        @mcp.tool(
            name="blender_live_get_scene_info",
            description="Query scene summary (objects, materials, active camera) from an interactive Blender MCP session.",
        )
        async def tool_blender_live_scene_info() -> str:
            async def _fn() -> str:
                res = await self.blender_live.call_tool("get_scene_info", {})
                return json.dumps(res, ensure_ascii=False)

            return await self._run_audited("blender_live_get_scene_info", {}, _fn)

        @mcp.tool(
            name="blender_live_get_object_info",
            description="Inspect a specific Blender object's transform, world bounding box, materials, and mesh stats.",
        )
        async def tool_blender_live_object_info(name: str) -> str:
            async def _fn() -> str:
                res = await self.blender_live.call_tool("get_object_info", {"name": name})
                return json.dumps(res, ensure_ascii=False)

            return await self._run_audited("blender_live_get_object_info", {"name": name}, _fn)

        @mcp.tool(
            name="blender_live_api_lookup",
            description=(
                "Query live Blender RNA API (`query`, e.g. 'bpy.ops.mesh.primitive_cube_add' or 'ShaderNodeTexSky.sky_type') "
                "or shader/geometry node socket schema (`node_type`, e.g. 'ShaderNodeMix') from mcp-for-blender v2.1+."
            ),
        )
        async def tool_blender_live_api_lookup(
            query: str | None = None,
            node_type: str | None = None,
            property_overrides: dict[str, Any] | None = None,
        ) -> str:
            async def _fn() -> str:
                res = await self.blender_live.api_lookup(
                    query=query, node_type=node_type, property_overrides=property_overrides
                )
                return json.dumps(res, ensure_ascii=False)

            return await self._run_audited(
                "blender_live_api_lookup",
                {"query": query, "node_type": node_type, "property_overrides": property_overrides},
                _fn,
            )

        @mcp.tool(
            name="blender_live_export",
            description=(
                "Export the whole scene, selection, or named objects from interactive Blender to a sandbox-verified "
                "GLB (default, PBR/animations) or FBX file (e.g. '@workspace/exports/prop.glb') for Unity import."
            ),
        )
        async def tool_blender_live_export(
            filepath: str,
            format: str = "glb",
            object_names: list[str] | None = None,
            selection_only: bool = False,
            apply_modifiers: bool = True,
        ) -> str:
            async def _fn() -> str:
                sb = self.guard.make_sandbox()
                res = await self.blender_live.export_to_workspace(
                    sb,
                    filepath=filepath,
                    format=format,
                    object_names=object_names,
                    selection_only=selection_only,
                    apply_modifiers=apply_modifiers,
                )
                return json.dumps(res, ensure_ascii=False)

            return await self._run_audited(
                "blender_live_export",
                {
                    "filepath": filepath,
                    "format": format,
                    "object_names": object_names,
                    "selection_only": selection_only,
                    "apply_modifiers": apply_modifiers,
                },
                _fn,
            )

        @mcp.tool(
            name="blender_live_look",
            description=(
                "Capture visual inspection from interactive Blender as MCP ImageContent. "
                "Supports mode='viewport'|'camera'|'angles' (2x2 front/right/top/3-4 contact sheet), "
                "shading='solid'|'material'|'rendered'|'wireframe'|'xray', optional camera_name and target object list."
            ),
        )
        async def tool_blender_live_look(
            mode: str = "viewport",
            shading: str = "solid",
            camera_name: str | None = None,
            target: list[str] | None = None,
            max_size: int = 1280,
        ) -> list[TextContent | ImageContent]:
            async def _fn() -> list[TextContent | ImageContent]:
                meta, b64, mime = await self.blender_live.capture_viewport_image(
                    max_size=max_size,
                    camera_name=camera_name,
                    shading=shading,
                    mode=mode,
                    target=target,
                )
                blocks: list[TextContent | ImageContent] = [
                    TextContent(type="text", text=json.dumps(meta, ensure_ascii=False))
                ]
                if b64 and mime:
                    blocks.append(ImageContent(type="image", data=b64, mime_type=mime))
                return blocks

            return await self._run_audited(
                "blender_live_look",
                {
                    "mode": mode,
                    "shading": shading,
                    "camera_name": camera_name,
                    "target": target,
                    "max_size": max_size,
                },
                _fn,
            )

        @mcp.tool(
            name="blender_live_list_tools",
            description=(
                "Discover available tools/capabilities on the connected interactive Blender MCP backend "
                "(works with both mcp-for-blender v2.1 TCP addon and HTTP Streamable MCP bridges like blender-mcp-bridge)."
            ),
        )
        async def tool_blender_live_list_tools() -> str:
            async def _fn() -> str:
                res = await self.blender_live.list_tools()
                return json.dumps(res, ensure_ascii=False)

            return await self._run_audited("blender_live_list_tools", {}, _fn)

        @mcp.tool(
            name="blender_live_call",
            description=(
                "Generic passthrough: invoke any tool/command supported by the connected Blender MCP backend "
                "(e.g. PolyHaven/Sketchfab search, list_scene_items, or any of blender-mcp-bridge's 98 HTTP tools)."
            ),
        )
        async def tool_blender_live_call(
            tool_name: str,
            arguments: dict[str, Any] | None = None,
        ) -> list[TextContent | ImageContent]:
            async def _fn() -> list[TextContent | ImageContent]:
                raw, b64, mime = await self.blender_live.call_generic(tool_name, arguments or {})
                blocks: list[TextContent | ImageContent] = [
                    TextContent(type="text", text=json.dumps(raw, ensure_ascii=False))
                ]
                if b64 and mime:
                    blocks.append(ImageContent(type="image", data=b64, mime_type=mime))
                return blocks

            return await self._run_audited(
                "blender_live_call",
                {"tool_name": tool_name, "arguments": arguments},
                _fn,
            )

    def build_asgi_app(self, *, stateless_http: bool = False) -> Starlette:
        """Build the Starlette ASGI app with Bearer Auth, /healthz, and MCP Streamable HTTP."""
        cfg = self.config_manager.get()
        app = self.mcp.streamable_http_app(
            streamable_http_path="/mcp",
            stateless_http=stateless_http,
            max_request_body_size=cfg.server.max_request_bytes,
            transport_security=TransportSecuritySettings(
                enable_dns_rebinding_protection=False,
            ),
            host=cfg.server.host,
        )

        engine = self

        async def healthz(_request: Request) -> Response:
            snap = engine.state.snapshot()
            return JSONResponse(
                {
                    "ok": True,
                    "service": "unity-blender-mcp-host",
                    "status": snap.server_status,
                    "paused": snap.paused,
                    "read_only": snap.read_only,
                    "unity_status": snap.unity.status,
                    "blender_running": snap.blender.running_count,
                }
            )

        app.add_route("/healthz", healthz, methods=["GET"])

        class BearerAndGuardMiddleware(BaseHTTPMiddleware):
            async def dispatch(self, request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
                if request.url.path == "/healthz":
                    return await call_next(request)

                if request.url.path.startswith("/mcp"):
                    auth = request.headers.get("authorization")
                    if not engine.guard.verify_bearer_header(auth):
                        engine.state.record_audit(
                            tool_name="http.auth",
                            args_summary=f"{request.method} {request.url.path}",
                            duration_ms=0.0,
                            ok=False,
                            error="401 Unauthorized (invalid or missing Bearer token)",
                        )
                        return JSONResponse(
                            {"error": "Unauthorized: invalid or missing Bearer token"},
                            status_code=401,
                        )

                    cur_cfg = engine.config_manager.get()
                    if cur_cfg.server.paused:
                        engine.state.record_audit(
                            tool_name="http.paused",
                            args_summary=f"{request.method} {request.url.path}",
                            duration_ms=0.0,
                            ok=False,
                            error="503 Host paused by operator",
                        )
                        return JSONResponse(
                            {"error": "Host is currently paused by local operator"},
                            status_code=503,
                        )

                    engine.state.record_request_start()
                    try:
                        return await call_next(request)
                    finally:
                        engine.state.record_request_end()

                return await call_next(request)

        app.add_middleware(BearerAndGuardMiddleware)
        return app
