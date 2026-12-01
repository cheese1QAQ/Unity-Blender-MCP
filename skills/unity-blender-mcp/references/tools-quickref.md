# Unity-Blender-MCP Tool Quick Reference (28 Tools)

All paths marked `sandbox` require `@alias/...` virtual paths (discover aliases with `fs_list(path="@")`).

## Module A — Scoped Filesystem (7)

| Tool | Write? | Key Parameters | Purpose |
|---|---|---|---|
| `fs_list` | No | `path="@"`, `recursive=False`, `glob="*"`, `max_entries=200` | Discover virtual roots (`"@"`) or list directory entries |
| `fs_read_text` | No | `path`, `start_line=1`, `end_line=400` | Read paginated UTF-8 text lines |
| `fs_write_file` | **Yes** | `path`, `content`, `overwrite=False` | Atomic file create/overwrite |
| `fs_edit_file` | **Yes** | `path`, `target`, `replacement`, `replace_all=False` | Exact substring replace (unique match by default) |
| `fs_delete` | **Yes** | `path`, `include_unity_meta=True` | Delete file/dir + sibling `.meta` |
| `fs_copy` | **Yes** | `src`, `dst`, `overwrite=True` | Copy files or directories across allowed roots |
| `fs_search` | No | `pattern`, `dir`, `glob="*"`, `max_matches=100` | Regex search (`rg` with pure-Python fallback) |

## Module B — Multimodal Vision (1)

| Tool | Write? | Key Parameters | Purpose |
|---|---|---|---|
| `image_inspect` | No | `path`, `max_dim=1600`, `crop_rect=None`, `format="jpeg"`, `quality=85` | Inspect disk image as native MCP `ImageContent` with optional full-res `[x,y,w,h]` crop |

## Module C — Controlled Headless Compute (3)

| Tool | Write? | Key Parameters | Purpose |
|---|---|---|---|
| `blender_run_script` | **Yes** | `script_path`, `script_args=None`, `timeout_sec=180`, `async_job=False`, `factory_startup=True` | Bounded-concurrency headless `blender.exe --background --python-exit-code 1` |
| `python_run_script` | **Yes** | `script_path`, `args=None`, `cwd=None`, `timeout_sec=60`, `async_job=False` | Run sandboxed Python script |
| `python_eval` | **Yes** | `code`, `cwd=None`, `timeout_sec=30` | Run short isolated Python check (requires `enable_python_eval=true`) |

## Module D — Unity Orchestrator (8, Global FIFO Mutex)

| Tool | Write? | Key Parameters | Purpose |
|---|---|---|---|
| `unity_refresh` | **Yes** | `scope="all"`, `compile=True`, `wait_ready=True`, `timeout_sec=180` | Refresh `AssetDatabase`, compile scripts, recover from Domain Reload |
| `unity_run_menu` | **Yes** | `menu_path`, `save_before=False`, `async_job=True`, `timeout_sec=300` | Execute `[MenuItem]` with freeze/disconnect recovery |
| `unity_scene` | `save` only | `action="get_active"|"save"|"get_hierarchy"`, `parent=None`, `max_depth=2`, `page_size=50` | Inspect active scene / hierarchy or save scene |
| `unity_find_objects` | No | `query`, `method="by_name"|"by_component"` | Find GameObjects in active scene |
| `unity_read_console` | No | `types=None`, `count=30` | Read Unity Console entries |
| `unity_screenshot` | No | `camera=None`, `max_resolution=1280`, `capture_source="game_view"`, `view_target=None`, `view_position=None`, `view_rotation=None` | Direct inline Unity screenshot (`ImageContent`), no disk write needed |
| `unity_read_editor_log` | No | `tail_lines=120`, `grep_regex=None`, `since_marker=None` | Direct disk read of `Editor.log` (lossless across Domain Reloads, no mutex wait) |
| `unity_run_pipeline` | **Yes** | `steps=[...]`, `stop_on_error=True` | Atomic async multi-step pipeline (`refresh`, `save`, `scene`, `menu`, `wait_ready`, `editor_log`, `blender_script`) |

## Module E — Async Job Management (3)

| Tool | Write? | Key Parameters | Purpose |
|---|---|---|---|
| `job_status` | No | `job_id` | Poll status, elapsed time, exit code, and result |
| `job_logs` | No | `job_id`, `tail_lines=100` | Read tailed stdout/stderr/progress log |
| `job_cancel` | **Yes** | `job_id` | Cancel job and kill entire subprocess tree |

## Extension — Modern Interactive Blender Live MCP (8)

Works with both `ahujasid/mcp-for-blender` v2.1+ TCP (`127.0.0.1:9876`) and HTTP Streamable MCP bridges (`http://127.0.0.1:8008/mcp/`).

| Tool | Write? | Key Parameters | Purpose |
|---|---|---|---|
| `blender_live_list_tools` | No | *(none)* | Discover addon version/capabilities (TCP) or full `tools/list` (HTTP MCP) |
| `blender_live_get_scene_info` | No | *(none)* | Query live Blender scene objects, materials, and active camera |
| `blender_live_get_object_info` | No | `name` | Inspect object transform, world AABB, materials, mesh stats |
| `blender_live_api_lookup` | No | `query=None`, `node_type=None`, `property_overrides=None` | Live `bpy` RNA API lookup or shader/geometry node socket schema |
| `blender_live_look` | No | `mode="viewport"|"camera"|"angles"`, `shading="solid"|"material"|"rendered"|"wireframe"|"xray"`, `camera_name=None`, `target=None`, `max_size=1280` | Capture viewport, camera, or 2×2 multi-angle sheet as `ImageContent` |
| `blender_live_execute` | **Yes** | `code` | Run `bpy` Python in live Blender |
| `blender_live_export` | **Yes** | `filepath`, `format="glb"|"fbx"`, `object_names=None`, `selection_only=False`, `apply_modifiers=True` | Export scene/objects directly to sandboxed `@alias/...` GLB/FBX |
| `blender_live_call` | **Yes** | `tool_name`, `arguments=None` | Generic passthrough to any upstream TCP command or HTTP MCP tool |
