# Unity-Blender-MCP Relay ↔ Host 反向隧道协议规范

本文档定义公网 Go 中继服务器（`relay/`）与内网 Windows 宿主端（`host/`）之间的出站 WebSocket 反向隧道多路复用协议，确保二者在无内网端口映射的前提下可靠传输标准 MCP Streamable HTTP 流量（含大体积图片载荷与实时 SSE 事件流）。

---

## 1. 协议概述

- **连接方向**：由内网 Windows 宿主端（`host/src/unity_blender_mcp/tunnel_client.py`）主动向公网 Go Relay（`relay/internal/tunnel/hub.go`）发起单条持久化出站 `WSS`（WebSocket over TLS）连接。
- **并发多路复用**：所有到达 Relay 公网端点 `/mcp`（含 `/mcp/`）的远程 HTTP 请求（`POST` / `GET` / `DELETE`）由 Relay 分配全局唯一的 `req_id`（12 字节随机值，编码为 24 位小写十六进制字符串），封装为多路复用 JSON 帧在同一条 WSS 连接上并发转发。
- **双向流式解耦**：请求体与响应体均以分片帧流式传输，不会阻塞同连接上的其他并发请求或心跳探测。

```mermaid
sequenceDiagram
    participant Client as 远程 MCP Client
    participant Relay as 公网 Go Relay
    participant Host as 内网 Windows Host
    participant LocalMCP as 本地 MCP ASGI (127.0.0.1:8765)

    Host->>Relay: WSS 握手 /ws/host (X-Host-Token, X-Host-Id)
    Relay-->>Host: 101 Switching Protocols

    loop 每 15s 双向保活
        Host->>Relay: {"type":"ping","ts_ms":...}
        Relay-->>Host: {"type":"pong","ts_ms":...}
    end

    Client->>Relay: POST /mcp (Authorization: Bearer ...)
    Relay->>Host: req_start (req_id, method, path, query, headers)
    Relay->>Host: req_chunk (0..N 片，每片 <= 256 KiB Base64)
    Relay->>Host: req_end (req_id)
    Host->>LocalMCP: 转发本地 HTTP 请求 (httpx stream)
    LocalMCP-->>Host: 状态码 + 响应头 + 数据流 / SSE
    Host->>Relay: res_start (req_id, status, headers)
    Relay-->>Client: 立即写入状态码与响应头并 Flush
    loop 流式响应分片
        Host->>Relay: res_chunk (req_id, data_b64)
        Relay-->>Client: Base64 解码并立即 Flush
    end
    Host->>Relay: res_end (req_id)
```

---

## 2. 宿主端握手与连接管理

### 2.1 握手端点与鉴权请求头

- **WebSocket 端点**：`wss://<relay-domain>/ws/host`
- **必需 HTTP 请求头**：
  - `X-Host-Token`：宿主与中继之间的共享密钥。Relay 使用常量时间比对（`crypto/subtle.ConstantTimeCompare`）校验其是否与 `RELAY_HOST_TOKEN` 一致；校验失败返回 `401 Unauthorized`（若 Relay 未配置 `RELAY_HOST_TOKEN` 则拒绝启动或返回 `500`）。
  - `X-Host-Id`：Windows 工作站唯一标识（例如 `win-workstation-01`）。Host 端未填写时默认回退为 `"win-host"`，Relay 端收到空值时默认归为 `"default"`。
- **同 ID 平滑替换**：当具有相同 `X-Host-Id` 的新连接完成鉴权并建连时，Relay 的 `Hub` 会立即关闭旧连接的底层 WebSocket 并终止旧连接上残余的 pending 通道，随后将新连接注册为当前活跃隧道，避免网络闪断产生僵尸会话。

### 2.2 帧大小限制与底层超时参数

| 参数 | Windows Host 端 | Go Relay 端 | 说明 |
|---|---|---|---|
| 单帧最大字节数（Read Limit） | `8 MiB` (`8 * 1024 * 1024`) | `8 MiB` (`8 * 1024 * 1024`) | 远高于单分片 Base64 JSON 帧尺寸（约 341 KiB） |
| 建连/关闭超时 | `open_timeout=15s`，`close_timeout=5s` | 写单帧超时 `30s` | 防止网络黑洞导致协程永久挂起 |
| WebSocket 协议层 Ping | 禁用（`ping_interval=None`） | 不启用协议层 Ping | 统一使用应用层 JSON `ping`/`pong` 帧以精确计算 RTT |

### 2.3 15s 双向心跳、RTT 计算与指数退避重连

1. **双向应用层心跳**：
   - **Windows Host**：每 `heartbeat_sec` 秒（默认 `15.0s`，最小下限 `5.0s`）主动发送 `{"type":"ping","ts_ms":<当前毫秒时间戳>}`。
   - **Go Relay**：每 `RELAY_HEARTBEAT_SEC` 秒（默认 `15s`）亦独立向 Host 发送 `ping` 帧，并将 WebSocket 读超时刷新为 **`3 × heartbeat`（默认 `45s`）**；若连续 3 个心跳周期未收到任何帧，判定为死连接并主动断开清理。
   - 任意一方收到 `ping` 帧后，原样回显 `ts_ms` 并回复 `pong` 帧。
2. **RTT 延迟测算**：
   - Windows Host 收到 `pong` 后按 `RTT (ms) = max(0, now_ms - ts_ms)` 计算端到端往返延迟，写入线程安全状态快照，实时显示在 Dear ImGui 顶栏与 **ImPlot 实时遥测曲线**中。
3. **指数退避自动重连**：
   - 连接断开后，Host 立即取消所有在途本地转发任务、清理未完成请求缓冲并清空当前 RTT 显示。
   - 按 **`1s → 2s → 5s → 15s`** 序列递增等待后自动重连（超过 4 次失败后维持每 `15s` 重试一次）。
   - 一旦成功重新握手，退避阶梯重置回 `1s`，累计重连次数持续记录在监控面板中。

---

## 3. 多路复用 JSON 帧格式规范

所有控制消息与数据载荷均采用 UTF-8 编码的 WebSocket **TextMessage**（JSON 对象）。完整协议包含以下 **10 种帧类型**：

### 3.1 帧结构定义（Go `protocol.Frame`）

```json
{
  "type": "ping | pong | req_start | req_chunk | req_end | req_cancel | res_start | res_chunk | res_end | res_error",
  "req_id": "可选，24位十六进制请求ID",
  "method": "可选，HTTP 方法 (POST/GET/DELETE)",
  "path": "可选，请求路径 (/mcp)",
  "query": "可选，原始 URL 查询串",
  "headers": { "可选": "单值字符串映射" },
  "status": 200,
  "data_b64": "可选，标准 Base64 编码的二进制分片",
  "error": "可选，错误描述文本",
  "ts_ms": 1733033717000
}
```

### 3.2 全部 10 种帧语义一览表

| `type` | 传输方向 | 携带字段 | 语义说明 |
|---|---|---|---|
| `ping` | 双向 | `ts_ms` | 链路保活与 RTT 探测 |
| `pong` | 双向 | `ts_ms` | 响应 `ping`，原样回显对方发送的 `ts_ms` |
| `req_start` | Relay → Host | `req_id`, `method`, `path`, `query`, `headers` | 开启一条新的隧道 HTTP 请求，传递方法、路径、查询串与过滤后的请求头 |
| `req_chunk` | Relay → Host | `req_id`, `data_b64` | 携带请求体分片（`0..N` 帧），每片原始字节不超过 `256 KiB` |
| `req_end` | Relay → Host | `req_id` | 标识该 `req_id` 的请求体发送完毕，Host 立即向本地 MCP 服务发起转发 |
| `req_cancel` | Relay → Host | `req_id` | 远程客户端提前断开、请求体超限或超过 `RELAY_REQUEST_TIMEOUT_SEC` 时下发；Host 立即丢弃缓冲并取消对应 `asyncio.Task` |
| `res_start` | Host → Relay | `req_id`, `status`, `headers` | 返回本地 MCP 服务的 HTTP 状态码与过滤后的响应头；Relay 收到后立刻写出响应头并 Flush |
| `res_chunk` | Host → Relay | `req_id`, `data_b64` | 返回流式响应体分片；Relay Base64 解码后立即写入客户端响应流并 Flush |
| `res_end` | Host → Relay | `req_id` | 响应体流全部传输完成；若此前未收到 `res_start`，Relay 返回 `204 No Content` |
| `res_error` | Host → Relay | `req_id`, `status`, `error` | Host 无法连接或转发至本地 MCP 服务（默认 `status=502`）；若尚未写响应头，Relay 返回对应状态码的 JSON 错误 |

### 3.3 典型帧示例

```json
{"type":"ping","ts_ms":1733033717123}
{"type":"pong","ts_ms":1733033717123}
{"type":"req_start","req_id":"a1b2c3d4e5f60718293a4b5c","method":"POST","path":"/mcp","query":"","headers":{"Accept":"application/json, text/event-stream","Authorization":"Bearer ***","Content-Type":"application/json","X-Forwarded-For":"203.0.113.10"}}
{"type":"req_chunk","req_id":"a1b2c3d4e5f60718293a4b5c","data_b64":"eyJqc29ucnBjIjoiMi4wIi4uLn0="}
{"type":"req_end","req_id":"a1b2c3d4e5f60718293a4b5c"}
{"type":"res_start","req_id":"a1b2c3d4e5f60718293a4b5c","status":200,"headers":{"content-type":"text/event-stream","mcp-session-id":"..."}}
{"type":"res_chunk","req_id":"a1b2c3d4e5f60718293a4b5c","data_b64":"ZGF0YTogey4uLn0KCg=="}
{"type":"res_end","req_id":"a1b2c3d4e5f60718293a4b5c"}
```

---

## 4. 256 KiB Base64 分片与请求头处理

### 4.1 分片机制

- **分片尺寸**：双向统一采用 `256 KiB`（`262,144` 字节）作为原始二进制分片上限（Relay 端常量 `chunkBytes = 256 * 1024`，Host 端常量 `_CHUNK_SIZE = 256 * 1024`）。
- **编码方式**：标准 Base64（RFC 4648，ASCII 字符串），单片编码后约 `341 KiB`，加上 JSON 包装远小于 `8 MiB` WebSocket 单帧上限。
- **适用场景**：支持数 MB 级别的 `image_inspect` 高清截图回传与大型 C#/Python 文件写入，同时在 Relay 端通过 `http.MaxBytesReader` 严格限制单次请求体不超过 `RELAY_MAX_BODY_BYTES`（默认 `20 MiB`）。超出上限时，Relay 立即向 Host 发送 `req_cancel` 并向客户端返回 `413 Request Entity Too Large`。

### 4.2 Hop-by-Hop 头部过滤

Relay 转发请求头与响应头、Host 转发本地请求与响应时，均会剔除以下逐跳（hop-by-hop）或由传输层自动管理的头部（不区分大小写）：

- `connection`、`keep-alive`、`proxy-authenticate`、`proxy-authorization`、`te`、`trailers`、`transfer-encoding`、`upgrade`、`host`、`content-length`

Relay 在构造 `req_start` 时会自动注入规范化后的客户端来源 IP 到 `X-Forwarded-For`（优先取反向代理传入的 `X-Forwarded-For` 首段，其次取 `RemoteAddr`）。

---

## 5. SSE 流式转发与实时刷新

MCP Streamable HTTP 依赖 `text/event-stream` 进行流式响应推送，协议在全链路均确保零缓冲即时透传：

1. **Host 端按内容类型自适应切块**：
   - Host 使用 `httpx.AsyncClient(timeout=Timeout(connect=10.0, read=None, write=60.0, pool=10.0))` 以流式模式访问本地 MCP 服务（`read=None` 允许长连接 SSE 持续保活）。
   - 当响应头 `Content-Type` 包含 `text/event-stream` 时，Host 调用 `resp.aiter_bytes(chunk_size=None)`，收到任意事件片段立刻封装为 `res_chunk` 发送（若单次读到超大块仍按 `256 KiB` 自动拆分）。
   - 非 SSE 常规响应则按 `256 KiB` 块流式回传。
2. **Relay 端逐帧强制 Flush**：
   - 收到 `res_start` 写入状态码和响应头后，若支持 `http.Flusher` 则立即调用 `flusher.Flush()`。
   - 收到每一帧 `res_chunk` 解码写入 `http.ResponseWriter` 后，再次立即调用 `flusher.Flush()`。
3. **反向代理端配置要求**：
   - 内置 `Caddyfile` 已配置 `flush_interval -1`；若使用 Nginx 反代，必须在 `/mcp` 路由中配置 `proxy_buffering off;`（详见 [relay/DEPLOY.md](../relay/DEPLOY.md)）。
4. **超时与客户端断连清理**：
   - 每个请求在 Relay 端受 `RELAY_REQUEST_TIMEOUT_SEC`（默认 `300s`）定时器保护；超时或远程客户端提前断开连接时，Relay 向 Host 发送 `req_cancel`，并在尚未写出响应头时返回 `504 Gateway Timeout`。

---

## 6. Relay 公网端点与状态码说明

### 6.1 公共 HTTP 端点

| 端点 | 方法 | 鉴权要求 | 说明 |
|---|---|---|---|
| `/healthz` | `GET` | 无需鉴权 | 健康探针，返回 `{"ok": true, "host_online": true, "connected_hosts": 1}`，不暴露任何 Token 或内网宿主 IP |
| `/ws/host` | `GET` (WS Upgrade) | `X-Host-Token` | Windows 宿主端出站反向隧道握手入口 |
| `/mcp`、`/mcp/` | `POST` / `GET` / `DELETE` | `Authorization: Bearer <token>`（当 `RELAY_CLIENT_TOKEN` 非空时在边缘校验；否则透传给宿主端校验） | MCP Streamable HTTP 公共入口，内置按 IP 令牌桶限流（默认 `20 req/s`，突发 `40`）与请求体大小上限（默认 `20 MiB`） |

### 6.2 多工作站路由优先级（`PickHost`）

当多台 Windows 工作站同时连入同一个 Relay 时，Relay 按以下优先级选择目标 Host：

1. 若远程客户端携带了 `X-Host-Id` 请求头，精确路由至该 ID 对应的在线 Host（若该 ID 不在线则直接返回 `503`，不降级到其他主机）。
2. 若未携带 `X-Host-Id` 且服务端配置了 `RELAY_DEFAULT_HOST_ID`，优先路由至该默认在线 Host。
3. 否则选取当前任意一台在线 Host；若无任何主机在线，返回 `503 Service Unavailable`。

### 6.3 常见边缘 HTTP 错误码

| HTTP 状态码 | 触发原因 |
|---|---|
| `401 Unauthorized` | `/ws/host` 的 `X-Host-Token` 无效，或 `/mcp` 的 `Authorization: Bearer` Token 缺失/不匹配 |
| `413 Request Entity Too Large` | 请求体超过 `RELAY_MAX_BODY_BYTES` 上限 |
| `429 Too Many Requests` | 客户端 IP 触发 `RELAY_RATE_LIMIT_RPS` / `RELAY_RATE_LIMIT_BURST` 速率限制 |
| `502 Bad Gateway` | 隧道在传输途中意外断开，或 Host 无法连接本地 MCP 端口（`res_error`） |
| `503 Service Unavailable` | 当前无在线 Windows Host（或指定的 `X-Host-Id` 离线），或宿主端被操作员点击了 **Pause（暂停接收）** |
| `504 Gateway Timeout` | 请求等待超过 `RELAY_REQUEST_TIMEOUT_SEC` 未完成（建议使用 `async_job=True` 提交耗时任务） |
