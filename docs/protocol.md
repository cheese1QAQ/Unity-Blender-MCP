# Unity-Blender-MCP Relay ↔ Host Reverse Tunnel Protocol

## 1. Overview

The public Relay Server (`relay/`) and the intranet Windows Host (`host/`) communicate over a single outbound WebSocket (`WSS`) connection initiated by the Windows Host. All incoming remote MCP Streamable HTTP calls (`POST` / `GET` / `DELETE` on `/mcp`) are multiplexed over this connection by `req_id`.

## 2. Host Handshake

- **Endpoint**: `wss://<relay-domain>/ws/host`
- **Required Headers**:
  - `X-Host-Token`: Shared secret validated against `RELAY_HOST_TOKEN` using constant-time comparison.
  - `X-Host-Id`: Unique identifier for the Windows workstation (e.g. `win-workstation-01`). Reconnecting with the same `X-Host-Id` cleanly replaces the previous socket.
- **Keepalive & Reconnect**:
  - Both sides exchange JSON `ping` / `pong` frames every `15s` (configurable via `heartbeat_sec` / `RELAY_HEARTBEAT_SEC`).
  - Windows Host calculates round-trip latency `RTT = now_ms - ts_ms` on `pong` and displays it in Dear ImGui.
  - On disconnect, Windows Host reconnects with exponential backoff: `1s → 2s → 5s → 15s`.

## 3. Multiplexed JSON Frame Schema

All frames are UTF-8 JSON text messages. Binary HTTP bodies are chunked at `256 KiB` per chunk and Base64-encoded (`data_b64`), enabling multi-megabyte `image_inspect` responses and real-time `text/event-stream` SSE streaming without hitting WebSocket frame limits (8 MiB max frame size).

| `type` | Direction | Fields | Semantics |
|---|---|---|---|
| `ping` | Bidirectional | `ts_ms` | Liveness & RTT probe |
| `pong` | Bidirectional | `ts_ms` | Echoes `ts_ms` from `ping` |
| `req_start` | Relay → Host | `req_id`, `method`, `path`, `query`, `headers` | Begins a new tunneled HTTP request |
| `req_chunk` | Relay → Host | `req_id`, `data_b64` | 0..N request body chunks |
| `req_end` | Relay → Host | `req_id` | Signals end of request body |
| `req_cancel` | Relay → Host | `req_id` | Remote client disconnected or timed out; host aborts local request |
| `res_start` | Host → Relay | `req_id`, `status`, `headers` | Response status code & headers (flushed immediately) |
| `res_chunk` | Host → Relay | `req_id`, `data_b64` | Streamed response body chunk (flushed immediately for SSE & large images) |
| `res_end` | Host → Relay | `req_id` | Response stream completed |
| `res_error` | Host → Relay | `req_id`, `status`, `error` | Host failed to reach local MCP server |

## 4. Public Endpoints on Relay

- `GET /healthz`: Returns `{"ok": true, "host_online": true, "connected_hosts": 1}` without exposing tokens or host IPs.
- `POST / GET / DELETE /mcp`: Authenticated via `Authorization: Bearer <token>`, rate-limited per IP, request body capped by `RELAY_MAX_BODY_BYTES`, and routed to the online Windows Host (optional `X-Host-Id` header selects a specific host when multiple workstations connect).
