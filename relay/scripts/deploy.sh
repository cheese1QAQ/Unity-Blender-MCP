#!/usr/bin/env bash
# Unity-Blender-MCP Public Relay Server — 交互式一键部署与运维工具 (ubmcp-relay)
#
# 一键交互式安装（直接按提示对话填写全部配置，无需记参数）：
#   curl -fsSL https://raw.githubusercontent.com/cheese1QAQ/Unity-Blender-MCP/main/relay/scripts/deploy.sh | sudo bash
#
# 安装完成后，随时在 VPS 上运行：
#   sudo ubmcp-relay                 # 打开中文交互式运维菜单
#   sudo ubmcp-relay config          # 交互式修改任意配置并自动重启生效
#   sudo ubmcp-relay status | logs | update | rotate-tokens | show-config | uninstall

set -euo pipefail

REPO="cheese1QAQ/Unity-Blender-MCP"
GHCR_IMAGE="ghcr.io/cheese1qaq/unity-blender-mcp-relay"
RAW_BASE="https://raw.githubusercontent.com/${REPO}/main/relay"

CMD=""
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

# 可调高级参数（与 relay/internal/config/config.go 完全一致）
MAX_BODY_BYTES="20971520"
RATE_LIMIT_RPS="20"
RATE_LIMIT_BURST="40"
HEARTBEAT_SEC="15"
REQUEST_TIMEOUT_SEC="300"
GO_MEM_LIMIT="64MiB"
SYSTEMD_MEM_MAX="128M"

NON_INTERACTIVE="0"
ARGS_PASSED="$#"

color() {
  local code="$1"; shift
  if [ -t 1 ] || [ -e /dev/tty ]; then
    printf "\033[%sm%s\033[0m\n" "$code" "$*"
  else
    printf "%s\n" "$*"
  fi
}

info()  { color "1;36" "[INFO] $*"; }
ok()    { color "1;32" "[OK]   $*"; }
warn()  { color "1;33" "[WARN] $*"; }
die()   { color "1;31" "[ERR]  $*" >&2; exit 1; }

can_prompt() {
  [ "$NON_INTERACTIVE" = "0" ] && [ -r /dev/tty ] && [ -w /dev/tty ]
}

# 始终从 /dev/tty 读取输入，确保 `curl ... | sudo bash` 管道模式也能正常对话
tty_read() {
  local prompt="$1"
  local __var="$2"
  local val=""
  printf "%s" "$prompt" >/dev/tty
  IFS= read -r val </dev/tty || true
  printf -v "$__var" '%s' "$val"
}

prompt_default() {
  local label="$1"
  local current="$2"
  local __var="$3"
  local input=""
  tty_read "${label} [${current}]: " input
  if [ -z "$input" ]; then
    printf -v "$__var" '%s' "$current"
  else
    printf -v "$__var" '%s' "$input"
  fi
}

prompt_confirm() {
  local label="$1"
  local def="${2:-Y}"
  local hint="[Y/n]"
  [ "$def" = "N" ] && hint="[y/N]"
  local ans=""
  tty_read "${label} ${hint}: " ans
  ans="${ans:-$def}"
  [[ "$ans" =~ ^[Yy]$ ]]
}

usage() {
  cat <<'EOF'
Unity-Blender-MCP 公网中继一键交互式部署与运维工具 (ubmcp-relay)

用法:
  deploy.sh [命令] [选项]

命令:
  (无参数)        首次执行进入交互式安装向导；已安装后执行进入交互式运维主菜单
  install         安装中继服务（默认进入交互式配置向导，加 --yes 可静默安装）
  config          交互式查看并修改所有配置项，保存后自动重启生效
  show-config     打印可直接粘贴到 Windows 宿主端 config.toml 的配置段
  status          查看运行状态并探测 /healthz
  logs            实时跟踪运行日志
  update          拉取最新版本平滑升级（保留现有所有配置与 Token）
  rotate-tokens   一键轮换 Host / Client Token 并重启服务
  uninstall       彻底卸载服务与配置文件

非交互 / 自动化选项（也可与交互模式混用作为预填默认值）:
  --yes / -y                 非交互静默模式（不弹出对话，直接使用参数或默认值）
  --mode <systemd|docker>    部署模式（systemd 约 15MB 内存推荐 1G VPS；docker 含 Caddy）
  --domain <host>            公网域名（如 mcp.example.com）
  --listen <addr>            监听地址（默认内置 TLS 用 :8443，明文用 127.0.0.1:8080）
  --tls <autocert|cert|none> 原生 TLS 模式：autocert(内置ACME) / cert(已有证书) / none(明文)
  --tls-cert <path>          PEM 证书链文件路径（配合 --tls cert）
  --tls-key <path>           PEM 私钥文件路径（配合 --tls cert）
  --acme-http <addr>         autocert HTTP-01 验证监听地址（默认 :80）
  --version <latest|vX.Y.Z>  Release 版本或镜像标签（默认 latest）
  --dir <path>               安装目录（默认 /opt/unity-blender-mcp-relay）
  --port <port>              docker --no-caddy 模式下映射到本地的端口（默认 8080）
  --no-caddy                 docker 模式不启动 Caddy
  --host-id <id>             默认 X-Host-Id（默认 win-workstation-01）
  --host-token <tok>         自定义 RELAY_HOST_TOKEN（留空自动生成）
  --client-token <tok>       自定义 RELAY_CLIENT_TOKEN（留空自动生成；传 none 禁用边缘校验）
  --max-body-bytes <bytes>   单次请求体上限（默认 20971520 = 20MiB）
  --rate-rps <num>           单 IP 每秒速率限制（默认 20）
  --rate-burst <num>         单 IP 突发令牌容量（默认 40）
  --heartbeat-sec <sec>      心跳周期秒数（默认 15）
  --req-timeout-sec <sec>    单次转发超时秒数（默认 300）
  --gomemlimit <val>         Go 软内存上限（默认 64MiB）
  --mem-max <val>            systemd MemoryMax 硬上限（默认 128M）
  -h, --help                 显示帮助

示例:
  # 交互式安装（推荐，全中文对话引导）：
  curl -fsSL https://raw.githubusercontent.com/cheese1QAQ/Unity-Blender-MCP/main/relay/scripts/deploy.sh | sudo bash

  # 安装后随时修改任意配置：
  sudo ubmcp-relay config
EOF
}

# 解析子命令
if [ $# -gt 0 ] && [[ "$1" != -* ]]; then
  case "$1" in
    install|config|show-config|update|status|logs|rotate-tokens|uninstall|menu)
      CMD="$1"
      shift
      ;;
    help)
      usage; exit 0
      ;;
    *)
      die "未知命令: $1（运行 --help 查看帮助）"
      ;;
  esac
fi

# 解析选项参数
while [ $# -gt 0 ]; do
  case "$1" in
    -y|--yes|--non-interactive) NON_INTERACTIVE="1"; shift ;;
    --mode)            MODE="${2:-}"; shift 2 ;;
    --domain)          DOMAIN="${2:-}"; shift 2 ;;
    --version)         VERSION="${2:-}"; shift 2 ;;
    --dir)             INSTALL_DIR="${2:-}"; shift 2 ;;
    --listen)          LISTEN_ADDR="${2:-}"; shift 2 ;;
    --port)            DIRECT_PORT="${2:-}"; shift 2 ;;
    --no-caddy)        NO_CADDY="1"; shift ;;
    --tls)             TLS_MODE="${2:-}"; shift 2 ;;
    --tls-cert)        TLS_CERT="${2:-}"; shift 2 ;;
    --tls-key)         TLS_KEY="${2:-}"; shift 2 ;;
    --acme-http)       ACME_HTTP_ADDR="${2:-}"; shift 2 ;;
    --host-id)         HOST_ID="${2:-}"; shift 2 ;;
    --host-token)      HOST_TOKEN="${2:-}"; shift 2 ;;
    --client-token)    CLIENT_TOKEN="${2:-}"; shift 2 ;;
    --max-body-bytes)  MAX_BODY_BYTES="${2:-}"; shift 2 ;;
    --rate-rps)        RATE_LIMIT_RPS="${2:-}"; shift 2 ;;
    --rate-burst)      RATE_LIMIT_BURST="${2:-}"; shift 2 ;;
    --heartbeat-sec)   HEARTBEAT_SEC="${2:-}"; shift 2 ;;
    --req-timeout-sec) REQUEST_TIMEOUT_SEC="${2:-}"; shift 2 ;;
    --gomemlimit)      GO_MEM_LIMIT="${2:-}"; shift 2 ;;
    --mem-max)         SYSTEMD_MEM_MAX="${2:-}"; shift 2 ;;
    -h|--help)         usage; exit 0 ;;
    *)                 die "未知参数: $1（运行 --help 查看帮助）" ;;
  esac
done

require_root() {
  if [ "$(id -u)" -ne 0 ]; then
    die "请使用 root 或 sudo 运行此脚本。"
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
    *)              die "不支持的 CPU 架构: $(uname -m)" ;;
  esac
}

is_installed() {
  [ -f "${INSTALL_DIR}/.env" ] && { [ -f "${INSTALL_DIR}/relay" ] || [ -f "${INSTALL_DIR}/docker-compose.yml" ]; }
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
    if [ -z "$CLIENT_TOKEN" ] && [ -n "${RELAY_CLIENT_TOKEN:-}" ]; then
      CLIENT_TOKEN="${RELAY_CLIENT_TOKEN}"
    fi
    HOST_ID="${RELAY_DEFAULT_HOST_ID:-$HOST_ID}"
    TLS_CERT="${TLS_CERT:-${RELAY_TLS_CERT:-}}"
    TLS_KEY="${TLS_KEY:-${RELAY_TLS_KEY:-}}"
    if [ -z "$TLS_MODE" ]; then
      if [ -n "${RELAY_TLS_CERT:-}" ]; then
        TLS_MODE="cert"
      elif [ -n "${RELAY_AUTOCERT_DOMAIN:-}" ]; then
        TLS_MODE="autocert"
      else
        TLS_MODE="none"
      fi
    fi
    ACME_HTTP_ADDR="${RELAY_AUTOCERT_HTTP_ADDR:-$ACME_HTTP_ADDR}"
    MAX_BODY_BYTES="${RELAY_MAX_BODY_BYTES:-$MAX_BODY_BYTES}"
    RATE_LIMIT_RPS="${RELAY_RATE_LIMIT_RPS:-$RATE_LIMIT_RPS}"
    RATE_LIMIT_BURST="${RELAY_RATE_LIMIT_BURST:-$RATE_LIMIT_BURST}"
    HEARTBEAT_SEC="${RELAY_HEARTBEAT_SEC:-$HEARTBEAT_SEC}"
    REQUEST_TIMEOUT_SEC="${RELAY_REQUEST_TIMEOUT_SEC:-$REQUEST_TIMEOUT_SEC}"
    GO_MEM_LIMIT="${UBMCP_GOMEMLIMIT:-$GO_MEM_LIMIT}"
    SYSTEMD_MEM_MAX="${UBMCP_MEM_MAX:-$SYSTEMD_MEM_MAX}"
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
    die "--tls autocert 需要提供 --domain <mcp.example.com>。"
  fi
  if [ "$TLS_MODE" = "cert" ] && { [ -z "$TLS_CERT" ] || [ -z "$TLS_KEY" ]; }; then
    die "--tls cert 需要同时提供 --tls-cert 和 --tls-key。"
  fi
  if [ -z "$LISTEN_ADDR" ]; then
    if [ "$TLS_MODE" = "none" ]; then
      LISTEN_ADDR="127.0.0.1:8080"
    else
      LISTEN_ADDR=":8443"
    fi
  fi
}

# ==================== 全参数交互式配置向导 ====================
run_interactive_wizard() {
  local is_reconfig="${1:-0}"
  echo "" >/dev/tty
  color "1;35" "============================================================" >/dev/tty
  if [ "$is_reconfig" = "1" ]; then
    color "1;35" "  Unity-Blender-MCP Relay — 交互式配置调整向导" >/dev/tty
  else
    color "1;35" "  Unity-Blender-MCP Relay — 交互式一键部署向导" >/dev/tty
  fi
  color "1;35" "  (直接按回车使用方括号 [] 中的默认值)" >/dev/tty
  color "1;35" "============================================================" >/dev/tty
  echo "" >/dev/tty

  # 1. 部署模式
  if [ "$is_reconfig" = "0" ]; then
    local mode_def="${MODE:-systemd}"
    local mode_choice=""
    printf "1) 选择部署模式:\n" >/dev/tty
    printf "   [1] systemd 静态单二进制（强烈推荐 1G 内存 VPS，零 Docker/Nginx/Caddy，约 15MB 内存）\n" >/dev/tty
    printf "   [2] docker  Docker Compose + Caddy 自动 HTTPS（适合 ≥2G 内存且 443 空闲）\n" >/dev/tty
    local def_num="1"
    [ "$mode_def" = "docker" ] && def_num="2"
    prompt_default "   请输入编号 (1/2)" "$def_num" mode_choice
    if [ "$mode_choice" = "2" ] || [ "$mode_choice" = "docker" ]; then
      MODE="docker"
    else
      MODE="systemd"
    fi
    echo "" >/dev/tty
  fi

  # 2. 域名
  prompt_default "2) 公网域名 (如 mcp.yourdomain.com；仅本机明文监听可留空)" "${DOMAIN}" DOMAIN
  echo "" >/dev/tty

  # 3. TLS 与端口配置
  if [ "$MODE" = "systemd" ]; then
    local tls_def="${TLS_MODE:-}"
    if [ -z "$tls_def" ]; then
      [ -n "$DOMAIN" ] && tls_def="autocert" || tls_def="none"
    fi
    printf "3) 选择原生 TLS 证书模式:\n" >/dev/tty
    printf "   [1] autocert — 内置 Let's Encrypt 自动签发/续签（需 80 端口空闲，不碰 443，DNS 建议关小黄云）\n" >/dev/tty
    printf "   [2] cert     — 复用已有 PEM 证书/Cloudflare 15年源证书（不占 80/443，支持开小黄云，续期自动热加载）\n" >/dev/tty
    printf "   [3] none     — 明文 HTTP（仅配合本机已有 Nginx/Caddy 反代）\n" >/dev/tty
    local t_def="1"
    [ "$tls_def" = "cert" ] && t_def="2"
    [ "$tls_def" = "none" ] && t_def="3"
    local t_choice=""
    prompt_default "   请输入编号 (1/2/3)" "$t_def" t_choice
    case "$t_choice" in
      1|autocert) TLS_MODE="autocert" ;;
      2|cert)     TLS_MODE="cert" ;;
      3|none)     TLS_MODE="none" ;;
      *)          TLS_MODE="$tls_def" ;;
    esac

    if [ "$TLS_MODE" = "autocert" ]; then
      while [ -z "$DOMAIN" ]; do
        prompt_default "   autocert 模式必须填写域名 (如 mcp.yourdomain.com)" "" DOMAIN
      done
      prompt_default "   ACME HTTP-01 验证监听地址" "${ACME_HTTP_ADDR:-:80}" ACME_HTTP_ADDR
    elif [ "$TLS_MODE" = "cert" ]; then
      while true; do
        prompt_default "   PEM 证书链文件路径 (fullchain.pem)" "${TLS_CERT}" TLS_CERT
        if [ -f "$TLS_CERT" ]; then break; fi
        warn "文件不存在: ${TLS_CERT}（如稍后放置可输入相同路径继续，或重新输入）" >/dev/tty
        if prompt_confirm "   仍然使用该路径继续吗？" "N"; then break; fi
      done
      while true; do
        prompt_default "   PEM 私钥文件路径 (privkey.pem)" "${TLS_KEY}" TLS_KEY
        if [ -f "$TLS_KEY" ]; then break; fi
        warn "文件不存在: ${TLS_KEY}" >/dev/tty
        if prompt_confirm "   仍然使用该路径继续吗？" "N"; then break; fi
      done
    fi

    local default_listen=":8443"
    [ "$TLS_MODE" = "none" ] && default_listen="127.0.0.1:8080"
    [ -n "$LISTEN_ADDR" ] && default_listen="$LISTEN_ADDR"
    echo "" >/dev/tty
    prompt_default "4) Relay 服务监听地址:端口（支持小黄云的 HTTPS 端口: 8443/2053/2083/2087/2096）" "$default_listen" LISTEN_ADDR
  else
    if prompt_confirm "3) 是否启动内置 Caddy 自动申请 443 端口 HTTPS？(选 N 仅暴露本机 HTTP 端口)" "Y"; then
      NO_CADDY="0"
      while [ -z "$DOMAIN" ]; do
        prompt_default "   Caddy 模式必须填写域名" "" DOMAIN
      done
    else
      NO_CADDY="1"
      prompt_default "   本机映射 HTTP 端口 (127.0.0.1:<port>)" "${DIRECT_PORT}" DIRECT_PORT
    fi
  fi
  echo "" >/dev/tty

  # 5. Host ID & Tokens
  prompt_default "5) 默认 Windows 工作站标识 (X-Host-Id)" "${HOST_ID}" HOST_ID

  local ht_hint="自动生成强随机"
  [ -n "$HOST_TOKEN" ] && ht_hint="保持当前: ${HOST_TOKEN:0:8}..."
  local ht_in=""
  tty_read "6) RELAY_HOST_TOKEN (宿主隧道密钥，回车=${ht_hint}，输入 auto 重新生成): " ht_in
  if [ "$ht_in" = "auto" ]; then
    HOST_TOKEN="$(gen_token)"
  elif [ -n "$ht_in" ]; then
    HOST_TOKEN="$ht_in"
  elif [ -z "$HOST_TOKEN" ]; then
    HOST_TOKEN="$(gen_token)"
  fi

  local ct_hint="自动生成强随机"
  [ -n "$CLIENT_TOKEN" ] && ct_hint="保持当前: ${CLIENT_TOKEN:0:8}..."
  [ "$CLIENT_TOKEN" = "none" ] && ct_hint="当前已留空（仅宿主校验）"
  local ct_in=""
  tty_read "7) RELAY_CLIENT_TOKEN (远程 MCP Bearer 密钥，回车=${ct_hint}，auto=重生成，none=留空): " ct_in
  if [ "$ct_in" = "auto" ]; then
    CLIENT_TOKEN="$(gen_token)"
  elif [ "$ct_in" = "none" ]; then
    CLIENT_TOKEN=""
  elif [ -n "$ct_in" ]; then
    CLIENT_TOKEN="$ct_in"
  elif [ -z "$CLIENT_TOKEN" ]; then
    CLIENT_TOKEN="$(gen_token)"
  fi
  echo "" >/dev/tty

  # 8. 高级参数（限流、体积上限、超时、内存上限、版本）
  if prompt_confirm "8) 是否调整高级参数（请求体上限/限流/心跳/超时/内存上限/版本号）？" "N"; then
    prompt_default "   安装目录" "${INSTALL_DIR}" INSTALL_DIR
    prompt_default "   发布版本 (latest 或如 v0.1.1)" "${VERSION}" VERSION
    prompt_default "   单次请求体上限字节 (20971520 = 20MiB)" "${MAX_BODY_BYTES}" MAX_BODY_BYTES
    prompt_default "   单 IP 速率限制 (RPS)" "${RATE_LIMIT_RPS}" RATE_LIMIT_RPS
    prompt_default "   单 IP 突发容量 (Burst)" "${RATE_LIMIT_BURST}" RATE_LIMIT_BURST
    prompt_default "   心跳间隔秒数 (Heartbeat)" "${HEARTBEAT_SEC}" HEARTBEAT_SEC
    prompt_default "   单次转发总超时秒数" "${REQUEST_TIMEOUT_SEC}" REQUEST_TIMEOUT_SEC
    if [ "$MODE" = "systemd" ]; then
      prompt_default "   Go 软内存上限 (GOMEMLIMIT)" "${GO_MEM_LIMIT}" GO_MEM_LIMIT
      prompt_default "   systemd 硬内存上限 (MemoryMax)" "${SYSTEMD_MEM_MAX}" SYSTEMD_MEM_MAX
    fi
    echo "" >/dev/tty
  fi

  # 9. 确认清单
  color "1;36" "---------------- 配置确认清单 ----------------" >/dev/tty
  printf "  部署模式:        %s\n" "$MODE" >/dev/tty
  printf "  安装目录:        %s\n" "$INSTALL_DIR" >/dev/tty
  printf "  版本:            %s\n" "$VERSION" >/dev/tty
  printf "  公网域名:        %s\n" "${DOMAIN:-(未设置)}" >/dev/tty
  if [ "$MODE" = "systemd" ]; then
    printf "  TLS 模式:        %s\n" "$TLS_MODE" >/dev/tty
    [ "$TLS_MODE" = "autocert" ] && printf "  ACME 端口:       %s\n" "$ACME_HTTP_ADDR" >/dev/tty
    [ "$TLS_MODE" = "cert" ] && printf "  证书 / 私钥:     %s | %s\n" "$TLS_CERT" "$TLS_KEY" >/dev/tty
    printf "  监听地址:        %s\n" "$LISTEN_ADDR" >/dev/tty
    printf "  内存限制:        GOMEMLIMIT=%s / MemoryMax=%s\n" "$GO_MEM_LIMIT" "$SYSTEMD_MEM_MAX" >/dev/tty
  else
    printf "  内置 Caddy:      %s\n" "$([ "$NO_CADDY" = "0" ] && echo "开启 (80/443)" || echo "关闭 (127.0.0.1:${DIRECT_PORT})")" >/dev/tty
  fi
  printf "  默认 Host ID:    %s\n" "$HOST_ID" >/dev/tty
  printf "  Host Token:      %s...\n" "${HOST_TOKEN:0:10}" >/dev/tty
  printf "  Client Token:    %s\n" "$([ -n "$CLIENT_TOKEN" ] && echo "${CLIENT_TOKEN:0:10}..." || echo "(留空，仅由宿主校验)")" >/dev/tty
  printf "  限流与上限:      MaxBody=%sB, RPS=%s, Burst=%s, HB=%ss, Timeout=%ss\n" \
    "$MAX_BODY_BYTES" "$RATE_LIMIT_RPS" "$RATE_LIMIT_BURST" "$HEARTBEAT_SEC" "$REQUEST_TIMEOUT_SEC" >/dev/tty
  color "1;36" "----------------------------------------------" >/dev/tty

  if ! prompt_confirm "确认应用以上配置并执行？" "Y"; then
    warn "已取消操作。"
    exit 0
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
    die "无法从 GitHub API 获取最新版本号，请使用 --version v0.1.1 手动指定。"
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
  local ct_out="$CLIENT_TOKEN"
  [ "$ct_out" = "none" ] && ct_out=""

  mkdir -p "${INSTALL_DIR}" "${INSTALL_DIR}/certs"
  umask 077
  cat > "${INSTALL_DIR}/.env" <<EOF
# Managed by ubmcp-relay (Unity-Blender-MCP Relay)
RELAY_DOMAIN=${DOMAIN}
RELAY_IMAGE=${GHCR_IMAGE}:${image_tag}
RELAY_LISTEN_ADDR=${listen_val}
RELAY_HOST_TOKEN=${HOST_TOKEN}
RELAY_CLIENT_TOKEN=${ct_out}
RELAY_DEFAULT_HOST_ID=${HOST_ID}
RELAY_AUTOCERT_DOMAIN=${autocert_domain}
RELAY_AUTOCERT_CACHE_DIR=${INSTALL_DIR}/certs
RELAY_AUTOCERT_HTTP_ADDR=${ACME_HTTP_ADDR}
RELAY_TLS_CERT=${cert_val}
RELAY_TLS_KEY=${key_val}
RELAY_MAX_BODY_BYTES=${MAX_BODY_BYTES}
RELAY_RATE_LIMIT_RPS=${RATE_LIMIT_RPS}
RELAY_RATE_LIMIT_BURST=${RATE_LIMIT_BURST}
RELAY_HEARTBEAT_SEC=${HEARTBEAT_SEC}
RELAY_REQUEST_TIMEOUT_SEC=${REQUEST_TIMEOUT_SEC}
UBMCP_GOMEMLIMIT=${GO_MEM_LIMIT}
UBMCP_MEM_MAX=${SYSTEMD_MEM_MAX}
EOF
  chmod 600 "${INSTALL_DIR}/.env"
}

write_systemd_unit() {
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
Environment="GOMEMLIMIT=${GO_MEM_LIMIT}"
EnvironmentFile=${INSTALL_DIR}/.env
ExecStart=${INSTALL_DIR}/relay
Restart=always
RestartSec=3
LimitNOFILE=65536
MemoryMax=${SYSTEMD_MEM_MAX}
AmbientCapabilities=CAP_NET_BIND_SERVICE
CapabilityBoundingSet=CAP_NET_BIND_SERVICE
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=${INSTALL_DIR}/certs

[Install]
WantedBy=multi-user.target
EOF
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
  ok "Relay 服务端已就绪！请将以下配置填入 Windows 端 host/config.toml（或 Dear ImGui Settings 页）："
  cat <<EOF
------------------------------------------------------------
[server]
bearer_token = "${CLIENT_TOKEN:-<你的宿主自定义BearerToken>}"

[tunnel]
mode = "relay"

[tunnel.relay]
ws_url = "${ws_url}"
public_url = "${pub_url}"
host_token = "${HOST_TOKEN}"
host_id = "${HOST_ID}"
heartbeat_sec = ${HEARTBEAT_SEC}.0
------------------------------------------------------------
远程 MCP Client 地址:   ${pub_url}
Authorization 请求头:   Bearer ${CLIENT_TOKEN:-<与宿主bearer_token一致>}
健康检查地址:           https://${host_part}${port_suffix}/healthz
日常管理命令:           sudo ubmcp-relay  (交互菜单) / sudo ubmcp-relay config (修改配置)
EOF
  if [ "$MODE" = "systemd" ] && [ "$TLS_MODE" = "autocert" ]; then
    local p
    p="$(extract_port "$LISTEN_ADDR")"
    warn "请确认安全组/防火墙已放行 TCP 80（ACME 证书验签）和 TCP ${p}（HTTPS/WSS），且 ${DOMAIN} 已解析到此 VPS IP（建议关闭 Cloudflare 小黄云）。"
  fi
}

ensure_docker() {
  if ! command -v docker >/dev/null 2>&1; then
    info "未检测到 Docker，正在通过 get.docker.com 安装..."
    curl -fsSL https://get.docker.com | sh
    systemctl enable --now docker || true
  fi
  if ! docker compose version >/dev/null 2>&1; then
    die "需要 Docker Compose 插件 ('docker compose')。"
  fi
}

write_docker_files() {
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
}

install_docker_mode() {
  ensure_docker
  if [ "$NO_CADDY" = "0" ] && [ -z "$DOMAIN" ]; then
    die "--mode docker 需要提供 --domain <mcp.example.com>（或加 --no-caddy 仅暴露本机 HTTP 端口）。"
  fi

  local img_tag="latest"
  [ "$VERSION" != "latest" ] && img_tag="${VERSION#v}"

  write_env_file ":8080" "$img_tag"
  echo "docker" > "${INSTALL_DIR}/.deploy_mode"
  write_docker_files

  info "正在拉取 ${GHCR_IMAGE}:${img_tag} 并启动容器..."
  (cd "${INSTALL_DIR}" && docker compose pull && docker compose up -d --force-recreate)
  sleep 2
  docker exec unity-blender-mcp-relay wget -qO- http://127.0.0.1:8080/healthz && echo "" || warn "容器仍在启动，可运行 'sudo ubmcp-relay logs' 查看。"
}

install_systemd_mode() {
  local skip_download="${1:-0}"
  local tag="${VERSION}"
  if [ "$skip_download" = "0" ] || [ ! -x "${INSTALL_DIR}/relay" ]; then
    local arch tarball url sums_url tmpdir
    arch="$(detect_arch)"
    tag="$(resolve_latest_tag)"
    tarball="unity-blender-mcp-relay-linux-${arch}.tar.gz"
    url="https://github.com/${REPO}/releases/download/${tag}/${tarball}"
    sums_url="https://github.com/${REPO}/releases/download/${tag}/SHA256SUMS.txt"

    tmpdir="$(mktemp -d)"
    trap 'rm -rf "$tmpdir"' EXIT

    info "正在下载 ${tarball} (${tag})..."
    curl -fsSL "$url" -o "${tmpdir}/${tarball}"
    if curl -fsSL "$sums_url" -o "${tmpdir}/SHA256SUMS.txt" 2>/dev/null; then
      info "正在校验 SHA256..."
      (cd "$tmpdir" && grep " ${tarball}\$" SHA256SUMS.txt | sha256sum -c -)
    else
      warn "未找到 SHA256SUMS.txt，跳过校验。"
    fi

    mkdir -p "${INSTALL_DIR}" "${INSTALL_DIR}/certs"
    tar -xzf "${tmpdir}/${tarball}" -C "${tmpdir}"
    install -m 0755 "${tmpdir}/relay" "${INSTALL_DIR}/relay"
  fi

  if ! id -u relay >/dev/null 2>&1; then
    useradd --system --no-create-home --shell /usr/sbin/nologin relay
  fi

  write_env_file "${LISTEN_ADDR}" "${tag#v}"
  echo "systemd" > "${INSTALL_DIR}/.deploy_mode"
  chown -R relay:relay "${INSTALL_DIR}"
  chmod 600 "${INSTALL_DIR}/.env"
  chmod 700 "${INSTALL_DIR}/certs"

  write_systemd_unit
  systemctl daemon-reload
  systemctl enable --now unity-blender-mcp-relay
  systemctl restart unity-blender-mcp-relay
  sleep 1

  if [ "$TLS_MODE" = "none" ]; then
    local probe_addr="${LISTEN_ADDR}"
    [[ "$probe_addr" == :* ]] && probe_addr="127.0.0.1${probe_addr}"
    info "正在探测 http://${probe_addr}/healthz ..."
    curl -fsS --max-time 5 "http://${probe_addr}/healthz" && echo "" || warn "服务仍在启动，可运行 'sudo ubmcp-relay logs' 查看。"
  else
    local p
    p="$(extract_port "$LISTEN_ADDR")"
    info "正在探测 https://${DOMAIN}:${p}/healthz（首次 ACME 申请证书约需 5 秒）..."
    curl -fsS --max-time 15 "https://${DOMAIN}:${p}/healthz" && echo "" || warn "HTTPS 暂未连通（请检查域名 A 记录与 TCP 80/${p} 防火墙，或运行 'sudo ubmcp-relay logs' 排查）。"
  fi
}

cmd_install_or_update() {
  require_root
  load_existing_env
  detect_existing_mode

  # 交互式安装触发条件：CMD=install 且允许交互且未传 --yes
  if [ "$CMD" = "install" ] && can_prompt; then
    run_interactive_wizard 0
  fi

  resolve_tls_defaults
  [ -z "$HOST_TOKEN" ] && HOST_TOKEN="$(gen_token)"
  if [ "$CLIENT_TOKEN" = "none" ]; then
    CLIENT_TOKEN=""
  elif [ -z "$CLIENT_TOKEN" ] && [ ! -f "${INSTALL_DIR}/.env" ]; then
    CLIENT_TOKEN="$(gen_token)"
  fi

  info "执行 ${CMD} (mode=${MODE}, tls=${TLS_MODE}, listen=${LISTEN_ADDR}, dir=${INSTALL_DIR}, version=${VERSION})"
  if [ "$MODE" = "docker" ]; then
    install_docker_mode
  elif [ "$MODE" = "systemd" ]; then
    install_systemd_mode 0
  else
    die "无效的 --mode '${MODE}'，请使用 systemd 或 docker。"
  fi

  save_self_cli
  print_windows_snippet
}

cmd_config() {
  require_root
  if ! is_installed; then
    warn "未检测到已安装的 Relay，转为全新安装向导..."
    CMD="install"
    cmd_install_or_update
    return
  fi
  load_existing_env
  detect_existing_mode
  if ! can_prompt; then
    die "config 命令需要交互式终端 (/dev/tty)。"
  fi
  run_interactive_wizard 1
  resolve_tls_defaults
  if [ "$MODE" = "docker" ]; then
    install_docker_mode
  else
    install_systemd_mode 1
  fi
  print_windows_snippet
}

cmd_show_config() {
  if [ ! -f "${INSTALL_DIR}/.env" ]; then
    die "未找到配置文件 ${INSTALL_DIR}/.env，请先安装。"
  fi
  load_existing_env
  detect_existing_mode
  resolve_tls_defaults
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
  info "正在轮换 RELAY_HOST_TOKEN 与 RELAY_CLIENT_TOKEN..."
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
  if can_prompt; then
    if ! prompt_confirm "确定要彻底卸载 Unity-Blender-MCP Relay 并删除 ${INSTALL_DIR} 吗？" "N"; then
      info "已取消卸载。"
      exit 0
    fi
  fi
  warn "正在卸载 Unity-Blender-MCP Relay (${MODE})..."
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
  ok "卸载完成。"
}

cmd_menu() {
  if ! can_prompt; then
    usage; exit 0
  fi
  echo "" >/dev/tty
  color "1;35" "====== Unity-Blender-MCP Relay 管理菜单 (ubmcp-relay) ======" >/dev/tty
  printf "  [1] 交互式修改配置并重启 (config)\n" >/dev/tty
  printf "  [2] 查看运行状态与 /healthz (status)\n" >/dev/tty
  printf "  [3] 查看实时日志 (logs)\n" >/dev/tty
  printf "  [4] 查看 Windows 宿主配置片段 (show-config)\n" >/dev/tty
  printf "  [5] 升级到最新版本 (update)\n" >/dev/tty
  printf "  [6] 轮换 Host & Client Token (rotate-tokens)\n" >/dev/tty
  printf "  [7] 全新安装 / 重新安装 (install)\n" >/dev/tty
  printf "  [8] 彻底卸载 (uninstall)\n" >/dev/tty
  printf "  [0] 退出\n" >/dev/tty
  color "1;35" "============================================================" >/dev/tty
  local pick=""
  tty_read "请选择操作 [0-8]: " pick
  case "$pick" in
    1) cmd_config ;;
    2) cmd_status ;;
    3) cmd_logs ;;
    4) cmd_show_config ;;
    5) CMD="update"; NON_INTERACTIVE="1"; cmd_install_or_update ;;
    6) cmd_rotate_tokens ;;
    7) CMD="install"; cmd_install_or_update ;;
    8) cmd_uninstall ;;
    0|"") exit 0 ;;
    *) die "无效选项: $pick" ;;
  esac
}

# 未指定子命令时自动判断：已安装且无额外参数 -> 打开运维菜单；否则 -> 进入交互式安装
if [ -z "$CMD" ]; then
  if [ "$ARGS_PASSED" -eq 0 ] && is_installed && can_prompt; then
    CMD="menu"
  else
    CMD="install"
  fi
fi

case "$CMD" in
  menu)           cmd_menu ;;
  install|update) cmd_install_or_update ;;
  config)         cmd_config ;;
  show-config)    cmd_show_config ;;
  status)         cmd_status ;;
  logs)           cmd_logs ;;
  rotate-tokens)  cmd_rotate_tokens ;;
  uninstall)      cmd_uninstall ;;
esac
