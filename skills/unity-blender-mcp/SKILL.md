---
name: unity-blender-mcp
description: >-
  Use this skill when driving a remote or local Windows 3D workstation through the
  Unity-Blender-MCP server (fs_*, image_inspect, blender_run_script, blender_live_*,
  unity_*, and job_* tools) for Unity + Blender world-building, asset pipelines,
  headless rendering, or visual verification loops.
---

# Unity-Blender-MCP Workflow Guide

`Unity-Blender-MCP` exposes a single authenticated Streamable HTTP MCP endpoint (`/mcp`) that safely bridges remote AI agents to a Windows workstation's file sandbox, headless Blender CLI, interactive Blender Live MCP (`mcp-for-blender v2.1` or HTTP MCP bridges), and Unity Editor (`CoplayDev/unity-mcp`).

For the full 28-tool parameter table, read [tools-quickref.md](./references/tools-quickref.md).

## 1. First-Contact Discovery Checklist

Always start a new session by verifying connectivity and workspace roots before writing any files:

1. **Discover virtual roots**: Call `fs_list(path="@")`.
   - Every `fs_*`, `image_inspect`, `blender_run_script`, `python_run_script`, and `blender_live_export` path MUST use a `@alias/...` virtual path (e.g., `@workspace/scripts/gen.py`, `@project/Assets/...`) or an absolute path inside configured `allowed_roots`. Bare relative paths are rejected.
   - If `roots` is empty, stop and ask the user to add a workspace folder via the host UI (`04 / QUICK START` -> `+ 浏览添加工作区`).
2. **Check Unity Editor**: Call `unity_scene(action="get_active")` to confirm active scene name and `isDirty` status.
3. **Check Blender Live (if interactive modeling is needed)**: Call `blender_live_list_tools()` or `blender_live_get_scene_info()`. If disabled or offline, fall back to headless `blender_run_script`.

## 2. Five Mandatory Production Rules

1. **Headless vs. Live Blender**:
   - Use **`blender_run_script`** for deterministic batch generation, heavy renders, or reproducible pipelines (host automatically injects `--background`, `--factory-startup`, `--python-exit-code 1`, `stdin=DEVNULL`, and kills the full process tree on timeout).
   - Use **`blender_live_*`** when iterating interactively in an open Blender viewport (`blender_live_api_lookup`, `blender_live_execute`, `blender_live_look`, `blender_live_export`, or `blender_live_call`).
2. **Long Jobs MUST Be Async**:
   - Always pass `async_job=True` for `blender_run_script` renders/exports (>15s), `unity_run_menu` (default `True`), and `unity_run_pipeline`.
   - Poll `job_status(job_id)` and inspect progress via `job_logs(job_id, tail_lines=80)`. Cancel runaway processes cleanly with `job_cancel(job_id)`.
3. **Never Trust Unity Console Alone Across Domain Reloads**:
   - Script compilation triggers a Unity Domain Reload that clears the Editor Console and briefly drops the local Unity MCP connection (handled automatically by `unity_refresh` / `unity_run_pipeline`).
   - Always use **`unity_read_editor_log`** with `since_marker` (e.g., `"build_check"` or previous `next_line_marker`) and `grep_regex="error CS|Exception|Error"` to verify compilation and runtime output losslessly.
4. **Dirty Scene Protection**:
   - Before running destructive or scene-switching `[MenuItem]` commands, pass `save_before=True` on `unity_run_menu` or include `{"type": "save"}` in `unity_run_pipeline` to prevent modal save prompts from freezing Unity.
5. **Screenshots — Never Write to `Assets/`**:
   - For instant Unity viewport/camera verification without touching disk, call **`unity_screenshot`** directly (returns native MCP `ImageContent`).
   - If a custom Unity menu captures screenshots to disk, write ONLY to `@project/Temp/...` (NEVER `Assets/`, which triggers costly `AssetDatabase` reimports), then inspect with `image_inspect(path="@project/Temp/shot.png", max_dim=1600)` and zoom into seams/details using `crop_rect=[x, y, w, h]`.

## 3. Standard End-to-End Visual Loop

1. **Author / Edit**: Write or patch Blender Python / Unity C# scripts with `fs_write_file` or `fs_edit_file`.
2. **Generate Asset**:
   - Headless: `blender_run_script(script_path="@workspace/gen_prop.py", async_job=True)` -> poll `job_status`.
   - Live: `blender_live_execute` -> `blender_live_look(mode="angles", shading="material")` -> `blender_live_export(filepath="@project/Assets/Models/prop.glb", format="glb")`.
3. **Orchestrate Unity**: Submit one `unity_run_pipeline`:
   ```json
   {
     "stop_on_error": true,
     "steps": [
       { "type": "refresh", "scope": "all", "compile": true, "wait_ready": true },
       { "type": "save" },
       { "type": "menu", "menu_path": "Tools/World/PlaceAndVerify", "timeout_sec": 300 },
       { "type": "editor_log", "tail_lines": 100, "grep_regex": "error|exception|done" }
     ]
   }
   ```
4. **Visually Inspect**: Call `unity_screenshot(capture_source="game_view", max_resolution=1280)` or `image_inspect(path="@project/Temp/verify.png", max_dim=1600)` and iterate until geometry, scale, materials, and lighting match requirements.

## 4. Troubleshooting Access & Guard Errors

- **`503 Service Unavailable` / `ServicePausedError`**: Operator clicked `PAUSE` in the local host UI. Inform the user to resume.
- **`ReadOnlyError`**: Host is in `READ-ONLY` mode; only inspection tools (`fs_list`, `fs_read_text`, `fs_search`, `image_inspect`, `unity_scene(action="get_active"|"get_hierarchy")`, `unity_find_objects`, `unity_read_console`, `unity_read_editor_log`, `unity_screenshot`, `job_status`, `job_logs`, `blender_live_get_scene_info`, `blender_live_get_object_info`, `blender_live_api_lookup`, `blender_live_look`, `blender_live_list_tools`) are permitted.
- **`PermissionError` on `blender_live_*`**: Ask the user to enable Live Blender in card `02 / BLENDER -> 配置` and ensure Blender's MCP addon (`127.0.0.1:9876`) or HTTP MCP bridge (`http://127.0.0.1:8008/mcp/`) is running.
