# Self-Hosted Public Relay Deployment Guide (`relay/`)

This guide deploys the lightweight Go Relay Server + automatic Let's Encrypt HTTPS (`Caddy`) on any Linux VPS with Docker, or natively via `systemd`.

## Option 1: Docker Compose + Caddy (Recommended, Auto HTTPS)

1. Point a DNS `A` record (e.g. `mcp.example.com`) to your VPS public IP and open TCP ports `80` and `443`.
2. Copy `.env.example` to `.env` and fill in strong random tokens:

```bash
cd relay
cp .env.example .env
# Generate two random 32-byte tokens:
openssl rand -urlsafe 32   # -> RELAY_HOST_TOKEN
openssl rand -urlsafe 32   # -> RELAY_CLIENT_TOKEN (match host/config.toml server.bearer_token)
nano .env
```

3. Build and start the stack:

```bash
docker compose up -d --build
```

4. Verify health probe:

```bash
curl -s https://mcp.example.com/healthz
# Expected: {"connected_hosts":0,"host_online":false,"ok":true}
```

5. Configure the Windows Host (`host/config.toml` or Dear ImGui **Settings → 内网穿透配置**):

```toml
[server]
bearer_token = "<same as RELAY_CLIENT_TOKEN>"

[tunnel]
mode = "relay"

[tunnel.relay]
ws_url = "wss://mcp.example.com/ws/host"
public_url = "https://mcp.example.com/mcp"
host_token = "<same as RELAY_HOST_TOKEN>"
host_id = "win-workstation-01"
heartbeat_sec = 15.0
```

6. Re-check `/healthz`: `"host_online": true, "connected_hosts": 1`. Remote AI Agents can now connect to `https://mcp.example.com/mcp` with `Authorization: Bearer <CLIENT_TOKEN>`.

---

## Option 2: Standalone Go Binary + systemd (Behind Existing Nginx / Caddy)

```bash
cd relay
go build -trimpath -ldflags="-s -w" -o /opt/unity-blender-mcp-relay/relay ./cmd/relay
cp .env.example /opt/unity-blender-mcp-relay/.env
cp systemd/unity-blender-mcp-relay.service /etc/systemd/system/
sudo useradd --system --no-create-home --shell /usr/sbin/nologin relay
sudo systemctl daemon-reload
sudo systemctl enable --now unity-blender-mcp-relay
sudo journalctl -u unity-blender-mcp-relay -f
```

> **Reverse proxy note**: When putting Nginx in front of `relay`, enable WebSocket upgrade on `/ws/host` (`proxy_http_version 1.1; proxy_set_header Upgrade $http_upgrade; proxy_set_header Connection "upgrade";`) and disable response buffering on `/mcp` (`proxy_buffering off;`) so MCP SSE streams work in real time.
