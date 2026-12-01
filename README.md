# Unity-Blender-MCP

**面向 Windows 工作站的远程 3D 建图与场景开发 MCP 服务器（Dear ImGui 实时监控面板 + 受控 MCP Streamable HTTP 引擎 + Cloudflare Tunnel / 自建 Go Relay 双模式穿透）。**

`Unity-Blender-MCP` 源于真实 VRChat / Unity / Blender 大世界生产工作流，旨在将运行在内网 Windows 工作站上的 **Unity Editor** 与 **Blender CLI**，以 **安全可控、全程可观测、断线自愈、视觉闭环** 的方式暴露为标准 MCP Streamable HTTP 服务，供远程 AI Agent（如云端编码 Agent、跨设备 IDE 或自动化管线）直接调用。

---

## 系统架构

```mermaid
flowchart LR
    Agent["远程 AI Agent (MCP Client)"]

    subgraph Entry["公网入口 (二选一，或仅本地模式)"]
        CF["方案 A：Cloudflare Tunnel (cloudflared)"]
        Relay["方案 B：自建 Go Relay (Docker + Caddy 自动 HTTPS)"]
    end

    subgraph WinHost["内网 Windows 工作站 (host/)"]
        UI["Dear ImGui 实时监控面板 (60 FPS 主线程)"]
        Tunnel["出站 WSS 客户端 / cloudflared / 本地 HTTP"]
        Core["MCP Streamable HTTP + Bearer 鉴权 + 审计日志"]

        subgraph Modules["5 大受控执行引擎 (19 核心工具 + 3 可选透传)"]
            FS["模块 A：目录白名单文件系统 (7 工具, @alias 虚拟根)"]
            Vision["模块 B：多模态视觉验图 (Pillow 裁切缩放 -> ImageContent)"]
            CLI["模块 C：无头算力池 (Blender CLI 信号量 + 受控 Python)"]
            UnityBr["模块 D：Unity 编排器 (FIFO 互斥锁 + 重载恢复 + Editor.log)"]
            Jobs["模块 E：异步任务管理器 (落盘日志 + 超时强杀进程树)"]
        end
    end

    Agent -->|"HTTPS Streamable HTTP + Bearer"| CF
    Agent -->|"HTTPS Streamable HTTP + Bearer"| Relay
    CF -->|"本地回环 HTTP"| Tunnel
    Tunnel -.->|"出站 WSS 反向长连接"| Relay
    Tunnel <--> Core
    UI <-->|"线程安全快照与即时控制"| Core
    Core --> Modules
```

---

## 6 大实战避坑铁律

本项目的核心机制均针对大世界 3D 开发中最常见、最致命的自动化故障点专项设计：

1. **铁律 1 — Blender 无头执行防卡死与并发管控**
   `blender_run_script` 强制注入 `--background`、`--factory-startup`（默认开启）、`--python-exit-code 1` 并绑定 `stdin=DEVNULL`，避免弹窗阻塞或异常吞错；通过有界并发信号量（默认 `blender_max_concurrency = 2`）保护内存与 GPU，超时或取消时借助 `psutil` 强杀整棵子进程树。
2. **铁律 2 — Unity 主线程冻结与 Domain Reload 断连自愈**
   编译脚本或执行重型 `[MenuItem]` 往往会阻塞 Unity 主线程超过 30 秒，导致本地 MCP 套接字断开。`unity_run_menu` 默认以异步任务执行（`async_job=True`），与 `unity_refresh` 共同内置 `wait_unity_ready` 轮询恢复机制，待 Unity 完成重载重新上线后自动续接流程。
3. **铁律 3 — `Editor.log` 无损增量读取**
   Unity 触发 Domain Reload 时会清空编辑器 Console 面板。`unity_read_editor_log` 绕过 Unity RPC，直接读取宿主机 `%LOCALAPPDATA%\Unity\Editor\Editor.log`，支持正则过滤（`grep_regex`）、增量游标/命名书签（`since_marker`）及日志轮转重置检测，绝不丢失编译报错与烘焙指标。
4. **铁律 4 — 脏场景（Dirty Scene）防拦截守卫**
   破坏性重建或烘焙菜单在场景存在未保存改动（`isDirty=true`）时极易弹出确认框或中止执行。调用 `unity_run_menu(..., save_before=True)` 会在触发菜单前自动执行场景保存，并在监控面板实时展示当前场景名与 `[DIRTY]` / `[CLEAN]` 状态。
5. **铁律 5 — 多模态视觉闭环与 `Temp/` 截图规范**
   Unity 验图截图**严禁**写入 `Assets/` 目录（否则会触发无意义的 `AssetDatabase` 反复导入），应输出至项目 `Temp/`（如 `@project/Temp/shot.png`）。`image_inspect` 先在原图全分辨率下执行 `crop_rect=[x,y,w,h]` 局部放大裁切，再按 `max_dim=1600`（Lanczos）缩放编码，原生返回 MCP `ImageContent`。
6. **铁律 6 — Unity 全局单线程 FIFO 互斥锁与严格路径沙箱**
   所有需要与 Unity Editor 交互的工具统一经由全局单线程 FIFO 互斥锁（`UnityMutex`）串行调度，杜绝并发刷新与场景修改造成的竞态崩溃；所有文件与脚本路径均通过 `os.path.realpath` 解析并严格限制在 `allowed_roots` 白名单目录内，使用 `@alias/...` 虚拟路径彻底屏蔽目录穿越与符号链接逃逸。

---

## Dear ImGui 60 FPS 监控面板

宿主端内置基于 `imgui-bundle` + `ImPlot` 的原生桌面监控台（自动加载 Windows 微软雅黑/黑体等中文字体，亦可加 `--headless` 参数无头运行）：

- **顶部全局状态与紧急控制栏**
  - 实时健康指示灯（`RUNNING` / `PAUSED` / `TUNNEL ...` / `ERROR`）、本地监听地址、当前穿透模式、隧道 RTT 延迟、运行时长与 `[READ-ONLY]` 标识。
  - 一键运维按钮：**暂停接收 (Pause)** / **恢复接收 (Resume)**（开启后外部 `/mcp` 请求统一返回 `503`）、**切换只读模式 (Read-Only)**（拦截全部写操作与执行类工具）、**紧急停止全部任务 (Kill All)**（取消并强杀全部排队/运行中子进程树）、**复制公网 MCP URL**、**轮换 Bearer Token**（生成新密钥并原子写盘 + 复制剪贴板）、**复制 Token**、**显示明文 Token**。
- **标签页 1 — 总览 (Overview)**
  - **连接与穿透面板**：展示穿透模式、连接状态、MCP 公网入口、重连次数、最近心跳时间、活跃/累计远程请求数、图片回传流量（MB）、一键「重连 / 重启隧道」按钮，以及 **ImPlot 实时遥测曲线**（Tunnel RTT ms 与运行中任务数）。
  - **Unity Orchestrator 面板**：显示本地 Unity MCP 连通状态、当前激活场景及 `[DIRTY]` / `[CLEAN]` 标记、全局互斥锁当前持有者与 FIFO 等待队列、`Editor.log` 路径与读取行偏移，提供「测试 Unity 连通」与「打开 Editor.log」快捷按钮。
  - **Blender CLI 无头算力池面板**：展示并发占用进度条（如 `1 / 2`）、`blender.exe` 路径、版本检测结果、一键「重新检测 Blender 版本」以及正在执行的脚本列表。
- **标签页 2 — 任务队列 (Jobs)**
  - 左侧表格列出全部异步/同步任务（Job ID、类型、目标、耗时、状态及单任务 `Cancel` 按钮）；右侧实时追踪选中任务的落盘日志流，支持自动滚屏与一键复制日志。
- **标签页 3 — 实时审计 (Audit)**
  - 按序展示全部 MCP 工具调用与 HTTP 鉴权/暂停拦截记录（序号、时间、工具名、脱敏参数摘要、耗时 ms、执行结果/报错），支持关键词过滤、「仅看 Error」筛选与自动滚屏。
- **标签页 4 — 配置与白名单 (Settings)**
  - 可视化编辑 `@alias` 安全目录白名单（`allowed_roots`）、Blender/Python 路径与最大并发数、`python_eval` 实时开关、本地 Unity MCP URL 与 `Editor.log` 路径、可选 `blender_live` 透传配置以及 `local` / `cloudflare` / `relay` 穿透配置。点击 **保存并应用到 config.toml** 即原子写盘并热生效。

---

## 仓库目录结构

```text
Unity-Blender-MCP/
├── .github/workflows/
│   ├── ci.yml                  # CI：Go Relay 校验 + Linux Docker E2E + Windows 打包与冒烟测试
│   └── release.yml             # Release：推送 v* tag 自动打包 Windows ZIP + Linux Relay 二进制并发布
├── host/                       # Windows 本地宿主端 (Python 3.12 + imgui-bundle + MCP SDK)
│   ├── src/unity_blender_mcp/
│   │   ├── launcher.py         # PyInstaller 打包入口
│   │   ├── main.py             # CLI 与 Dear ImGui 入口 (支持 --headless / --config / --host / --port)
│   │   ├── runtime.py          # 后台 asyncio 引擎线程与 UI 控制桥接
│   │   ├── config.py           # Pydantic TOML 配置模型与原子热持久化
│   │   ├── security.py         # PathSandbox (@alias 虚拟根)、Bearer 鉴权、Pause / Read-Only 守卫
│   │   ├── state.py            # 供 60 FPS UI 读取的线程安全状态快照
│   │   ├── mcp_server.py       # Streamable HTTP ASGI 应用 + 19 核心 (+3 可选) 工具注册
│   │   ├── jobs.py             # 异步 JobManager（落盘日志、超时控制、psutil 进程树强杀）
│   │   ├── tunnel_client.py    # 出站 WSS 反向隧道客户端（15s 心跳、RTT 测算、指数退避重连）
│   │   ├── cloudflared.py      # 托管 cloudflared.exe（Quick Tunnel 与 Named Tunnel）
│   │   ├── tunnel_manager.py   # local / cloudflare / relay 三模式统一控制器
│   │   ├── tools/              # fs_tools, vision_tools, compute_tools, unity_tools, blender_live
│   │   └── ui/monitor_app.py   # Dear ImGui + ImPlot 60 FPS 桌面监控面板
│   ├── config.example.toml     # 宿主端完整配置模板
│   ├── pyproject.toml
│   ├── scripts/build_windows.ps1  # Windows PyInstaller 打包脚本
│   ├── scripts/run_windows.ps1    # Windows 源码一键运行脚本
│   └── tests/                  # pytest 测试集 (M1 核心 + M2 引擎/MCP + M4 Docker Relay E2E)
├── relay/                      # 公网自建 Go 1.23 中继服务器
│   ├── cmd/relay/main.go
│   ├── internal/               # config, protocol, ratelimit, tunnel (Hub), httpproxy
│   ├── scripts/deploy.sh       # VPS 一键命令行部署与运维脚本 (注册 ubmcp-relay 命令)
│   ├── Dockerfile              # 多阶段构建超轻量 Alpine 镜像 (自动发布多架构 GHCR)
│   ├── docker-compose.yml      # Relay + Caddy 2 自动 HTTPS 一键编排
│   ├── Caddyfile               # 禁用缓冲 (flush_interval -1) 的 SSE 友好反代配置
│   ├── .env.example            # 中继端环境变量模板
│   ├── systemd/unity-blender-mcp-relay.service
│   └── DEPLOY.md               # 公网中继服务器完整中文部署指南
└── docs/
    ├── protocol.md             # Relay ↔ Host 反向隧道 WSS 协议规范
    └── tool_schemas.md         # 19 个核心工具 + 3 个可选透传工具完整参考手册
```

---

## 快速开始（Windows 宿主端）

提供**预编译成品直用**与**源码运行/构建**两种获取方式：

### 方式一：下载预编译 Windows 可执行压缩包（推荐日常使用）

无需安装 Python 或配置编译环境：

1. 前往仓库的 **GitHub Releases** 页面（获取正式发布版），或在 **GitHub Actions → `CI & Windows Build`** 最新成功记录中下载构建产物 **`Unity-Blender-MCP-windows-x64.zip`**。
2. 将压缩包解压到任意本地目录（例如 `D:\Tools\Unity-Blender-MCP\`），目录内包含 `Unity-Blender-MCP.exe` 与配置模板 `config.example.toml`。
3. （可选）将 `config.example.toml` 复制为 `config.toml` 并按需修改；若直接双击 `Unity-Blender-MCP.exe`，程序会在同级目录自动生成默认 `config.toml` 并随机创建高强度 `bearer_token`。
4. 启动后可在 Dear ImGui 监控台的 **配置与白名单 Settings** 标签页中可视化添加 Unity 项目与脚本目录（`@project`、`@workspace` 等）、设置 `blender.exe` 路径与穿透模式，点击 **保存并应用到 config.toml** 即可生效。

命令行可选参数（适用于脚本拉起或无窗口模式）：

```powershell
# 指定配置文件路径启动 GUI
.\Unity-Blender-MCP.exe --config D:\Configs\mcp.toml

# 无 GUI 窗口后台模式（适合 SSH / 自动化 / CI 冒烟）
.\Unity-Blender-MCP.exe --headless --host 127.0.0.1 --port 8765 --config .\config.toml
```

### 方式二：本地源码运行与自行打包（推荐开发者）

前置要求：Windows 10/11，已安装 [`uv`](https://docs.astral.sh/uv/)（`irm https://astral.sh/uv/install.ps1 | iex`），脚本会自动拉取 Python 3.12 工具链与依赖。

#### 1. 源码直接运行

```powershell
cd host
Copy-Item config.example.toml config.toml
# 可先编辑 config.toml，也可直接启动后在 Dear ImGui Settings 界面可视化修改
.\scripts\run_windows.ps1
```

无头模式启动（不弹出 Dear ImGui 窗口）：

```powershell
.\scripts\run_windows.ps1 -Headless
# 或指定自定义配置文件：
.\scripts\run_windows.ps1 -Config .\my_config.toml -Headless
```

#### 2. 本地打包独立 Windows `.exe`

```powershell
cd host
.\scripts\build_windows.ps1
# 默认目录版输出：host\dist\Unity-Blender-MCP\Unity-Blender-MCP.exe
# 同时会自动拷贝 config.example.toml 到输出目录
```

如需打包为单文件可执行程序，可附加 `-OneFile` 参数：

```powershell
.\scripts\build_windows.ps1 -OneFile
# 单文件输出：host\dist\Unity-Blender-MCP.exe
```

---

## 公网穿透双模式配置

本地宿主端默认工作在 `[tunnel] mode = "local"` 模式（仅监听 `http://127.0.0.1:8765/mcp`）。如需让云端或异地 AI Agent 远程访问，请在以下两种公网暴露模式中任选其一（**切勿直接把宿主 `server.host` 裸露在公网**，始终保持 `host = "127.0.0.1"`）：

### 方案 A：Cloudflare Tunnel（零 VPS 成本，开箱即用）

1. 在 Windows 上安装 `cloudflared.exe`：
   ```powershell
   winget install Cloudflare.cloudflared
   ```
2. 打开 Dear ImGui 的 **配置与白名单 Settings → 内网穿透配置**，将 **穿透模式** 选为 `cloudflare`（或在 `config.toml` 中配置）：
   - **临时 Quick Tunnel（无需 Cloudflare 账号）**：保持 **Named Tunnel Token** 为空，点击 **保存并应用到 config.toml**，宿主端将自动拉起 `cloudflared tunnel --no-autoupdate --url http://127.0.0.1:8765` 并解析出临时公网入口 `https://<随机子域>.trycloudflare.com/mcp`。
   - **固定域名 Named Tunnel**：在 Cloudflare Zero Trust 控制台创建 Tunnel 并将公网域名（如 `mcp.example.com`）指向 `http://127.0.0.1:8765`，将生成的 Token 填入 `token`，并填写 `public_url = "https://mcp.example.com/mcp"` 以便 UI 一键复制。
3. 回到顶栏，点击 **复制公网 MCP URL** 与 **复制 Token** 填入远程 MCP Client 即可。

`config.toml` 对应片段示例：

```toml
[tunnel]
mode = "cloudflare"

[tunnel.cloudflare]
executable = "cloudflared"
token = ""            # 留空使用临时 Quick Tunnel；填入 Token 使用固定 Named Tunnel
public_url = ""       # 使用 Named Tunnel 时可填写 "https://mcp.example.com/mcp"
```

### 方案 B：自建 Go Relay 中继服务器（一键命令行部署 + 12MB 超低内存 + 独立端口原生 HTTPS）

适合拥有 Linux VPS（1C512M/1G 内存即可）、追求稳定低延迟、可自定义速率限制或多台 Windows 工作站接入的场景。**VPS 无需 clone 仓库，无需装 Docker/Nginx/Caddy，也不与现有 443 服务冲突**：

```bash
# 推荐（1G VPS / 443 已被占用）：纯静态 Go 二进制 + 内置 Let's Encrypt 自动 HTTPS（监听 :8443，约 15 MB 内存）
curl -fsSL https://raw.githubusercontent.com/cheese1QAQ/Unity-Blender-MCP/main/relay/scripts/deploy.sh \
  | sudo bash -s -- install --mode systemd --domain mcp.example.com --listen :8443

# 若 80 与 443 均被占用，复用已有 PEM 证书文件（支持续期热加载）
curl -fsSL https://raw.githubusercontent.com/cheese1QAQ/Unity-Blender-MCP/main/relay/scripts/deploy.sh \
  | sudo bash -s -- install --mode systemd --domain mcp.example.com --listen :8443 \
    --tls cert --tls-cert /etc/ssl/fullchain.pem --tls-key /etc/ssl/privkey.pem

# Docker + Caddy 自动 HTTPS（适合内存 ≥ 2G 且 443 空闲的新 VPS）
curl -fsSL https://raw.githubusercontent.com/cheese1QAQ/Unity-Blender-MCP/main/relay/scripts/deploy.sh \
  | sudo bash -s -- install --mode docker --domain mcp.example.com
```

脚本会自动生成随机密钥、完成 `/healthz` 验活并直接打印可粘贴的 Windows `config.toml` 配置段；后续可通过 `sudo ubmcp-relay status | logs | update | rotate-tokens | uninstall` 运维（详细步骤与 Nginx 反代示例见 [relay/DEPLOY.md](relay/DEPLOY.md)）。

1. 将脚本输出的 `[tunnel.relay]` 配置填入 Windows 宿主端 `config.toml`（或在 Dear ImGui **Settings → 内网穿透配置** 中选择 `relay`）：

```toml
[server]
host = "127.0.0.1"
port = 8765
# 建议与 Relay 服务器的 RELAY_CLIENT_TOKEN 保持一致（或将 Relay 端 RELAY_CLIENT_TOKEN 留空，仅由宿主端校验）
bearer_token = "<你的高强度 Bearer Token>"

[tunnel]
mode = "relay"

[tunnel.relay]
ws_url = "wss://mcp.example.com/ws/host"
public_url = "https://mcp.example.com/mcp"
host_token = "<与 Relay 端 RELAY_HOST_TOKEN 一致>"
host_id = "win-workstation-01"
heartbeat_sec = 15.0
```

3. 保存应用后，查看 Dear ImGui **总览 (Overview)** 的连接状态变为 `CONNECTED` 且出现实时 RTT 数值，或访问 `https://mcp.example.com/healthz` 确认 `"host_online": true`。

> 反向隧道底层多路复用协议、心跳与 256 KiB 分片规范详见 [docs/protocol.md](docs/protocol.md)。

---

## 远程 MCP Client 接入示例

支持所有兼容 MCP Streamable HTTP 协议的客户端，配置示例如下：

```json
{
  "mcpServers": {
    "unity-blender-mcp": {
      "url": "https://mcp.example.com/mcp",
      "headers": {
        "Authorization": "Bearer <YOUR_BEARER_TOKEN>"
      }
    }
  }
}
```

- **单机本机直连**（`mode = "local"`）时，将 `url` 改为 `http://127.0.0.1:8765/mcp`。
- **多台 Windows 工作站共用同一 Relay** 时，可在 `headers` 中额外增加 `"X-Host-Id": "win-workstation-01"` 指定路由目标。
- 全部 19 个核心工具与 3 个可选 `blender_live_*` 工具的参数、默认值及实战用法，请参阅 [docs/tool_schemas.md](docs/tool_schemas.md)。

---

## 本地测试与 GitHub Actions CI / Release

### 本地运行测试套件

```bash
# （可选）构建本地 Relay Docker 镜像，用于执行 M4 端到端反向隧道集成测试
docker build -t unity-blender-mcp-relay:local ./relay

# 运行完整 pytest 测试集（M1 核心安全/配置 + M2 引擎/MCP 工具 + M4 Docker Relay E2E）
cd host
uv run --python 3.12 pytest -v
```

### GitHub Actions 自动化流程

- **持续集成（[.github/workflows/ci.yml](.github/workflows/ci.yml)）**
  每次向 `main` 分支推送或提交 Pull Request（以及手动 `workflow_dispatch`）时自动运行三个并行任务：
  1. `test-relay-go`：在 Ubuntu 上执行 Go 1.23 `go mod tidy`、`go vet ./...`、静态编译 `linux/amd64` 二进制并验证 Relay Docker 镜像构建。
  2. `test-host-linux`：构建本地 Relay 镜像后，在 Python 3.12 环境下运行完整 `pytest -v`（包含真实容器的 WSS 反向隧道端到端测试）。
  3. `test-and-build-windows`：在 `windows-latest` 上运行 Windows pytest，执行 `.\host\scripts\build_windows.ps1` 打包 `Unity-Blender-MCP.exe`，启动 `--headless` 进程验证 `/healthz` 冒烟测试，并上传保留 14 天的 `Unity-Blender-MCP-windows-x64.zip` 构建产物。

- **自动构建与发布 Release（[.github/workflows/release.yml](.github/workflows/release.yml)）**
  推送 `v*` 格式标签（例如 `git tag v0.1.0 && git push origin v0.1.0`）或在 Actions 页面手动输入 `tag` 触发工作流后，将自动执行：
  1. 在 Windows runner 上编译、冒烟测试并打包 **`Unity-Blender-MCP-windows-x64.zip`**。
  2. 在 Ubuntu runner 上静态交叉编译 Go Relay，生成 **`unity-blender-mcp-relay-linux-amd64.tar.gz`** 与 **`unity-blender-mcp-relay-linux-arm64.tar.gz`**（压缩包内已附带 `relay` 二进制、`.env.example`、`Caddyfile`、`docker-compose.yml`、`Dockerfile`、`systemd/` 服务单元与 `DEPLOY.md`）。
  3. 自动生成校验文件 **`SHA256SUMS.txt`** 并创建带自动变更日志的 GitHub Release。
