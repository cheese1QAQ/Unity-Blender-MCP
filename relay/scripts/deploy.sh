#!/usr/bin/env bash
# Unity-Blender-MCP Public Relay Server — One-Line CLI Deploy & Ops Script
#
# 1. Low-Memory 1GB VPS, Port 443 Occupied (Zero Docker/Nginx/Caddy, Built-in HTTPS on :8443):
#   curl -fsSL https://raw.githubusercontent.com/cheese1QAQ/Unity-Blender-MCP/main/relay/scripts/deploy.sh \
#     | sudo bash -s -- install --mode systemd --domain mcp.example.com --listen :8443
#
# 2. Existing PEM Cert/Key Files (Zero Docker/Nginx/Caddy, does NOT touch port 80 or 443):
#   curl -fsSL https://raw.githubusercontent.com/cheese1QAQ/Unity-Blender-MCP/main/relay/scripts/deploy.sh \
#     | sudo bash -s -- install --mode systemd --domain mcp.example.com --listen :8443 \
#       --tls cert --tls-cert /path/to/fullchain.pem --tls-key /path/to/privkey.pem
#
# 3. Docker + Caddy Auto HTTPS on 443:
#   curl -fsSL https://raw.githubusercontent.com/cheese1QAQ/Unity-Blender-MCP/main/relay/scripts/deploy.sh \
#     | sudo bash -s -- install --mode docker --domain mcp.example.com
#
# After installation, manage with:
#   sudo ubmcp-relay status | logs | update | rotate-tokens | uninstall

set -euo pipefail

REPO="cheese1QAQ/Unity-Blender-MCP"
GHCR_IMAGE="ghcr.io/cheese1qaq/unity-blender-mcp-relay"
RAW_BASE="https://raw.githubusercontent.com/${REPO}/main/relay"

CMD="install"
MODE=""
DOMAIN=""
VERSION="latest"
INSTALL_DIR="/opt/unity-blender-mcp-relay"
LISTEN_ADDR=""
HOST_ID="win-workstation-01"
HOST_TOKEN=""
CLIENT_TOKEN=""
NO_CADDY="0"
DIRECT_PORT="8080"
TLS_MODE=""
TLS_CERT=""
TLS_KEY=""
ACME_HTTP_ADDR=":80"

color() {
  local code="$1"; shift
  if [ -t 1 ]; then
    printf "\033[%sm%s\033[0m\n" "$code" "$*"
  else
    printf "%s\n" "$*"
  fi
}

info()  { color "1;36" "[INFO] $*"; }
ok()    { color "1;32" "[OK]   $*"; }
warn()  { color "1;33" "[WARN] $*"; }
die()   { color "1;31" "[ERR]  $*" >&2; exit 1; }

usage() {
  cat <<'EOF'
Unity-Blender-MCP Relay CLI Deployer (ubmcp-relay)

Usage:
  deploy.sh [install|update|status|logs|rotate-tokens|uninstall] [options]

Options:
  --mode <systemd|docker>    Deployment mode (default: systemd — ~15 MB RAM, zero Docker)
  --domain <host>            Public domain (e.g. mcp.example.com)
  --listen <addr>            Relay listen addr (default: :8443 with native TLS, else 127.0.0.1:8080)
  --tls <autocert|cert|none> Native TLS mode for systemd (default: autocert if --domain set, cert if --tls-cert set, else none)
  --tls-cert <path>          PEM certificate chain path (for --tls cert; hot-reloads on renewal)
  --tls-key <path>           PEM private key path (for --tls cert)
  --acme-http <addr>         HTTP-01 challenge listen addr for autocert (default: :80)
  --version <latest|vX.Y.Z>  Release tag / image tag (default: latest)
  --dir <path>               Install directory (default: /opt/unity-blender-mcp-relay)
  --port <port>              Host port when using --mode docker --no-caddy (default: 8080)
  --no-caddy                 Docker mode without Caddy reverse proxy
  --host-id <id>             Default X-Host-Id (default: win-workstation-01)
  --host-token <tok>         Custom RELAY_HOST_TOKEN (auto-generated if omitted)
  --client-token <tok>       Custom RELAY_CLIENT_TOKEN (auto-generated if omitted)
  -h, --help                 Show this help message

Examples:
  # 1. 1GB VPS, port 443 occupied (Zero Docker/Nginx/Caddy, built-in HTTPS on :8443)
  curl -fsSL https://raw.githubusercontent.com/cheese1QAQ/Unity-Blender-MCP/main/relay/scripts/deploy.sh \
    | sudo bash -s -- install --mode systemd --domain mcp.example.com --listen :8443

  # 2. Reuse existing PEM certificate (does NOT touch port 80 or 443)
  curl -fsSL https://raw.githubusercontent.com/cheese1QAQ/Unity-Blender-MCP/main/relay/scripts/deploy.sh \
    | sudo bash -s -- install --mode systemd --domain mcp.example.com --listen :8443 \
      --tls cert --tls-cert /etc/ssl/fullchain.pem --tls-key /etc/ssl/privkey.pem

  # 3. Docker + Caddy Auto HTTPS on 443
  curl -fsSL https://raw.githubusercontent.com/cheese1QAQ/Unity-Blender-MCP/main/relay/scripts/deploy.sh \
    | sudo bash -s -- install --mode docker --domain mcp.example.com

  # 4. Day-2 Operations
  sudo ubmcp-relay status | logs | update | rotate-tokens | uninstall
EOF
}

if [ $# -gt 0 ] && [[ "$1" != -* ]]; then
  case "$1" in
    install|update|status|logs|rotate-tokens|uninstall)
      CMD="$1"
      shift
      ;;
    help)
      usage; exit 0
      ;;
    *)
      die "Unknown subcommand: $1 (use --help)"
      ;;
  esac
fi

while [ $# -gt 0 ]; do
  case "$1" in
    --mode)         MODE="${2:-}"; shift 2 ;;
    --domain)       DOMAIN="${2:-}"; shift 2 ;;
    --version)      VERSION="${2:-}"; shift 2 ;;
    --dir)          INSTALL_DIR="${2:-}"; shift 2 ;;
    --listen)       LISTEN_ADDR="${2:-}"; shift 2 ;;
    --port)         DIRECT_PORT="${2:-}"; shift 2 ;;
    --no-caddy)     NO_CADDY="1"; shift ;;
    --tls)          TLS_MODE="${2:-}"; shift 2 ;;
    --tls-cert)     TLS_CERT="${2:-}"; shift 2 ;;
    --tls-key)      TLS_KEY="${2:-}"; shift 2 ;;
    --acme-http)    ACME_HTTP_ADDR="${2:-}"; shift 2 ;;
    --host-id)      HOST_ID="${2:-}"; shift 2 ;;
    --host-token)   HOST_TOKEN="${2:-}"; shift 2 ;;
    --client-token) CLIENT_TOKEN="${2:-}"; shift 2 ;;
    -h|--help)      usage; exit 0 ;;
    *)              die "Unknown option: $1 (use --help)" ;;
  esac
done

require_root() {
  if [ "$(id -u)" -ne 0 ]; then
    die "Please run as root (e.g. with sudo)."
  fi
}

gen_token() {
  if command -v openssl >/dev/null 2>&1; then
    openssl rand -base64 36 | tr '+/' '-_' | tr -d '=\n' | head -c 43
  else
    head -c 36 /dev/urandom | base64 | tr '+/' '-_' | tr -d '=\n' | head -c 43
  fi
}

detect_arch() {
  case "$(uname -m)" in
    x86_64|amd64)   echo "amd64" ;;
    aarch64|arm64)  echo "arm64" ;;
    *)              die "Unsupported CPU architecture: $(uname -m)" ;;
  esac
}

detect_existing_mode() {
  if [ -n "$MODE" ]; then
    return
  fi
  if [ -f "${INSTALL_DIR}/.deploy_mode" ]; then
    MODE="$(cat "${INSTALL_DIR}/.deploy_mode")"
  elif [ -f "${INSTALL_DIR}/docker-compose.yml" ]; then
    MODE="docker"
  else
    MODE="systemd"
  fi
}

load_existing_env() {
  if [ -f "${INSTALL_DIR}/.env" ]; then
    # shellcheck disable=SC1091
    set -a; source "${INSTALL_DIR}/.env"; set +a
    DOMAIN="${DOMAIN:-${RELAY_DOMAIN:-}}"
    LISTEN_ADDR="${LISTEN_ADDR:-${RELAY_LISTEN_ADDR:-}}"
    HOST_TOKEN="${HOST_TOKEN:-${RELAY_HOST_TOKEN:-}}"
    CLIENT_TOKEN="${CLIENT_TOKEN:-${RELAY_CLIENT_TOKEN:-}}"
    HOST_ID="${RELAY_DEFAULT_HOST_ID:-$HOST_ID}"
    TLS_CERT="${TLS_CERT:-${RELAY_TLS_CERT:-}}"
    TLS_KEY="${TLS_KEY:-${RELAY_TLS_KEY:-}}"
    if [ -z "$TLS_MODE" ]; then
      if [ -n "${RELAY_TLS_CERT:-}" ]; then
        TLS_MODE="cert"
      elif [ -n "${RELAY_AUTOCERT_DOMAIN:-}" ]; then
        TLS_MODE="autocert"
      fi
    fi
    ACME_HTTP_ADDR="${RELAY_AUTOCERT_HTTP_ADDR:-$ACME_HTTP_ADDR}"
  fi
}

resolve_tls_defaults() {
  if [ "$MODE" = "docker" ]; then
    TLS_MODE="none"
    LISTEN_ADDR=":8080"
    return
  fi
  if [ -z "$TLS_MODE" ]; then
    if [ -n "$TLS_CERT" ] || [ -n "$TLS_KEY" ]; then
      TLS_MODE="cert"
    elif [ -n "$DOMAIN" ]; then
      TLS_MODE="autocert"
    else
      TLS_MODE="none"
    fi
  fi
  if [ "$TLS_MODE" = "autocert" ] && [ -z "$DOMAIN" ]; then
    die "--tls autocert requires --domain <mcp.example.com>."
  fi
  if [ "$TLS_MODE" = "cert" ] && { [ -z "$TLS_CERT" ] || [ -z "$TLS_KEY" ]; }; then
    die "--tls cert requires both --tls-cert <path> and --tls-key <path>."
  fi
  if [ -z "$LISTEN_ADDR" ]; then
    if [ "$TLS_MODE" = "none" ]; then
      LISTEN_ADDR="127.0.0.1:8080"
    else
      LISTEN_ADDR=":8443"
    fi
  fi
}

resolve_latest_tag() {
  if [ "$VERSION" != "latest" ]; then
    echo "$VERSION"
    return
  fi
  local tag
  tag="$(curl -fsSL "https://api.github.com/repos/${REPO}/releases/latest" \
    | sed -n 's/.*"tag_name"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -n 1)"
  if [ -z "$tag" ]; then
    die "Could not resolve latest release tag from GitHub API. Specify --version vX.Y.Z explicitly."
  fi
  echo "$tag"
}

write_env_file() {
  local listen_val="$1"
  local image_tag="$2"
  local autocert_domain=""
  local cert_val=""
  local key_val=""
  if [ "$TLS_MODE" = "autocert" ]; then
    autocert_domain="$DOMAIN"
  elif [ "$TLS_MODE" = "cert" ]; then
    cert_val="$TLS_CERT"
    key_val="$TLS_KEY"
  fi

  mkdir -p "${INSTALL_DIR}" "${INSTALL_DIR}/certs"
  umask 077
  cat > "${INSTALL_DIR}/.env" <<EOF
# Managed by ubmcp-relay (Unity-Blender-MCP Relay)
RELAY_DOMAIN=${DOMAIN}
RELAY_IMAGE=${GHCR_IMAGE}:${image_tag}
RELAY_LISTEN_ADDR=${listen_val}
RELAY_HOST_TOKEN=${HOST_TOKEN}
RELAY_CLIENT_TOKEN=${CLIENT_TOKEN}
RELAY_DEFAULT_HOST_ID=${HOST_ID}
RELAY_AUTOCERT_DOMAIN=${autocert_domain}
RELAY_AUTOCERT_CACHE_DIR=${INSTALL_DIR}/certs
RELAY_AUTOCERT_HTTP_ADDR=${ACME_HTTP_ADDR}
RELAY_TLS_CERT=${cert_val}
RELAY_TLS_KEY=${key_val}
RELAY_MAX_BODY_BYTES=20971520
RELAY_RATE_LIMIT_RPS=20
RELAY_RATE_LIMIT_BURST=40
RELAY_HEARTBEAT_SEC=15
RELAY_REQUEST_TIMEOUT_SEC=300
EOF
  chmod 600 "${INSTALL_DIR}/.env"
}

save_self_cli() {
  mkdir -p "${INSTALL_DIR}"
  if [ -f "${BASH_SOURCE[0]:-}" ] && [ "$(realpath "${BASH_SOURCE[0]}")" != "$(realpath -m "${INSTALL_DIR}/deploy.sh")" ]; then
    cp "${BASH_SOURCE[0]}" "${INSTALL_DIR}/deploy.sh"
  elif [ ! -f "${INSTALL_DIR}/deploy.sh" ]; then
    curl -fsSL "${RAW_BASE}/scripts/deploy.sh" -o "${INSTALL_DIR}/deploy.sh" || true
  fi
  if [ -f "${INSTALL_DIR}/deploy.sh" ]; then
    chmod +x "${INSTALL_DIR}/deploy.sh"
    ln -sf "${INSTALL_DIR}/deploy.sh" /usr/local/bin/ubmcp-relay
  fi
}

extract_port() {
  local addr="$1"
  echo "${addr##*:}"
}

print_windows_snippet() {
  local host_part port_suffix ws_url pub_url
  host_part="${DOMAIN:-<your-domain>}"
  port_suffix=""
  if [ "$MODE" = "systemd" ] && [ "$TLS_MODE" != "none" ]; then
    local p
    p="$(extract_port "$LISTEN_ADDR")"
    if [ -n "$p" ] && [ "$p" != "443" ]; then
      port_suffix=":${p}"
    fi
  fi
  ws_url="wss://${host_part}${port_suffix}/ws/host"
  pub_url="https://${host_part}${port_suffix}/mcp"

  echo ""
  ok "Relay Server is ready! Paste this into Windows host/config.toml (or Dear ImGui Settings):"
  cat <<EOF
------------------------------------------------------------
[server]
bearer_token = "${CLIENT_TOKEN}"

[tunnel]
mode = "relay"

[tunnel.relay]
ws_url = "${ws_url}"
public_url = "${pub_url}"
host_token = "${HOST_TOKEN}"
host_id = "${HOST_ID}"
heartbeat_sec = 15.0
------------------------------------------------------------
Remote MCP Client URL:   ${pub_url}
Authorization Header:    Bearer ${CLIENT_TOKEN}
Health Check:            https://${host_part}${port_suffix}/healthz
Day-2 Ops Command:       sudo ubmcp-relay status | logs | update | rotate-tokens
EOF
  if [ "$MODE" = "systemd" ] && [ "$TLS_MODE" = "autocert" ]; then
    local p
    p="$(extract_port "$LISTEN_ADDR")"
    warn "Ensure firewall / cloud security group allows TCP 80 (ACME cert) and TCP ${p} (HTTPS/WSS), and DNS A record for ${DOMAIN} points to this VPS."
  fi
}

ensure_docker() {
  if ! command -v docker >/dev/null 2>&1; then
    info "Docker not found; installing Docker Engine via get.docker.com..."
    curl -fsSL https://get.docker.com | sh
    systemctl enable --now docker || true
  fi
  if ! docker compose version >/dev/null 2>&1; then
    die "Docker Compose plugin ('docker compose') is required."
  fi
}

install_docker_mode() {
  ensure_docker
  if [ "$NO_CADDY" = "0" ] && [ -z "$DOMAIN" ]; then
    die "--mode docker requires --domain <mcp.example.com> (or pass --no-caddy to expose HTTP port directly)."
  fi

  local img_tag="latest"
  if [ "$VERSION" != "latest" ]; then
    img_tag="${VERSION#v}"
  fi

  write_env_file ":8080" "$img_tag"
  echo "docker" > "${INSTALL_DIR}/.deploy_mode"

  if [ "$NO_CADDY" = "0" ]; then
    cat > "${INSTALL_DIR}/Caddyfile" <<'EOF'
{$RELAY_DOMAIN} {
    encode zstd gzip

    reverse_proxy relay:8080 {
        flush_interval -1
        header_up X-Forwarded-For {remote_host}
        header_up X-Real-IP {remote_host}
    }
}
EOF
    cat > "${INSTALL_DIR}/docker-compose.yml" <<'EOF'
services:
  relay:
    image: ${RELAY_IMAGE:-ghcr.io/cheese1qaq/unity-blender-mcp-relay:latest}
    container_name: unity-blender-mcp-relay
    restart: unless-stopped
    env_file:
      - .env
    expose:
      - "8080"
    healthcheck:
      test: ["CMD", "wget", "-qO-", "http://127.0.0.1:8080/healthz"]
      interval: 15s
      timeout: 5s
      retries: 3

  caddy:
    image: caddy:2-alpine
    container_name: unity-blender-mcp-caddy
    restart: unless-stopped
    depends_on:
      - relay
    environment:
      RELAY_DOMAIN: ${RELAY_DOMAIN:?Set RELAY_DOMAIN in .env}
    ports:
      - "80:80"
      - "443:443"
    volumes:
      - ./Caddyfile:/etc/caddy/Caddyfile:ro
      - caddy_data:/data
      - caddy_config:/config

volumes:
  caddy_data:
  caddy_config:
EOF
  else
    cat > "${INSTALL_DIR}/docker-compose.yml" <<EOF
services:
  relay:
    image: \${RELAY_IMAGE:-ghcr.io/cheese1qaq/unity-blender-mcp-relay:latest}
    container_name: unity-blender-mcp-relay
    restart: unless-stopped
    env_file:
      - .env
    ports:
      - "127.0.0.1:${DIRECT_PORT}:8080"
    healthcheck:
      test: ["CMD", "wget", "-qO-", "http://127.0.0.1:8080/healthz"]
      interval: 15s
      timeout: 5s
      retries: 3
EOF
  fi

  info "Pulling ${GHCR_IMAGE}:${img_tag} and starting containers..."
  (cd "${INSTALL_DIR}" && docker compose pull && docker compose up -d)

  info "Waiting for container health check..."
  sleep 2
  docker exec unity-blender-mcp-relay wget -qO- http://127.0.0.1:8080/healthz && echo "" || warn "Relay health check still warming up; run 'sudo ubmcp-relay logs'."
}

install_systemd_mode() {
  local arch tag tarball url sums_url tmpdir
  arch="$(detect_arch)"
  tag="$(resolve_latest_tag)"
  tarball="unity-blender-mcp-relay-linux-${arch}.tar.gz"
  url="https://github.com/${REPO}/releases/download/${tag}/${tarball}"
  sums_url="https://github.com/${REPO}/releases/download/${tag}/SHA256SUMS.txt"

  tmpdir="$(mktemp -d)"
  trap 'rm -rf "$tmpdir"' EXIT

  info "Downloading ${tarball} (${tag})..."
  curl -fsSL "$url" -o "${tmpdir}/${tarball}"
  if curl -fsSL "$sums_url" -o "${tmpdir}/SHA256SUMS.txt" 2>/dev/null; then
    info "Verifying SHA256 checksum..."
    (cd "$tmpdir" && grep " ${tarball}\$" SHA256SUMS.txt | sha256sum -c -)
  else
    warn "SHA256SUMS.txt not found for ${tag}; skipping checksum check."
  fi

  mkdir -p "${INSTALL_DIR}" "${INSTALL_DIR}/certs"
  tar -xzf "${tmpdir}/${tarball}" -C "${tmpdir}"
  install -m 0755 "${tmpdir}/relay" "${INSTALL_DIR}/relay"

  if ! id -u relay >/dev/null 2>&1; then
    useradd --system --no-create-home --shell /usr/sbin/nologin relay
  fi

  write_env_file "${LISTEN_ADDR}" "${tag#v}"
  echo "systemd" > "${INSTALL_DIR}/.deploy_mode"
  chown -R relay:relay "${INSTALL_DIR}"
  chmod 600 "${INSTALL_DIR}/.env"
  chmod 700 "${INSTALL_DIR}/certs"

  cat > /etc/systemd/system/unity-blender-mcp-relay.service <<EOF
[Unit]
Description=Unity-Blender-MCP Public Relay Server
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=relay
Group=relay
WorkingDirectory=${INSTALL_DIR}
Environment="GOMEMLIMIT=64MiB"
EnvironmentFile=${INSTALL_DIR}/.env
ExecStart=${INSTALL_DIR}/relay
Restart=always
RestartSec=3
LimitNOFILE=65536
MemoryMax=128M
AmbientCapabilities=CAP_NET_BIND_SERVICE
CapabilityBoundingSet=CAP_NET_BIND_SERVICE
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=${INSTALL_DIR}/certs

[Install]
WantedBy=multi-user.target
EOF

  systemctl daemon-reload
  systemctl enable --now unity-blender-mcp-relay
  systemctl restart unity-blender-mcp-relay
  sleep 1

  if [ "$TLS_MODE" = "none" ]; then
    local probe_addr="${LISTEN_ADDR}"
    [[ "$probe_addr" == :* ]] && probe_addr="127.0.0.1${probe_addr}"
    info "Probing http://${probe_addr}/healthz ..."
    curl -fsS "http://${probe_addr}/healthz" && echo "" || warn "Service still starting; run 'sudo ubmcp-relay logs'."
  else
    local p
    p="$(extract_port "$LISTEN_ADDR")"
    info "Probing https://${DOMAIN}:${p}/healthz (first ACME cert issuance may take ~5s)..."
    curl -fsS --max-time 15 "https://${DOMAIN}:${p}/healthz" && echo "" || warn "HTTPS probe did not succeed yet (check DNS A record & firewall for TCP 80 + ${p}, or run 'sudo ubmcp-relay logs')."
  fi
}

cmd_install_or_update() {
  require_root
  load_existing_env
  detect_existing_mode
  resolve_tls_defaults

  if [ -z "$HOST_TOKEN" ]; then
    HOST_TOKEN="$(gen_token)"
  fi
  if [ -z "$CLIENT_TOKEN" ]; then
    CLIENT_TOKEN="$(gen_token)"
  fi

  info "Running '${CMD}' in mode=${MODE} tls=${TLS_MODE} listen=${LISTEN_ADDR} dir=${INSTALL_DIR} version=${VERSION}"
  if [ "$MODE" = "docker" ]; then
    install_docker_mode
  elif [ "$MODE" = "systemd" ]; then
    install_systemd_mode
  else
    die "Invalid --mode '${MODE}'. Expected 'systemd' or 'docker'."
  fi

  save_self_cli
  print_windows_snippet
}

cmd_status() {
  detect_existing_mode
  load_existing_env
  if [ "$MODE" = "docker" ]; then
    (cd "${INSTALL_DIR}" && docker compose ps)
    docker exec unity-blender-mcp-relay wget -qO- http://127.0.0.1:8080/healthz 2>/dev/null && echo "" || true
  else
    systemctl status unity-blender-mcp-relay --no-pager || true
    local p
    p="$(extract_port "${RELAY_LISTEN_ADDR:-127.0.0.1:8080}")"
    if [ -n "${RELAY_AUTOCERT_DOMAIN:-}" ] || [ -n "${RELAY_TLS_CERT:-}" ]; then
      curl -fsS --max-time 5 "https://${RELAY_DOMAIN}:${p}/healthz" && echo "" || true
    else
      local probe_addr="${RELAY_LISTEN_ADDR:-127.0.0.1:8080}"
      [[ "$probe_addr" == :* ]] && probe_addr="127.0.0.1${probe_addr}"
      curl -fsS --max-time 5 "http://${probe_addr}/healthz" && echo "" || true
    fi
  fi
}

cmd_logs() {
  detect_existing_mode
  if [ "$MODE" = "docker" ]; then
    (cd "${INSTALL_DIR}" && docker compose logs -f --tail=100)
  else
    journalctl -u unity-blender-mcp-relay -f -n 100
  fi
}

cmd_rotate_tokens() {
  require_root
  load_existing_env
  detect_existing_mode
  resolve_tls_defaults
  HOST_TOKEN="$(gen_token)"
  CLIENT_TOKEN="$(gen_token)"
  info "Rotating RELAY_HOST_TOKEN and RELAY_CLIENT_TOKEN..."
  if [ "$MODE" = "docker" ]; then
    write_env_file ":8080" "${VERSION#v}"
    (cd "${INSTALL_DIR}" && docker compose up -d --force-recreate relay)
  else
    write_env_file "${LISTEN_ADDR}" "${VERSION#v}"
    chown relay:relay "${INSTALL_DIR}/.env"
    systemctl restart unity-blender-mcp-relay
  fi
  print_windows_snippet
}

cmd_uninstall() {
  require_root
  detect_existing_mode
  warn "Uninstalling Unity-Blender-MCP Relay (${MODE}) from ${INSTALL_DIR}..."
  if [ "$MODE" = "docker" ] && [ -f "${INSTALL_DIR}/docker-compose.yml" ]; then
    (cd "${INSTALL_DIR}" && docker compose down -v) || true
  fi
  if [ -f /etc/systemd/system/unity-blender-mcp-relay.service ]; then
    systemctl disable --now unity-blender-mcp-relay || true
    rm -f /etc/systemd/system/unity-blender-mcp-relay.service
    systemctl daemon-reload
  fi
  rm -f /usr/local/bin/ubmcp-relay
  rm -rf "${INSTALL_DIR}"
  ok "Uninstalled completely."
}

case "$CMD" in
  install|update) cmd_install_or_update ;;
  status)         cmd_status ;;
  logs)           cmd_logs ;;
  rotate-tokens)  cmd_rotate_tokens ;;
  uninstall)      cmd_uninstall ;;
esac
