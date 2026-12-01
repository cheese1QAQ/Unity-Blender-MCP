# Unity-Blender-MCP 工具参考手册（19 核心工具 + 3 可选透传工具）

本文档完整列出 `Unity-Blender-MCP` 暴露的全部 **19 个核心 MCP 工具**（按模块 A~E 分组）与 **3 个可选交互式 Blender 透传工具**（`blender_live_*`），所有工具名、参数默认值、写操作拦截策略与返回字段均与 `host/src/unity_blender_mcp/mcp_server.py` 及 `security.py` 实现严格一致。

---

## 全局安全与路径规范

在调用任何工具前，请务必了解以下统一约束：

1. **路径沙箱与 `@alias/...` 虚拟根路径（`PathSandbox`）**
   - 模块 A（`fs_*`）、模块 B（`image_inspect`）、模块 C（`blender_run_script`、`python_run_script`、`python_eval` 的 `cwd`）以及 `unity_run_pipeline` 的 `blender_script` 步骤，全部经过 `PathSandbox` 校验。
   - 校验逻辑会先展开环境变量，对最深已存在父目录执行 `os.path.realpath` 并折叠所有 `..` 路径段，再确认目标路径严格落在 `[security.allowed_roots]` 配置的白名单目录内，彻底阻断目录穿越与符号链接逃逸。
   - **强烈建议使用虚拟根路径前缀 `@alias/relative/path`**（例如 `@project/Assets/Scripts/Builder.cs`、`@project/Temp/shot.png`），无需硬编码 Windows 盘符（亦兼容 `alias:/relative/path` 及位于白名单内的绝对路径；**禁止**无前缀的裸相对路径）。
   - 首次接入时，调用 `fs_list(path="@")` 即可发现当前工作站配置的所有虚拟根别名。
2. **只读模式（Read-Only）与暂停模式（Pause）拦截**
   - **暂停模式（`server.paused = true`）**：所有 `/mcp` 请求返回 HTTP `503`，全部工具均被拒绝。
   - **只读模式（`server.read_only = true`）**：下表标注为 **「写操作（受 Read-Only 拦截）」** 的工具均会抛出 `ReadOnlyError`（注意：`unity_scene` **仅当 `action="save"` 时**被判定为写操作，`get_active` 与 `get_hierarchy` 保持可用）。
   - `python_eval` 额外受 `[compute].enable_python_eval` 开关控制，可在 Dear ImGui 面板随时热开关。
3. **全量审计**：所有工具调用及其耗时、脱敏参数摘要与错误堆栈均实时写入 Dear ImGui **实时审计 (Audit)** 面板。

---

## 模块 A — 目录白名单文件系统（7 个工具）

### 1. `fs_list`
- **写操作 / Read-Only 拦截**：否（只读）
- **说明**：列出白名单目录条目；传入 `path="@"`（或 `""`、`"/"`）时返回所有已配置的虚拟根目录别名。
- **参数**：
  | 参数 | 类型 | 默认值 | 说明 |
  |---|---|---|---|
  | `path` | `string` | `"@"` | 目标目录路径或 `"@"` |
  | `recursive` | `bool` | `False` | 是否递归遍历子目录（自动跳过 `.git`、`Library`、`Obj`、`Build`、`node_modules`、`__pycache__`、`.venv`） |
  | `glob` | `string` | `"*"` | 按文件名通配符过滤（如 `"*.cs"`、`"*.py"`） |
  | `max_entries` | `int` | `200` | 最大返回条数（服务端限制范围 `1..2000`） |
- **返回值**：
  - 当 `path="@"`：`{"path": "@", "roots": [{"alias": "project", "virtual_path": "@project", "exists": true}]}`
  - 当列出目录：`{"path": "@project/Assets", "count": 12, "truncated": false, "entries": [{"name": "...", "path": "@project/Assets/...", "is_dir": false, "size_bytes": 1024, "mtime": "ISO-8601 UTC"}]}`

### 2. `fs_read_text`
- **写操作 / Read-Only 拦截**：否（只读）
- **说明**：分页读取白名单内 UTF-8 文本文件的指定行区间（无效字节以替换符容错）。
- **参数**：
  | 参数 | 类型 | 默认值 | 说明 |
  |---|---|---|---|
  | `path` | `string` | *必填* | 文件路径（如 `@project/Assets/Editor/Build.cs`） |
  | `start_line` | `int` | `1` | 起始行号（1-based） |
  | `end_line` | `int` | `400` | 结束行号（含；单次跨度上限 2000 行） |
- **返回值**：`{"path", "total_lines", "start_line", "end_line", "truncated", "content"}`

### 3. `fs_write_file`
- **写操作 / Read-Only 拦截**：**是（受 Read-Only 拦截）**
- **说明**：创建或覆写文本文件（`.py` / `.cs` / `.shader` / `.json` 等），自动创建缺失父目录，并通过临时文件原子替换（`os.replace`）写盘防止半截文件损坏。
- **参数**：
  | 参数 | 类型 | 默认值 | 说明 |
  |---|---|---|---|
  | `path` | `string` | *必填* | 目标文件路径 |
  | `content` | `string` | *必填* | UTF-8 文本内容 |
  | `overwrite` | `bool` | `False` | 文件已存在时是否允许覆盖；为 `False` 时若存在则抛出 `FileExistsError` |
- **返回值**：`{"path", "bytes_written", "created"}`

### 4. `fs_edit_file`
- **写操作 / Read-Only 拦截**：**是（受 Read-Only 拦截）**
- **说明**：对已存在文件执行精确子串替换并原子写盘。
- **参数**：
  | 参数 | 类型 | 默认值 | 说明 |
  |---|---|---|---|
  | `path` | `string` | *必填* | 目标文件路径 |
  | `target` | `string` | *必填* | 要匹配的精确原文本（不可为空） |
  | `replacement` | `string` | *必填* | 替换后的新文本 |
  | `replace_all` | `bool` | `False` | 为 `False` 时仅允许唯一命中（若命中多处将报错防止误改）；为 `True` 时替换全部命中 |
- **返回值**：`{"path", "replacements", "bytes_written"}`

### 5. `fs_delete`
- **写操作 / Read-Only 拦截**：**是（受 Read-Only 拦截）**
- **说明**：删除白名单内的文件或目录（**严禁删除白名单根目录本身**）。
- **参数**：
  | 参数 | 类型 | 默认值 | 说明 |
  |---|---|---|---|
  | `path` | `string` | *必填* | 要删除的文件或目录路径 |
  | `include_unity_meta` | `bool` | `True` | 默认同步删除同级 `<name>.meta` 文件，防止 Unity 产生孤儿 Meta 警告 |
- **返回值**：`{"deleted": ["@project/...", "@project/....meta"], "count": 2}`

### 6. `fs_copy`
- **写操作 / Read-Only 拦截**：**是（受 Read-Only 拦截）**
- **说明**：在白名单目录之间复制文件或整个目录（例如将工作区脚本同步至 Unity `Assets/`，或归档 `Temp/` 验图）。
- **参数**：
  | 参数 | 类型 | 默认值 | 说明 |
  |---|---|---|---|
  | `src` | `string` | *必填* | 源文件或目录路径 |
  | `dst` | `string` | *必填* | 目标文件或目录路径 |
  | `overwrite` | `bool` | `True` | 目标已存在时是否覆盖合并 |
- **返回值**：`{"src", "dst", "kind": "file" | "dir"}`

### 7. `fs_search`
- **写操作 / Read-Only 拦截**：否（只读）
- **说明**：在白名单目录内按正则表达式搜索文本文件。优先调用系统 `rg`（ripgrep，20s 超时）；未安装 `rg` 时自动回退为纯 Python 搜索（跳过 `.git`/`Library` 等目录、二进制文件及超过 4 MiB 的单文件）。
- **参数**：
  | 参数 | 类型 | 默认值 | 说明 |
  |---|---|---|---|
  | `pattern` | `string` | *必填* | 正则表达式 |
  | `dir` | `string` | *必填* | 搜索起始目录 |
  | `glob` | `string` | `"*"` | 文件名通配符过滤（如 `"*.cs"`） |
  | `max_matches` | `int` | `100` | 最大匹配条数（范围 `1..1000`） |
- **返回值**：`{"dir", "pattern", "engine": "rg" | "python", "count", "truncated", "matches": [{"path", "line", "text"}]}`（单行文本截断至 300 字符）

---

## 模块 B — 多模态视觉验图引擎（1 个工具）

### 8. `image_inspect`
- **写操作 / Read-Only 拦截**：否（只读）
- **说明**：读取 Blender 渲染图或 Unity 验图截图，自动纠正 EXIF 方向，可选先按原图全分辨率裁切局部区域，再按最大边长 `max_dim` 使用 Lanczos 高质量缩放，编码为原生 MCP `ImageContent` 返回，同时计入监控面板的「图片回传流量」统计。
- **参数**：
  | 参数 | 类型 | 默认值 | 说明 |
  |---|---|---|---|
  | `path` | `string` | *必填* | 图片路径（推荐 `@project/Temp/shot.png`） |
  | `max_dim` | `int` | `1600` | 输出图片长边像素上限（范围 `64..4096`） |
  | `crop_rect` | `list[int] \| None` | `None` | 原图全分辨率裁切矩形 `[x, y, w, h]`（先裁切再缩放，用于看清材质接缝、文字或远处建筑细节） |
  | `format` | `string` | `"jpeg"` | 输出格式：`"jpeg"`（兼容 `"jpg"`）、`"png"` 或 `"webp"` |
  | `quality` | `int` | `85` | 有损压缩质量（范围 `10..98`，对 `jpeg`/`webp` 生效） |
- **返回值**：包含两项内容块：
  1. `TextContent`（元数据 JSON）：`{"path", "original_size": [w, h], "crop_rect": [x, y, w, h] | null, "returned_size": [w, h], "format", "mime_type", "bytes"}`
  2. `ImageContent`：`type="image"`, `data="<base64>"`, `mime_type="image/jpeg" | "image/png" | "image/webp"`
- **实战提示（铁律 #5）**：
  - **Unity 截图必须写入 `Temp/`（如 `@project/Temp/verify_01.png`），严禁写入 `Assets/`**，否则每次截图都会触发 Unity `AssetDatabase` 自动导入，造成严重卡顿并污染工程资源。
  - 先用默认 `max_dim=1600` 看全景构图，若需核对局部穿模/UV/光影，再带 `crop_rect=[x, y, w, h]` 二次放大核验。

---

## 模块 C — 受控无头算力引擎（3 个工具）

### 9. `blender_run_script`
- **写操作 / Read-Only 拦截**：**是（受 Read-Only 拦截）**
- **说明**：通过有界并发信号量池（`[compute].blender_max_concurrency`，默认 `2`）调用本地 `blender.exe` 无头执行 Python 脚本。
- **参数**：
  | 参数 | 类型 | 默认值 | 说明 |
  |---|---|---|---|
  | `script_path` | `string` | *必填* | 白名单内的 `.py` 脚本路径 |
  | `script_args` | `list[str] \| None` | `None` | 透传给脚本的参数（置于 Blender 命令行 `--` 之后） |
  | `timeout_sec` | `float` | `180.0` | 超时秒数（最低 `5.0`），超时后自动强杀整棵子进程树 |
  | `async_job` | `bool` | `False` | 为 `True` 时立即返回 `job_id`；为 `False` 时等待执行结束返回最终结果 |
  | `factory_startup` | `bool` | `True` | 是否附加 `--factory-startup` 屏蔽用户插件干扰 |
- **强制防卡死机制（铁律 #1）**：
  - 始终强制注入 `--background`、`--python-exit-code 1`（脚本异常必返回非零退出码）、`stdin=DEVNULL`（Windows 下附加 `CREATE_NO_WINDOW`），工作目录为脚本所在目录。
- **返回值**：
  - `async_job=True`：`{"job_id", "status": "queued", "target", "async": true, "flags_enforced": {"background": true, "factory_startup": true, "python_exit_code": 1, "stdin_devnull": true}}`
  - `async_job=False`：同 `job_status` 完整结构，其中 `result` 包含 `job_id`、`status`、`exit_code`、`elapsed_sec`、`stdout_tail`（末 80 行）、`stderr_tail`（末 80 行）、`log_path`、`error?`。

### 10. `python_run_script`
- **写操作 / Read-Only 拦截**：**是（受 Read-Only 拦截）**
- **说明**：在受控 Python 解释器（`[compute].python_exe`，留空则使用宿主当前 Python 解释器）下以 `-u` 无缓冲模式和 `stdin=DEVNULL` 运行白名单内脚本，受 `[compute].python_max_concurrency`（默认 `4`）并发限制。
- **参数**：
  | 参数 | 类型 | 默认值 | 说明 |
  |---|---|---|---|
  | `script_path` | `string` | *必填* | 白名单内 `.py` 脚本路径 |
  | `args` | `list[str] \| None` | `None` | 传给脚本的命令行参数 |
  | `cwd` | `string \| None` | `None` | 工作目录（须位于白名单内；留空默认取脚本所在目录） |
  | `timeout_sec` | `float` | `60.0` | 超时秒数（最低 `2.0`） |
  | `async_job` | `bool` | `False` | 是否异步提交 |
- **返回值**：`async_job=True` 返回 `{"job_id", "status": "queued", "target", "async": true}`；否则返回完整任务结果（含 `stdout_tail` / `stderr_tail` / `exit_code`）。

### 11. `python_eval`
- **写操作 / Read-Only 拦截**：**是（受 Read-Only 拦截，且额外受 `[compute].enable_python_eval` 开关控制）**
- **说明**：以独立子进程（`python -u -c <code>`）执行简短的几何/数学/JSON 校验片段。若在 Dear ImGui Settings 中关闭了「允许远程调用 python_eval」，将抛出 `SecurityError`。
- **参数**：
  | 参数 | 类型 | 默认值 | 说明 |
  |---|---|---|---|
  | `code` | `string` | *必填* | Python 代码片段 |
  | `cwd` | `string \| None` | `None` | 可选工作目录（须位于白名单内；留空默认取首个白名单根目录） |
  | `timeout_sec` | `float` | `30.0` | 超时秒数（服务端限制范围 `1.0..120.0`） |
- **返回值**：同同步 `job_status` 结果结构（包含 `exit_code`、`stdout_tail`、`stderr_tail`、`log_path`）。

---

## 模块 D — Unity 编排器（7 个工具，全局单线程 FIFO 互斥锁）

除 `unity_read_editor_log` 直接读盘外，本模块所有工具均经由全局单线程 FIFO 互斥锁（`UnityMutex`）严格串行访问本地 Unity MCP（默认 `http://127.0.0.1:8081/mcp`），彻底杜绝并发调用导致的编辑器崩溃，并自动处理 Session 失效重试与 Domain Reload 断连恢复。

### 12. `unity_refresh`
- **写操作 / Read-Only 拦截**：**是（受 Read-Only 拦截）**
- **说明**：强制触发 Unity `AssetDatabase` 刷新与脚本编译。若刷新引发 Domain Reload 导致本地连接断开（属于预期行为），会自动记录并等待 1 秒后轮询 `wait_unity_ready` 直至 Unity 重新上线。
- **参数**：
  | 参数 | 类型 | 默认值 | 说明 |
  |---|---|---|---|
  | `scope` | `string` | `"all"` | 刷新范围：`"all"` 或 `"scripts"` |
  | `compile` | `bool` | `True` | 是否请求脚本编译（`True` 发送 `"request"`，`False` 发送 `"none"`） |
  | `wait_ready` | `bool` | `True` | 刷新后是否阻塞轮询等待 Unity 重新就绪 |
  | `timeout_sec` | `float` | `180.0` | 等待 Unity 恢复就绪的总超时秒数 |
- **返回值**：`{"scope", "compile", "reloaded_disconnect", "refresh_response", "ready": {"ready": true, "attempts", "elapsed_sec", "tool_count"} | null}`

### 13. `unity_run_menu`
- **写操作 / Read-Only 拦截**：**是（受 Read-Only 拦截）**
- **说明**：触发 Unity `[MenuItem]` 菜单命令。若重型菜单阻塞 Unity 主线程导致本地连接断开，自动切换 `wait_unity_ready` 轮询直至 Unity 恢复响应。
- **参数**：
  | 参数 | 类型 | 默认值 | 说明 |
  |---|---|---|---|
  | `menu_path` | `string` | *必填* | Unity 菜单路径（如 `"Tools/World/Rebuild Terrain"`） |
  | `save_before` | `bool` | `False` | 执行前是否先调用 `unity_scene(action="save")` 规避脏场景拦截（**铁律 #4**） |
  | `async_job` | `bool` | `True` | **默认 `True`**，立即返回 `job_id`，避免远程客户端因主线程冻结 >30s 超时（**铁律 #2**） |
  | `timeout_sec` | `float` | `300.0` | 任务总超时秒数（最低 `10.0`） |
- **返回值**：
  - `async_job=True`：`{"job_id", "status": "queued", "menu_path", "async": true}`（通过 `job_status` / `job_logs` 查询进度与结果）
  - `async_job=False`：`{"menu_path", "save_before", "disconnected_and_recovered", "result", "ready"}`

### 14. `unity_scene`
- **写操作 / Read-Only 拦截**：**条件写操作 — 仅 `action="save"` 受 Read-Only 拦截**；`get_active` 与 `get_hierarchy` 为只读操作
- **说明**：查询当前激活场景及 `isDirty` 状态、保存当前场景，或分页浏览场景层级树。成功执行 `get_active`/`save` 时会同步刷新 Dear ImGui 监控台的场景与 `[DIRTY]`/`[CLEAN]` 状态。
- **参数**：
  | 参数 | 类型 | 默认值 | 说明 |
  |---|---|---|---|
  | `action` | `string` | `"get_active"` | 操作类型：`"get_active"` \| `"save"` \| `"get_hierarchy"` |
  | `parent` | `string \| None` | `None` | `get_hierarchy` 时可选指定父节点名称/路径 |
  | `max_depth` | `int` | `2` | `get_hierarchy` 展开深度（最低 `1`） |
  | `page_size` | `int` | `50` | `get_hierarchy` 分页大小（范围 `1..500`） |
- **返回值**：`{"action", "result": <Unity MCP 返回结构>}`

### 15. `unity_find_objects`
- **写操作 / Read-Only 拦截**：否（只读）
- **说明**：在当前激活场景中按对象名或组件类型检索 GameObject。
- **参数**：
  | 参数 | 类型 | 默认值 | 说明 |
  |---|---|---|---|
  | `query` | `string` | *必填* | 搜索关键词或组件类型名 |
  | `method` | `string` | `"by_name"` | 搜索方式：`"by_name"` 或 `"by_component"` |
- **返回值**：`{"query", "method", "result": <Unity MCP 匹配结果>}`

### 16. `unity_read_console`
- **写操作 / Read-Only 拦截**：否（只读）
- **说明**：通过 Unity MCP 读取当前编辑器 Console 面板的最近消息。
- **参数**：
  | 参数 | 类型 | 默认值 | 说明 |
  |---|---|---|---|
  | `types` | `list[str] \| None` | `None`（默认 `["error", "warning"]`） | 过滤日志级别列表（如 `["error", "warning", "log"]`） |
  | `count` | `int` | `30` | 返回条数（范围 `1..500`） |
- **返回值**：`{"types", "count", "result": <Unity Console 条目>}`
- **实战提示**：Domain Reload 会清空 Unity Console；若需要可靠排查编译错误或烘焙统计，请优先使用 `unity_read_editor_log`。

### 17. `unity_read_editor_log`
- **写操作 / Read-Only 拦截**：否（只读；直接读取磁盘文件，**无需等待 Unity 互斥锁，即使 Unity 卡死或正在重载也可随时调用**）
- **说明**：直接读取 Windows `%LOCALAPPDATA%\Unity\Editor\Editor.log`（路径可在 `[unity].editor_log_path` 自定义），支持正则过滤与增量偏移读取，绝不因 Domain Reload 丢失日志（**铁律 #3**）。
- **参数**：
  | 参数 | 类型 | 默认值 | 说明 |
  |---|---|---|---|
  | `tail_lines` | `int` | `120` | 最多返回的尾部行数（范围 `1..2000`） |
  | `grep_regex` | `string \| None` | `None` | 正则过滤表达式（默认忽略大小写 `re.IGNORECASE`） |
  | `since_marker` | `string \| None` | `None` | 增量读取游标：可传入上次返回的 `next_line_marker`（纯数字行号），或传入任意自定义命名书签（如 `"bake_run"`，服务端自动记住行号与文件大小并在 Unity 重启截断日志时自动归零） |
- **返回值**：
  ```json
  {
    "exists": true,
    "path": "C:/Users/.../AppData/Local/Unity/Editor/Editor.log",
    "file_size_bytes": 524288,
    "total_lines": 6420,
    "next_line_marker": "6420",
    "reset_detected": false,
    "returned_count": 45,
    "truncated": false,
    "lines": ["..."]
  }
  ```

### 18. `unity_run_pipeline`
- **写操作 / Read-Only 拦截**：**是（受 Read-Only 拦截）**
- **说明**：将多步 Unity 与无头 Blender 操作编排为单个有序流水线，以异步任务提交（立即返回 `job_id`），在单次全局互斥锁持有期内依次执行，减少跨网往返并保证原子顺序。
- **参数**：
  | 参数 | 类型 | 默认值 | 说明 |
  |---|---|---|---|
  | `steps` | `list[dict]` | *必填（非空）* | 有序步骤列表，每步通过 `"type"`（或 `"action"`）指定类型 |
  | `stop_on_error` | `bool` | `True` | 某步失败时是否立即中止后续步骤 |
- **支持的全部 7 种步骤 `type`**：
  | 步骤 `type` | 支持的参数字段 | 说明 |
  |---|---|---|
  | `refresh` | `scope="all"`, `compile=True`, `wait_ready=True`, `timeout_sec=180` | 刷新并编译 Unity，自动从 Domain Reload 恢复 |
  | `save` | *(无)* | 保存当前激活场景 |
  | `scene` | `scene_action="get_active"`, `parent=None`, `max_depth=2`, `page_size=50` | 查询场景信息或层级 |
  | `menu` / `run_menu` | `menu_path` (*必填*), `save_before=False`, `timeout_sec=300` | 同步执行指定 `[MenuItem]`（断连自动恢复） |
  | `wait_ready` | `timeout_sec=180` | 显式轮询等待 Unity MCP 就绪 |
  | `editor_log` | `tail_lines=120`, `grep_regex=None`, `since_marker=None` | 读取 `Editor.log`（如抓取编译报错或指标） |
  | `blender_script` | `script_path` (*必填*), `script_args=[]`, `timeout_sec=180`, `factory_startup=True` | 运行无头 Blender 脚本（非零退出码视为步骤失败） |
- **提交示例**：
  ```json
  {
    "stop_on_error": true,
    "steps": [
      { "type": "blender_script", "script_path": "@workspace/scripts/export_bridge.py" },
      { "type": "refresh", "scope": "all", "compile": true, "wait_ready": true },
      { "type": "save" },
      { "type": "menu", "menu_path": "Tools/World/Rebuild & Capture Temp", "timeout_sec": 300 },
      { "type": "editor_log", "tail_lines": 80, "grep_regex": "error|exception|capture" }
    ]
  }
  ```
- **返回值**：
  - 提交时立即返回：`{"job_id", "status": "queued", "steps_total", "async": true}`
  - 完成后通过 `job_status(job_id)` 获取 `result`：`{"steps_total", "steps_completed", "all_ok", "results": [{"step", "type", "ok", "elapsed_sec", "result" | "error"}]}`

---

## 模块 E — 异步任务管理（3 个核心工具）与可选 Live Blender（3 个可选工具）

### 19. `job_status`
- **写操作 / Read-Only 拦截**：否（只读）
- **说明**：查询异步任务（`blender_run_script`、`python_run_script`、`unity_run_menu`、`unity_run_pipeline`）的实时状态、已耗时、退出码、当前进度阶段与最终结果。
- **参数**：
  | 参数 | 类型 | 默认值 | 说明 |
  |---|---|---|---|
  | `job_id` | `string` | *必填* | 任务 ID（格式 `job_<10位hex>`） |
- **返回值**：
  ```json
  {
    "job_id": "job_a1b2c3d4e5",
    "kind": "blender | python | python_eval | unity_menu | unity_pipeline",
    "target": "@workspace/scripts/export_bridge.py",
    "status": "queued | running | succeeded | failed | timed_out | cancelled",
    "elapsed_sec": 12.345,
    "exit_code": 0,
    "progress": "exited (0)",
    "log_path": "D:/.../logs/jobs/job_a1b2c3d4e5.log",
    "error": "仅失败/超时/取消时出现",
    "result": {}
  }
  ```

### 20. `job_logs`
- **写操作 / Read-Only 拦截**：否（只读）
- **说明**：读取指定任务落盘日志的末尾行（包含带时间戳的 `stdout`、`[stderr]` 与进度事件）。
- **参数**：
  | 参数 | 类型 | 默认值 | 说明 |
  |---|---|---|---|
  | `job_id` | `string` | *必填* | 任务 ID |
  | `tail_lines` | `int` | `100` | 读取末尾行数（范围 `1..5000`） |
- **返回值**：`{"job_id", "status", "total_lines", "lines": [...]}`

### 21. `job_cancel`
- **写操作 / Read-Only 拦截**：**是（受 Read-Only 拦截）**
- **说明**：取消排队中或运行中的任务，并通过 `psutil` 递归终止并强杀其整棵子进程树（防止孤儿 `blender.exe` 或 `python.exe` 残留占用 GPU/内存）。
- **参数**：
  | 参数 | 类型 | 默认值 | 说明 |
  |---|---|---|---|
  | `job_id` | `string` | *必填* | 要取消的任务 ID |
- **返回值**：取消后的最新 `job_status` 对象。

---

### 可选扩展：现代交互式 Blender Live MCP 透传（8 个工具）

默认在 `[blender_live] enabled = true` 时启用，支持双协议自动识别：
- **原生 TCP Socket**（默认 `tcp://127.0.0.1:9876`）：深度对接 **`ahujasid/mcp-for-blender` v2.1+**（兼容旧版 v1），与 `CoplayDev/unity-mcp` 内置 `blender_bridge` 共用端口。
- **通用 HTTP Streamable MCP**（例如 `seehiong/blender-mcp-bridge` 的 `http://127.0.0.1:8008/mcp/` 或 `dcc-mcp-blender`）：自动列举与透传全部上游工具及内联图片。

| 工具名 | 写操作 / Read-Only 拦截 | 参数（含默认值） | 说明 |
|---|---|---|---|
| `blender_live_list_tools` | 否（只读） | *(无参数)* | 探测上游能力（TCP 返回 `get_addon_info` 版本与能力表；HTTP 返回完整 `tools/list`） |
| `blender_live_get_scene_info` | 否（只读） | *(无参数)* | 查询交互式 Blender 当前场景对象、材质与相机概览 |
| `blender_live_get_object_info` | 否（只读） | `name: str` | 查询指定对象的变换、世界包围盒（AABB）、材质与网格统计 |
| `blender_live_api_lookup` | 否（只读） | `query: str \| None = None`, `node_type: str \| None = None`, `property_overrides: dict \| None = None` | 实时查询当前 Blender 的 `bpy` RNA API 或 Shader/Geometry 节点插槽定义（防跨版本 API 幻觉） |
| `blender_live_look` | 否（只读） | `mode: str = "viewport"`, `shading: str = "solid"`, `camera_name: str \| None = None`, `target: list[str] \| None = None`, `max_size: int = 1280` | 捕获视口（`viewport`）、相机（`camera`）或 2×2 多视角拼图（`angles`），支持 `solid`/`material`/`rendered`/`wireframe`/`xray`，直接返回 MCP `ImageContent` |
| `blender_live_execute` | **是（受 Read-Only 拦截）** | `code: str` | 在本地交互式 Blender 会话中执行 `bpy` Python 代码 |
| `blender_live_export` | **是（受 Read-Only 拦截）** | `filepath: str`, `format: str = "glb"`, `object_names: list[str] \| None = None`, `selection_only: bool = False`, `apply_modifiers: bool = True` | 经路径沙箱校验后直接导出 `.glb` / `.fbx` 到工作区（如 `@project/Assets/Models/prop.glb`）供 Unity 导入 |
| `blender_live_call` | **是（受 Read-Only 拦截）** | `tool_name: str`, `arguments: dict \| None = None` | 通用透传调用任意上游 TCP 指令或 HTTP MCP 工具（如 `blender-mcp-bridge` 的 98 个强类型工具），自动提取返回的 `ImageContent` |

---

## 推荐端到端视觉闭环工作流

以下为远程 AI Agent 进行 Unity + Blender 迭代建图的标准安全流程：

1. **探索目录**：调用 `fs_list(path="@")` 确认 `@project` 与 `@workspace` 虚拟根。
2. **编写/修改脚本**：使用 `fs_write_file` / `fs_edit_file` 更新 Blender 生成脚本或 Unity Editor C# 工具脚本。
3. **无头生成资产**：调用 `blender_run_script(script_path="@workspace/gen_prop.py", async_job=True)`，轮询 `job_status` / `job_logs` 直至 `succeeded`。
4. **刷新编译并执行重建**：调用 `unity_run_pipeline` 串联 `refresh` → `save` → `menu`（截图输出至 `@project/Temp/verify_view.png`）→ `editor_log`（正则检查 `error|exception`）。
5. **视觉验收闭环**：调用 `image_inspect(path="@project/Temp/verify_view.png", max_dim=1600)` 检视全局效果；若需放大细节，再传 `crop_rect=[x, y, w, h]` 进行原图分辨率局部复核。
