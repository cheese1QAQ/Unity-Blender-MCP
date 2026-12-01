# 自建公网 Go Relay 中继服务器部署指南（`relay/`）

本指南介绍如何在任意具备公网 IP 的 Linux VPS（1 核 512 MB 内存即可稳定运行）上部署 `Unity-Blender-MCP` 的轻量 Go 中继服务器。**无需克隆整个仓库，也无需在 VPS 上安装 Go 或 Python**，推荐使用一键命令行脚本直接完成安装与后续运维。

> 反向隧道底层多路复用帧协议与心跳过期机制，请查阅 [docs/protocol.md](../docs/protocol.md)。

---

## 极速一键命令行部署（最推荐，全中文交互式向导）

**不需要记任何参数！** 脚本会自动通过 `/dev/tty` 开启全中文对话向导，依次引导填写（或回车采用默认值）：部署模式、域名、TLS 模式（内置自动签发 / 已有证书 / 明文）、监听端口、Host/Client Token、限流/体积上限/心跳/超时及内存限制，确认清单后再执行安装：

```bash
curl -fsSL https://raw.githubusercontent.com/cheese1QAQ/Unity-Blender-MCP/main/relay/scripts/deploy.sh | sudo bash
```

> **Cloudflare 小黄云（Proxy）说明**：
> - **默认推荐关闭小黄云（灰云 / DNS Only）**：配合 `autocert` 模式可稳定自动签发/续签 Let's Encrypt 证书，直连延迟更低、不受 Cloudflare 免费版 100s 请求超时限制，且任意端口均可用。
> - **如需开启小黄云隐藏 VPS 真实 IP**：监听端口须选 Cloudflare 支持的 HTTPS 端口之一（默认 `:8443` 即可，或 `2053 / 2083 / 2087 / 2096`），TLS 模式选 `cert` 并填入 Cloudflare 免费的 **15 年 Origin 源服务器证书**，Cloudflare SSL/TLS 加密模式选 **Full (Strict)**（且无需占用 VPS 80 端口）。

### 日常运维与随时交互式修改配置（安装后自动注册 `ubmcp-relay`）

```bash
sudo ubmcp-relay                # 打开交互式中文管理菜单
sudo ubmcp-relay config         # 交互式修改任意配置（域名/端口/证书/Token/限流/内存上限）并自动重启生效
sudo ubmcp-relay show-config    # 重新打印可直接粘贴到 Windows 端的 config.toml 配置段
sudo ubmcp-relay status         # 查看运行状态与 /healthz
sudo ubmcp-relay logs           # 实时日志
sudo ubmcp-relay update         # 平滑升级到最新版本（保留所有现有配置与 Token）
sudo ubmcp-relay rotate-tokens  # 一键轮换 Host & Client Token
sudo ubmcp-relay uninstall      # 彻底卸载
```

### 非交互静默模式（适合自动化脚本，加 `--yes`）

- **1G 内存 VPS / 443 已被占用（零 Docker / 零 Nginx / 零 Caddy，内置 HTTPS 监听 `:8443`，约 15 MB 内存）**：
  ```bash
  curl -fsSL https://raw.githubusercontent.com/cheese1QAQ/Unity-Blender-MCP/main/relay/scripts/deploy.sh \
    | sudo bash -s -- install --yes --mode systemd --domain mcp.example.com --listen :8443
  ```
- **复用已有 PEM 证书 / Cloudflare 15 年源证书（不占 80 也不占 443，支持续期热加载）**：
  ```bash
  curl -fsSL https://raw.githubusercontent.com/cheese1QAQ/Unity-Blender-MCP/main/relay/scripts/deploy.sh \
    | sudo bash -s -- install --yes --mode systemd --domain mcp.example.com --listen :8443 \
      --tls cert --tls-cert /etc/ssl/fullchain.pem --tls-key /etc/ssl/privkey.pem
  ```
- **Docker + Caddy 自动 HTTPS（适合内存 ≥ 2G 且 443 空闲的 VPS）**：
  ```bash
  curl -fsSL https://raw.githubusercontent.com/cheese1QAQ/Unity-Blender-MCP/main/relay/scripts/deploy.sh \
    | sudo bash -s -- install --yes --mode docker --domain mcp.example.com
  ```

---

## 0. 前置准备与环境变量说明

### 前置条件

1. 一台公网 Linux VPS（`amd64` 或 `arm64` 均可）。
2. 一个已配置 DNS `A`（或 `AAAA`）记录指向该 VPS 公网 IP 的域名，例如 `mcp.example.com`。
3. 防火墙 / 云安全组放行 **TCP `80` 与 `443`** 端口（Caddy 自动签发 Let's Encrypt 证书需要 80 与 443）。

### 环境变量完整说明（`.env.example`）

| 环境变量 | 默认值 | 必填 | 说明 |
|---|---|---|---|
| `RELAY_DOMAIN` | `mcp.example.com` | 方案一必填 | 公网域名，供 Caddy 自动申请 TLS 证书 |
| `RELAY_LISTEN_ADDR` | `:8080` | 否 | Relay 监听地址；若在宿主机配合本机 Nginx 使用，建议设为 `127.0.0.1:8080` |
| `RELAY_HOST_TOKEN` | *(空)* | **必填** | Windows 宿主端出站 WSS 握手密钥（对应请求头 `X-Host-Token`），为空时服务拒绝启动 |
| `RELAY_CLIENT_TOKEN` | *(空)* | 推荐填写 | 公网 `/mcp` 边缘鉴权 Bearer Token。**强烈建议与 Windows 宿主端 `host/config.toml` 中的 `[server].bearer_token` 保持一致**（单 Token 体验）；若留空，则边缘不校验，由 Windows 宿主端单独校验 |
| `RELAY_DEFAULT_HOST_ID` | *(空)* | 否 | 多台工作站在线且客户端未指定 `X-Host-Id` 时的默认目标主机（如 `win-workstation-01`） |
| `RELAY_MAX_BODY_BYTES` | `20971520` | 否 | 单次 HTTP 请求体上限（字节），默认 `20 MiB` |
| `RELAY_RATE_LIMIT_RPS` | `20` | 否 | 单 IP 每秒令牌桶速率上限 |
| `RELAY_RATE_LIMIT_BURST` | `40` | 否 | 单 IP 突发令牌桶容量 |
| `RELAY_HEARTBEAT_SEC` | `15` | 否 | Relay 向 Host 发送应用层 `ping` 的周期（秒）；读超时自动设为 `3 × heartbeat`（默认 45s） |
| `RELAY_REQUEST_TIMEOUT_SEC` | `300` | 否 | 单次 `/mcp` 隧道转发请求的总超时时间（秒） |

---

## 方案一：Docker Compose + Caddy 自动 HTTPS（推荐）

`relay/docker-compose.yml` 已编排 `relay` 容器与 `caddy:2-alpine` 反向代理容器，内置 `Caddyfile` 已配置 `flush_interval -1` 以确保 MCP Streamable HTTP 的 SSE 事件流零缓冲实时推送。

### 步骤 1：准备配置并生成强随机 Token

```bash
cd relay
cp .env.example .env

# 生成两个高强度随机 Token（兼容所有 Linux 发行版）：
openssl rand -base64 32 | tr '+/' '-_' | tr -d '='   # 填入 RELAY_HOST_TOKEN
openssl rand -base64 32 | tr '+/' '-_' | tr -d '='   # 填入 RELAY_CLIENT_TOKEN（与宿主 bearer_token 一致）
# 也可使用: python3 -c "import secrets; print(secrets.token_urlsafe(32))"

nano .env
chmod 600 .env
```

确认 `.env` 中已将 `RELAY_DOMAIN` 改为你的实际域名（如 `mcp.example.com`），并替换掉示例 Token。

### 步骤 2：启动服务（本地构建 或 拉取 GHCR 镜像）

#### 方式 1A：本地直接构建并启动（默认）

仓库自带多阶段 `Dockerfile`（Go 1.23 Alpine 编译 + 极简 Alpine 3.21 运行时，最终镜像仅约十余 MB）：

```bash
docker compose up -d --build
```

#### 方式 1B：使用已推送的 GHCR 镜像（适合小内存 VPS 免编译）

若你已在自己的 GitHub 仓库或镜像仓库构建并推送了 GHCR 镜像（例如 `ghcr.io/<your-org>/unity-blender-mcp-relay:latest`），可将 `docker-compose.yml` 中 `relay` 服务的 `build:` 段替换为 `image:`：

```yaml
services:
  relay:
    image: ghcr.io/<your-org>/unity-blender-mcp-relay:latest
    container_name: unity-blender-mcp-relay
    restart: unless-stopped
    env_file:
      - .env
    expose:
      - "8080"
```

若镜像为私有仓库，先执行 `docker login ghcr.io`，然后拉取并启动：

```bash
docker compose pull
docker compose up -d
```

> 提示：若希望免去在低配 VPS 上安装 Docker 或编译源码，也可直接使用下方**方案二**，从 GitHub Releases 下载预编译静态二进制包（`linux/amd64` 或 `linux/arm64`）秒级运行。

### 步骤 3：验证 HTTPS 与健康探针

等待数秒待 Caddy 完成 Let's Encrypt 证书自动签发后，执行：

```bash
curl -s https://mcp.example.com/healthz
# 预期输出（Windows 宿主尚未连入时）：
# {"connected_hosts":0,"host_online":false,"ok":true}
```

---

## 方案二：独立 Go 二进制 + `systemd` + Nginx / Caddy 反向代理

适用于 VPS 上已经部署了 Nginx / Caddy 托管其他网站，或希望直接以原生 Linux 守护进程运行的场景。

### 步骤 1：获取 `relay` 静态二进制

#### 方式 2A：直接下载 GitHub Releases 预编译包（推荐）

每次仓库推送 `v*` 标签都会自动发布 `amd64` 与 `arm64` 两个架构的静态发行包（内含 `relay` 可执行文件、`.env.example`、`Caddyfile`、`docker-compose.yml`、`Dockerfile`、`systemd/` 单元文件）：

```bash
sudo mkdir -p /opt/unity-blender-mcp-relay
# 根据 VPS 架构选择 amd64 或 arm64，替换 <VERSION> 与 <OWNER>：
curl -fsSL https://github.com/<OWNER>/Unity-Blender-MCP/releases/download/<VERSION>/unity-blender-mcp-relay-linux-amd64.tar.gz \
  | sudo tar -xz -C /opt/unity-blender-mcp-relay
sudo chmod +x /opt/unity-blender-mcp-relay/relay
```

#### 方式 2B：从源码自行编译（需 Go 1.23+）

```bash
sudo mkdir -p /opt/unity-blender-mcp-relay
cd relay
CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /tmp/relay ./cmd/relay
sudo mv /tmp/relay /opt/unity-blender-mcp-relay/relay
sudo cp .env.example /opt/unity-blender-mcp-relay/.env
sudo cp systemd/unity-blender-mcp-relay.service /etc/systemd/system/
```

### 步骤 2：配置低权限用户与 `systemd` 服务

```bash
# 如从 Release 包解压，复制配置模板与 systemd 单元文件：
sudo cp -n /opt/unity-blender-mcp-relay/.env.example /opt/unity-blender-mcp-relay/.env
sudo cp /opt/unity-blender-mcp-relay/systemd/unity-blender-mcp-relay.service /etc/systemd/system/

# 编辑 .env（建议将 RELAY_LISTEN_ADDR 设为 127.0.0.1:8080 仅允许本机反代访问）
sudo nano /opt/unity-blender-mcp-relay/.env

# 创建无登录权限的专用系统用户并设置最小权限
sudo useradd --system --no-create-home --shell /usr/sbin/nologin relay || true
sudo chown -R relay:relay /opt/unity-blender-mcp-relay
sudo chmod 600 /opt/unity-blender-mcp-relay/.env

# 启动并设置开机自启
sudo systemctl daemon-reload
sudo systemctl enable --now unity-blender-mcp-relay
sudo systemctl status unity-blender-mcp-relay --no-pager
```

验证本机监听正常：

```bash
curl -s http://127.0.0.1:8080/healthz
# 预期：{"connected_hosts":0,"host_online":false,"ok":true}
```

### 步骤 3：Nginx 反向代理配置（关键注意事项）

如果前端使用 Nginx（配合 Certbot/acme.sh 提供 HTTPS），**必须特别注意以下三项配置**：

1. **`/ws/host` 路由**：开启 HTTP/1.1 WebSocket 协议升级（`Upgrade` / `Connection "upgrade"`）并将读写超时调大（如 `3600s`），避免空闲连接被 Nginx 默认 60 秒踢断。
2. **`/mcp` 路由**：**务必关闭响应缓冲（`proxy_buffering off;`）**，否则 MCP Streamable HTTP 的 SSE（`text/event-stream`）流式事件会被 Nginx 攒满缓冲才下发，导致远程 Agent 长时间假死超时。
3. **`client_max_body_size`**：至少设为 `25m`（略大于 `RELAY_MAX_BODY_BYTES` 默认的 `20 MiB`），避免大型脚本或文件写入请求被 Nginx 提前拦截返回 `413`。

参考 Nginx 站点配置（`/etc/nginx/sites-available/mcp.example.com.conf`）：

```nginx
server {
    listen 443 ssl http2;
    server_name mcp.example.com;

    ssl_certificate     /etc/letsencrypt/live/mcp.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/mcp.example.com/privkey.pem;

    # 需略大于 RELAY_MAX_BODY_BYTES（默认 20 MiB）
    client_max_body_size 25m;

    # 1. Windows 宿主端出站反向 WSS 隧道
    location = /ws/host {
        proxy_pass http://127.0.0.1:8080;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;

        proxy_read_timeout 3600s;
        proxy_send_timeout 3600s;
        proxy_buffering off;
    }

    # 2. 远程 MCP Streamable HTTP（SSE 必须禁用缓冲）
    location /mcp {
        proxy_pass http://127.0.0.1:8080;
        proxy_http_version 1.1;
        proxy_set_header Connection "";
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;

        proxy_buffering off;
        proxy_cache off;
        chunked_transfer_encoding on;
        proxy_read_timeout 300s;
        proxy_send_timeout 300s;
    }

    # 3. 健康检查端点
    location = /healthz {
        proxy_pass http://127.0.0.1:8080;
        proxy_set_header Host $host;
    }
}
```

重载 Nginx：

```bash
sudo nginx -t && sudo systemctl reload nginx
```

> 若使用宿主机已有 Caddy，则直接参考内置 `relay/Caddyfile`，核心是在 `reverse_proxy 127.0.0.1:8080` 块中保留 **`flush_interval -1`**。

---

## Windows 宿主端对应配置

完成公网 Relay 部署后，在运行 Unity 与 Blender 的内网 Windows 工作站上进行对接：

### 方式 A：直接编辑 `host/config.toml`

```toml
[server]
host = "127.0.0.1"
port = 8765
# 建议与 Relay 的 RELAY_CLIENT_TOKEN 完全一致
bearer_token = "<与 RELAY_CLIENT_TOKEN 相同>"

[tunnel]
mode = "relay"

[tunnel.relay]
ws_url = "wss://mcp.example.com/ws/host"
public_url = "https://mcp.example.com/mcp"
host_token = "<与 RELAY_HOST_TOKEN 相同>"
host_id = "win-workstation-01"
heartbeat_sec = 15.0
```

### 方式 B：在 Dear ImGui 监控面板可视化配置

1. 打开 **配置与白名单 Settings → 内网穿透配置 (Cloudflare Tunnel / Self-Hosted Relay)**。
2. 将 **穿透模式** 切换为 `relay`，依次填写：
   - **Relay WSS URL**：`wss://mcp.example.com/ws/host`
   - **公网 MCP URL**：`https://mcp.example.com/mcp`
   - **X-Host-Token**：粘贴 `RELAY_HOST_TOKEN`
   - **X-Host-Id**：例如 `win-workstation-01`
3. 点击顶部 **保存并应用到 config.toml**，回到 **总览 (Overview)** 标签页点击 **重连 / 重启隧道**（若未自动重连）。
4. 确认连接状态变为绿色 `CONNECTED` 且出现实时 `RTT` 延迟数值。

### 端到端验证

再次探测公网 `/healthz`：

```bash
curl -s https://mcp.example.com/healthz
# 预期输出：
# {"connected_hosts":1,"host_online":true,"ok":true}
```

此时即可在远程 AI Agent 中配置 `https://mcp.example.com/mcp` 与 `Authorization: Bearer <CLIENT_TOKEN>` 开始远程操控。

---

## 常用运维、健康检查与排障命令

### 1. 查看日志与服务状态

```bash
# Docker Compose 部署
cd relay
docker compose ps
docker compose logs -f --tail=100 relay
docker compose logs -f --tail=100 caddy

# systemd 部署
sudo systemctl status unity-blender-mcp-relay --no-pager
sudo journalctl -u unity-blender-mcp-relay -f -n 100
```

### 2. 端到端 MCP 鉴权与转发自检

```bash
# 1) 检查无 Token 时应被正确拒绝（预期 HTTP 401）
curl -i -X POST https://mcp.example.com/mcp \
  -H "Content-Type: application/json" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}'

# 2) 携带正确 Bearer Token 测试初始化握手（预期返回 200 及 MCP serverInfo）
curl -i -N -X POST https://mcp.example.com/mcp \
  -H "Authorization: Bearer <YOUR_CLIENT_TOKEN>" \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"probe","version":"1.0"}}}'
```

### 3. 常见故障排查速查表

| 现象 / 状态码 | 常见原因 | 排查与修复方法 |
|---|---|---|
| `/healthz` 显示 `"host_online": false`，调用 `/mcp` 返回 `503` | Windows 宿主未连上 Relay，或 `X-Host-Id` 指定了离线机器 | 检查 Dear ImGui 总览页的 `错误` 提示；核对 `ws_url` 是否为 `wss://.../ws/host`、网络能否连通 443 端口 |
| 宿主日志报 `401` 拒绝握手 | `host_token` 与服务端 `RELAY_HOST_TOKEN` 不一致 | 核对 `host/config.toml` `[tunnel.relay].host_token` 与 VPS `.env` 中的 `RELAY_HOST_TOKEN`，修改后重启对应端 |
| 远程 MCP Client 报 `401 Unauthorized` | Bearer Token 不一致 | 检查客户端 `Authorization: Bearer ...`、Relay 的 `RELAY_CLIENT_TOKEN` 与宿主端 `[server].bearer_token` 三者是否一致（或将 `RELAY_CLIENT_TOKEN` 留空仅由宿主校验） |
| `/mcp` 返回 `503 Host is currently paused` | 本地操作员在 Dear ImGui 点击了 **暂停接收 (Pause)** | 在监控面板顶栏点击 **恢复接收 (Resume)** |
| MCP 调用一直卡住无响应，直到超时 | Nginx 反代未关闭缓冲，拦截了 SSE 流 | 确认 Nginx `/mcp` 块配置了 `proxy_buffering off;` 并 `nginx -s reload`；Caddy 需保留 `flush_interval -1` |
| 隧道每隔约 60 秒断线重连一次 | Nginx 对 `/ws/host` 的 `proxy_read_timeout` 过短 | 将 Nginx `/ws/host` 的 `proxy_read_timeout` 调大至 `3600s`（且确保心跳 `15s` 正常收发） |
| 传大文件或高分图时返回 `413` | 超过请求体大小限制 | 同步调大 Nginx `client_max_body_size`、Relay `RELAY_MAX_BODY_BYTES` 及宿主 `[server].max_request_bytes` |
| Caddy 无法签发 HTTPS 证书 | 80/443 未放行或域名未生效 | 执行 `dig +short mcp.example.com` 确认指向 VPS 公网 IP；检查云安全组与 `ufw`/`firewalld` 已放行 80 与 443 |
