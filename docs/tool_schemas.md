# Unity-Blender-MCP Tools Reference (19 Core + 3 Optional)

All paths accepted by Module A (`fs_*`), Module B (`image_inspect`), and Module C (`blender_run_script`, `python_run_script`) are resolved through `PathSandbox` (`os.path.realpath` + strict `allowed_roots` containment). Use virtual root prefixes (`@alias/relative/path`) to avoid hardcoding Windows drive letters.

---

## Module A — Scoped Filesystem (7 Tools)

| Tool | Mutating? | Arguments | Returns |
|---|---|---|---|
| `fs_list` | No | `path="@"`, `recursive=False`, `glob="*"`, `max_entries=200` | Virtual roots (when `path="@"`) or `{path, count, truncated, entries:[{name, path, is_dir, size_bytes, mtime}]}` |
| `fs_read_text` | No | `path`, `start_line=1`, `end_line=400` | `{path, total_lines, start_line, end_line, truncated, content}` |
| `fs_write_file` | Yes | `path`, `content`, `overwrite=False` | `{path, bytes_written, created}` |
| `fs_edit_file` | Yes | `path`, `target`, `replacement`, `replace_all=False` | `{path, replacements, bytes_written}` |
| `fs_delete` | Yes | `path`, `include_unity_meta=True` | `{deleted:[...], count}` (automatically removes sibling `.meta` when `include_unity_meta=True`) |
| `fs_copy` | Yes | `src`, `dst`, `overwrite=True` | `{src, dst, kind}` |
| `fs_search` | No | `pattern`, `dir`, `glob="*"`, `max_matches=100` | `{dir, pattern, engine, count, truncated, matches:[{path, line, text}]}` |

---

## Module B — Multimodal Visual Inspection (1 Tool)

| Tool | Mutating? | Arguments | Returns |
|---|---|---|---|
| `image_inspect` | No | `path`, `max_dim=1600`, `crop_rect=None` (`[x,y,w,h]`), `format="jpeg"|"png"|"webp"`, `quality=85` | `[TextContent(metadata_json), ImageContent(base64, mimeType)]`. Crops at full original resolution before resizing down to `max_dim`. |

> **Best Practice (Iron Rule #5)**: Save Unity verification screenshots to `Temp/` (never `Assets/`), then inspect with `image_inspect("@project/Temp/shot.png")`.

---

## Module C — Controlled Headless Compute (3 Tools)

| Tool | Mutating? | Arguments | Returns |
|---|---|---|---|
| `blender_run_script` | Yes | `script_path`, `script_args=[]`, `timeout_sec=180`, `async_job=False`, `factory_startup=True` | Always injects `--background`, `--factory-startup` (default), `--python-exit-code 1`, and `stdin=DEVNULL` under a bounded concurrency semaphore. Returns `{job_id, status, ...}` immediately if `async_job=True`, else final exit code & log tails. |
| `python_run_script` | Yes | `script_path`, `args=[]`, `cwd=None`, `timeout_sec=60`, `async_job=False` | Runs script under configured Python interpreter (`-u`, `stdin=DEVNULL`). |
| `python_eval` | Yes | `code`, `cwd=None`, `timeout_sec=30` | Isolated subprocess snippet execution (can be disabled live in Dear ImGui Settings). |

---

## Module D — Unity Orchestrator (7 Tools, Global Single-Thread FIFO Mutex)

| Tool | Mutating? | Arguments | Returns |
|---|---|---|---|
| `unity_refresh` | Yes | `scope="all"|"scripts"`, `compile=True`, `wait_ready=True`, `timeout_sec=180` | Forces Unity refresh/compile and automatically polls `wait_unity_ready` after Domain Reload socket disconnect. |
| `unity_run_menu` | Yes | `menu_path`, `save_before=False`, `async_job=True`, `timeout_sec=300` | Executes `[MenuItem]`. `save_before=True` avoids `isDirty` guards; `async_job=True` shields remote clients from 30s main-thread freeze timeouts. |
| `unity_scene` | `save` only | `action="get_active"|"save"|"get_hierarchy"`, `parent=None`, `max_depth=2`, `page_size=50` | Active scene name & `isDirty` status, save confirmation, or paginated hierarchy. |
| `unity_find_objects` | No | `query`, `method="by_name"|"by_component"` | Matching GameObjects / components in active scene. |
| `unity_read_console` | No | `types=["error","warning"]`, `count=30` | Recent Unity Console log entries. |
| `unity_read_editor_log` | No | `tail_lines=120`, `grep_regex=None`, `since_marker=None` | Direct lossless incremental read from `%LOCALAPPDATA%\Unity\Editor\Editor.log` (survives Domain Reload console wipes and auto-detects log rotation). |
| `unity_run_pipeline` | Yes | `steps=[...]`, `stop_on_error=True` | Queues multi-step pipeline (`refresh`, `save`, `scene`, `menu`, `wait_ready`, `editor_log`, `blender_script`) under a single `job_id`. |

---

## Module E — Async Job Manager & Optional Interactive Blender (3 Core + 3 Optional)

| Tool | Mutating? | Arguments | Returns |
|---|---|---|---|
| `job_status` | No | `job_id` | `{job_id, kind, target, status, elapsed_sec, exit_code, progress, log_path, result?, error?}` |
| `job_logs` | No | `job_id`, `tail_lines=100` | `{job_id, status, total_lines, lines:[...]}` |
| `job_cancel` | Yes | `job_id` | Cancels task & kills full subprocess tree via `psutil`. |
| `blender_live_execute` *(opt)* | Yes | `code` | Passthrough to local interactive Blender MCP (requires `[blender_live] enabled = true`). |
| `blender_live_get_scene_info` *(opt)* | No | *(none)* | Passthrough `get_scene_info` to local interactive Blender MCP. |
| `blender_live_look` *(opt)* | No | `camera_name=None`, `shading="SOLID"` | Passthrough viewport capture to local interactive Blender MCP. |
