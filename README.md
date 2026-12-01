# Unity-Blender-MCP

**Remote 3D World-Building MCP Server for Windows (Dear ImGui Live Monitor + Controlled MCP Engine + Cloudflare Tunnel / Self-Hosted Go Relay).**

Built from real-world VRChat / Unity / Blender large-world production workflows, `Unity-Blender-MCP` exposes a **safe, observable, disconnect-resilient, visually closed-loop** MCP Streamable HTTP endpoint from an intranet Windows workstation running Unity Editor and Blender.

---

## Architecture

```mermaid
flowchart LR
    Agent["Remote AI Agent (MCP Client)"]

    subgraph Entry["Public Entry (Choose One)"]
        CF["Option A: Cloudflare Tunnel (cloudflared)"]
        Relay["Option B: Self-Hosted Go Relay (Docker + Caddy TLS)"]
    end

    subgraph WinHost["Intranet Windows Host (host/)"]
        UI["Dear ImGui Live Monitor (60 FPS Main Thread)"]
        Tunnel["Outbound WSS Client / cloudflared / Local HTTP"]
        Core["MCP Streamable HTTP + Bearer Auth + Audit Log"]

        subgraph Modules["5 Controlled Execution Engines"]
            FS["Scoped FS (7 tools, @alias roots, .meta cleanup)"]
            Vision["Vision Engine (Pillow resize/crop -> ImageContent)"]
            CLI["Headless Compute (Blender CLI Semaphore + Python)"]
            UnityBr["Unity Orchestrator (FIFO Mutex + Reload Recovery + Editor.log)"]
            Jobs["Async Job Manager (Disk Logs + Timeout + Tree Kill)"]
        end
    end

    Agent -->|"HTTPS Streamable HTTP + Bearer"| CF
    Agent -->|"HTTPS Streamable HTTP + Bearer"| Relay
    CF -->|"Local HTTP"| Tunnel
    Tunnel -.->|"Outbound WSS Reverse Tunnel"| Relay
    Tunnel <--> Core
    UI <-->|"Thread-Safe Snapshot & Controls"| Core
    Core --> Modules
```

---

## Key Features & Production Safeguards

1. **Blender Headless Anti-Hang**: `blender_run_script` enforces `--background`, `--factory-startup` (default), `--python-exit-code 1`, `stdin=DEVNULL`, bounded concurrency semaphore, and process-tree timeout kills.
2. **Unity Main-Thread Freeze & Domain Reload Resilience**: All Unity operations serialize through a global FIFO mutex; `unity_refresh` and `unity_run_menu(async_job=True)` automatically recover via `wait_unity_ready` polling after 30s freezes or Domain Reload disconnects.
3. **Lossless `Editor.log` Incremental Tailing**: `unity_read_editor_log` reads `%LOCALAPPDATA%\Unity\Editor\Editor.log` directly with regex filters and `since_marker` offsets—never losing compiler errors or bake metrics when Domain Reload wipes Unity Console.
4. **Dirty Scene Guard**: `unity_run_menu(save_before=True)` saves active scenes before destructive `[MenuItem]` rebuilds and reports live `isDirty` status.
5. **Multimodal Visual Inspection Loop**: `image_inspect` reads rendered screenshots (recommended in Unity `Temp/`, never `Assets/`), supports full-resolution `crop_rect=[x,y,w,h]` detail zoom and `max_dim=1600` downscaling, and returns native MCP `ImageContent`.
6. **Dear ImGui 60 FPS Operator Dashboard**: Live status header with one-click **Pause**, **Read-Only**, **Kill All**, **Copy Public MCP URL**, **Rotate Bearer Token**, ImPlot RTT/Job telemetry, Unity mutex queue view, Blender pool progress bar, live Job log tailer, Audit Log inspector, and visual Whitelist/Settings editor persisted to `config.toml`.

---

## Repository Layout

```text
Unity-Blender-MCP/
├── host/                       # Windows Local Host (Python 3.12 + imgui-bundle + MCP SDK)
│   ├── src/unity_blender_mcp/
│   │   ├── main.py             # CLI & Dear ImGui entrypoint (--headless supported)
│   │   ├── runtime.py          # Background asyncio engine thread + UI command bridge
│   │   ├── config.py           # TOML config models & atomic live persistence
│   │   ├── security.py         # realpath PathSandbox, @alias roots, Bearer/Pause/Read-Only
│   │   ├── state.py            # Lock-protected snapshot state for 60 FPS UI
│   │   ├── mcp_server.py       # Streamable HTTP ASGI app + 19 core (+3 live) tools
│   │   ├── jobs.py             # Async JobManager with disk logs & psutil tree kill
│   │   ├── tunnel_client.py    # Outbound WSS reverse-tunnel client (heartbeat + backoff)
│   │   ├── cloudflared.py      # Managed cloudflared.exe Quick & Named Tunnel runner
│   │   ├── tunnel_manager.py   # Unified local/cloudflare/relay mode controller
│   │   ├── tools/              # fs_tools, vision_tools, compute_tools, unity_tools, blender_live
│   │   └── ui/monitor_app.py   # Dear ImGui + ImPlot 60 FPS live monitoring app
│   ├── config.example.toml
│   ├── pyproject.toml
│   ├── scripts/build_windows.ps1
│   ├── scripts/run_windows.ps1
│   └── tests/
├── relay/                      # Public Self-Hosted Go 1.23 Relay Server
│   ├── cmd/relay/main.go
│   ├── internal/               # config, protocol, ratelimit, tunnel hub, httpproxy
│   ├── Dockerfile
│   ├── docker-compose.yml
│   ├── Caddyfile
│   ├── .env.example
│   ├── systemd/unity-blender-mcp-relay.service
│   └── DEPLOY.md
└── docs/
    ├── protocol.md             # Relay <-> Host WSS reverse-tunnel protocol spec
    └── tool_schemas.md         # Full 19 core (+3 optional) MCP tool reference
```

---

## Quickstart (Windows Host)

### 1. Run from Source (Recommended for Development)

```powershell
cd host
Copy-Item config.example.toml config.toml
# Edit config.toml (or launch first and edit visually in Dear ImGui Settings tab)
.\scripts\run_windows.ps1
```

Headless mode (no GUI window, useful for CI/SSH):

```powershell
.\scripts\run_windows.ps1 -Headless
```

### 2. Build Standalone Windows `.exe`

```powershell
cd host
.\scripts\build_windows.ps1
# Output: host\dist\Unity-Blender-MCP\Unity-Blender-MCP.exe
```

Use `.\scripts\build_windows.ps1 -OneFile` to produce a single-file executable.

---

## Public Exposure Options

### Option A: Cloudflare Tunnel (Zero VPS Cost)
1. Install `cloudflared.exe` (`winget install Cloudflare.cloudflared`).
2. In Dear ImGui **Settings → 内网穿透配置**, select `cloudflare`:
   - Leave **Named Tunnel Token** blank for an instant temporary `https://*.trycloudflare.com/mcp` Quick Tunnel, or paste your Named Tunnel token for a fixed domain.
3. Click **保存并应用**, then click **复制公网 MCP URL** and **复制 Token** from the top bar.

### Option B: Self-Hosted Go Relay Server (`relay/`)
See [relay/DEPLOY.md](relay/DEPLOY.md) for the complete Docker Compose + Caddy (automatic Let's Encrypt HTTPS) and `systemd` deployment guides, and [docs/protocol.md](docs/protocol.md) for the multiplexed WSS protocol.

---

## Remote MCP Client Configuration Example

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

See [docs/tool_schemas.md](docs/tool_schemas.md) for all 19 core tools and 3 optional `blender_live_*` passthrough tools.

---

## Running Tests

```bash
# Build local relay image for full E2E tunnel test (optional)
docker build -t unity-blender-mcp-relay:local ./relay

# Run full pytest suite (M1 core + M2 engine/MCP + M4 Docker Relay E2E)
cd host
uv run --python 3.12 pytest -v
```
