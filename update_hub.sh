#!/usr/bin/env bash
# Agent Hub 一键无冲突同步上游框架脚本（macOS / Linux，兼容 Bash 3.2）
# 说明：
#   1. 从上游 GitHub 仓库增量更新公共框架与通用技能（含上游未来新增的通用技能）；
#   2. 自动识别环境变量与 macOS 系统代理，支持 --proxy 与超时保护；Git 失败时自动降级为 HTTPS ZIP 下载；
#   3. 严格保护本机个人数据：绝不碰任何个人课题目录、绝不覆盖 _shared/、绝不复活已自动清理的 check_env.*；
#   4. 同步完成后自动重跑 link_skills.sh，确保新增技能与钩子即时在所有 AI 客户端生效。
set -euo pipefail

REPO_URL="https://github.com/xk2992865977-ui/agent-hub-starter"
BRANCH="main"
LOCAL_SOURCE=""
PROXY_ARG=""
TIMEOUT_SEC="45"
DRY_RUN=0
NO_LINK=0
ROLLBACK=0

require_arg_value() {
  if [[ "$1" -lt 2 ]]; then
    echo "[错误] 参数 $2 缺少值。" >&2
    exit 2
  fi
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --repo)
      require_arg_value $# "$1"
      REPO_URL="$2"; shift 2 ;;
    --branch)
      require_arg_value $# "$1"
      BRANCH="$2"; shift 2 ;;
    --local-source)
      require_arg_value $# "$1"
      LOCAL_SOURCE="$2"; shift 2 ;;
    --proxy)
      require_arg_value $# "$1"
      PROXY_ARG="$2"; shift 2 ;;
    --timeout)
      require_arg_value $# "$1"
      TIMEOUT_SEC="$2"; shift 2 ;;
    --dry-run)
      DRY_RUN=1; shift ;;
    --rollback)
      ROLLBACK=1; shift ;;
    --no-link)
      NO_LINK=1; shift ;;
    -h|--help)
      echo "用法: ./update_hub.sh [--repo URL] [--branch main] [--proxy URL] [--timeout SEC] [--local-source DIR_OR_ZIP] [--dry-run] [--rollback] [--no-link]"
      exit 0 ;;
    *)
      echo "[错误] 未知参数: $1" >&2; exit 2 ;;
  esac
done

case "$TIMEOUT_SEC" in
  ''|0*|*[!0-9]*)
    echo "[错误] --timeout 必须为正整数（秒），当前为: $TIMEOUT_SEC" >&2
    exit 2 ;;
esac

HUB_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ ! -f "$HUB_ROOT/AGENTS.md" ]]; then
  echo "[错误] 未在 $HUB_ROOT 找到 AGENTS.md，请在 agent-hub 根目录内运行本脚本。" >&2
  exit 1
fi

echo "============================================================"
echo "  Agent Hub 上游框架一键同步（保护个人课题与 _shared/）"
echo "============================================================"
if [[ "$DRY_RUN" -eq 1 ]]; then
  echo "  [预演模式 --dry-run] 仅对比差异，不修改任何本地文件。"
fi

TMP_ROOT=""
cleanup() {
  if [[ -n "$TMP_ROOT" && -d "$TMP_ROOT" ]]; then
    rm -rf -- "$TMP_ROOT"
  fi
}
trap cleanup EXIT

PYTHON=python3
if ! "$PYTHON" -B -c "import sys" >/dev/null 2>&1; then
  PYTHON=python
fi
if ! "$PYTHON" -B -c "import sys" >/dev/null 2>&1; then
  echo "[错误] 未检测到可用的 Python 3（python3 / python）。" >&2
  exit 1
fi

normalize_proxy_url() {
  local raw="$1"
  raw="${raw#"${raw%%[![:space:]]*}"}"
  raw="${raw%"${raw##*[![:space:]]}"}"
  if [[ -z "$raw" ]]; then
    printf '%s' ""
    return
  fi
  case "$raw" in
    *://*) ;;
    *) raw="http://$raw" ;;
  esac
  printf '%s' "${raw%/}"
}

mask_proxy_url() {
  printf '%s' "$1" | sed 's#://[^/@]*@#://***@#'
}

is_loopback_url() {
  local host
  host="$(printf '%s' "$1" | sed -e 's#^[a-zA-Z0-9+.-]*://##' -e 's#/.*##' -e 's#^[^@]*@##' | tr '[:upper:]' '[:lower:]')"
  case "$host" in
    127.0.0.1|127.0.0.1:*|localhost|localhost:*|"[::1]"|"[::1]":*)
      return 0 ;;
    *)
      return 1 ;;
  esac
}

detect_macos_proxy() {
  if [[ "$(uname -s 2>/dev/null || true)" != "Darwin" ]] || ! command -v scutil >/dev/null 2>&1; then
    return
  fi
  scutil --proxy 2>/dev/null | awk '
    $1 == "HTTPSEnable" && $3 == "1" { https_en=1 }
    $1 == "HTTPSProxy" { https_host=$3 }
    $1 == "HTTPSPort" { https_port=$3 }
    $1 == "HTTPEnable" && $3 == "1" { http_en=1 }
    $1 == "HTTPProxy" { http_host=$3 }
    $1 == "HTTPPort" { http_port=$3 }
    $1 == "SOCKSEnable" && $3 == "1" { socks_en=1 }
    $1 == "SOCKSProxy" { socks_host=$3 }
    $1 == "SOCKSPort" { socks_port=$3 }
    END {
      if (https_en && https_host != "" && https_port != "") {
        printf "http://%s:%s", https_host, https_port
      } else if (http_en && http_host != "" && http_port != "") {
        printf "http://%s:%s", http_host, http_port
      } else if (socks_en && socks_host != "" && socks_port != "") {
        printf "socks5h://%s:%s", socks_host, socks_port
      }
    }
  '
}

PROXY_URL=""
PROXY_SOURCE=""
ENV_PROXY_NAME=""
resolve_effective_proxy() {
  local target_url="$1"
  if [[ -n "$PROXY_ARG" ]]; then
    PROXY_URL="$(normalize_proxy_url "$PROXY_ARG")"
    PROXY_SOURCE="参数 --proxy"
    return
  fi
  if is_loopback_url "$target_url"; then
    return
  fi
  local name val=""
  for name in HTTPS_PROXY https_proxy ALL_PROXY all_proxy HTTP_PROXY http_proxy; do
    eval "val=\${$name:-}"
    if [[ -n "$val" ]]; then
      ENV_PROXY_NAME="$name"
      return
    fi
  done
  val="$(detect_macos_proxy || true)"
  if [[ -n "$val" ]]; then
    PROXY_URL="$(normalize_proxy_url "$val")"
    PROXY_SOURCE="macOS 系统代理"
  fi
}

extract_zip() {
  local zip_file="$1"
  local extract_dir="$2"
  mkdir -p "$extract_dir"
  if command -v unzip >/dev/null 2>&1; then
    unzip -q "$zip_file" -d "$extract_dir"
  else
    "$PYTHON" -B -c "import sys, zipfile; zipfile.ZipFile(sys.argv[1]).extractall(sys.argv[2])" "$zip_file" "$extract_dir"
  fi
}

resolve_extracted_root() {
  local extract_dir="$1"
  if [[ -f "$extract_dir/hub-release.json" || -f "$extract_dir/AGENTS.md" ]]; then
    printf '%s' "$extract_dir"
    return
  fi
  local manifest_match="" manifest_count=0
  local agents_match="" agents_count=0
  local any_match="" any_count=0
  local d base
  for d in "$extract_dir"/*/; do
    [[ -d "$d" ]] || continue
    d="${d%/}"
    base="$(basename "$d")"
    [[ "$base" == "__MACOSX" ]] && continue
    any_match="$d"
    any_count=$((any_count + 1))
    if [[ -f "$d/hub-release.json" ]]; then
      manifest_match="$d"
      manifest_count=$((manifest_count + 1))
    fi
    if [[ -f "$d/AGENTS.md" ]]; then
      agents_match="$d"
      agents_count=$((agents_count + 1))
    fi
  done
  if [[ "$manifest_count" -eq 1 ]]; then
    printf '%s' "$manifest_match"
  elif [[ "$agents_count" -eq 1 ]]; then
    printf '%s' "$agents_match"
  elif [[ "$any_count" -eq 1 ]]; then
    printf '%s' "$any_match"
  else
    printf '%s' "$extract_dir"
  fi
}

ARGS=(-B -X utf8 "$HUB_ROOT/hub-sync/upgrade.py" --root "$HUB_ROOT")
if [[ "$DRY_RUN" -eq 1 ]]; then ARGS+=(--dry-run); fi
if [[ "$ROLLBACK" -eq 1 ]]; then
  ARGS+=(--rollback)
else
  SRC_ROOT=""
  if [[ -n "$LOCAL_SOURCE" ]]; then
    if [[ -d "$LOCAL_SOURCE" ]]; then
      SRC_ROOT="$(cd "$LOCAL_SOURCE" && pwd)"
      echo ">>> 使用本地上游目录：$SRC_ROOT"
    elif [[ -f "$LOCAL_SOURCE" ]]; then
      case "$LOCAL_SOURCE" in
        *.zip|*.ZIP)
          TMP_ROOT="$(mktemp -d)"
          echo ">>> 使用本地压缩包：$LOCAL_SOURCE"
          extract_zip "$LOCAL_SOURCE" "$TMP_ROOT/extracted"
          SRC_ROOT="$(resolve_extracted_root "$TMP_ROOT/extracted")"
          ;;
        *)
          echo "[错误] 不支持的 --local-source 文件格式（仅支持目录或 .zip 压缩包）：$LOCAL_SOURCE" >&2
          exit 1 ;;
      esac
    else
      echo "[错误] 本地来源不存在：$LOCAL_SOURCE" >&2
      exit 1
    fi
  else
    TMP_ROOT="$(mktemp -d)"
    REPO_CLEAN="${REPO_URL%/}"
    REPO_CLEAN="${REPO_CLEAN%.git}"

    resolve_effective_proxy "${REPO_CLEAN}.git"
    if [[ -n "$PROXY_URL" ]]; then
      echo ">>> 已应用代理 ($PROXY_SOURCE)：$(mask_proxy_url "$PROXY_URL")"
    elif [[ -n "$ENV_PROXY_NAME" ]]; then
      echo ">>> 检测到环境变量 $ENV_PROXY_NAME，将由 git/curl 原生读取。"
    fi

    GIT_OK=0
    GIT_ERR=""
    if command -v git >/dev/null 2>&1; then
      LOW_SPEED_TIME="$TIMEOUT_SEC"
      [[ "$LOW_SPEED_TIME" -gt 20 ]] && LOW_SPEED_TIME=20
      [[ "$LOW_SPEED_TIME" -lt 1 ]] && LOW_SPEED_TIME=1
      GIT_ARGS=(-c http.lowSpeedLimit=1024 -c "http.lowSpeedTime=$LOW_SPEED_TIME")
      if [[ -n "$PROXY_URL" ]]; then
        GIT_ARGS+=(-c "http.proxy=$PROXY_URL" -c "https.proxy=$PROXY_URL")
      fi
      GIT_ARGS+=(clone --depth 1 --branch "$BRANCH" "${REPO_CLEAN}.git" "$TMP_ROOT/repo")

      TIMEOUT_CMD=""
      if command -v timeout >/dev/null 2>&1 && timeout 1 true </dev/null >/dev/null 2>&1; then
        TIMEOUT_CMD="timeout"
      elif command -v gtimeout >/dev/null 2>&1 && gtimeout 1 true </dev/null >/dev/null 2>&1; then
        TIMEOUT_CMD="gtimeout"
      fi

      echo ">>> 正在通过 Git 拉取最新上游 ($REPO_CLEAN @ $BRANCH，超时 ${TIMEOUT_SEC}s)..."
      GIT_RC=0
      if [[ -n "$TIMEOUT_CMD" ]]; then
        if GIT_TERMINAL_PROMPT=0 "$TIMEOUT_CMD" "$TIMEOUT_SEC" git "${GIT_ARGS[@]}"; then
          GIT_OK=1
        else
          GIT_RC=$?
        fi
      else
        if GIT_TERMINAL_PROMPT=0 git "${GIT_ARGS[@]}"; then
          GIT_OK=1
        else
          GIT_RC=$?
        fi
      fi

      if [[ "$GIT_OK" -eq 1 ]]; then
        SRC_ROOT="$TMP_ROOT/repo"
      else
        rm -rf -- "$TMP_ROOT/repo"
        if [[ "$GIT_RC" -eq 124 ]]; then
          GIT_ERR="超时（>${TIMEOUT_SEC}s）"
        else
          GIT_ERR="退出码 ${GIT_RC}"
        fi
        echo "[提示] Git 拉取失败（$GIT_ERR），自动切换为 HTTPS 压缩包下载..." >&2
      fi
    fi

    if [[ "$GIT_OK" -eq 0 ]]; then
      ZIP_URL="${REPO_CLEAN}/archive/refs/heads/${BRANCH}.zip"
      ZIP_FILE="$TMP_ROOT/upstream.zip"
      CONNECT_TIMEOUT="$TIMEOUT_SEC"
      [[ "$CONNECT_TIMEOUT" -gt 15 ]] && CONNECT_TIMEOUT=15
      if command -v git >/dev/null 2>&1; then
        echo ">>> 正在通过 HTTPS 下载最新压缩包 ($ZIP_URL，超时 ${TIMEOUT_SEC}s)..."
      else
        echo ">>> 本机未安装 Git，改用 HTTPS 下载最新压缩包 ($ZIP_URL)..."
      fi

      ZIP_OK=0
      if command -v curl >/dev/null 2>&1; then
        CURL_ARGS=(-fSL --connect-timeout "$CONNECT_TIMEOUT" --max-time "$TIMEOUT_SEC")
        if [[ -n "$PROXY_URL" ]]; then
          CURL_ARGS+=(--proxy "$PROXY_URL")
        fi
        if curl "${CURL_ARGS[@]}" "$ZIP_URL" -o "$ZIP_FILE"; then
          ZIP_OK=1
        fi
      elif command -v wget >/dev/null 2>&1; then
        WGET_ARGS=(-q --tries=2 "--timeout=$TIMEOUT_SEC" -O "$ZIP_FILE")
        if [[ -n "$PROXY_URL" ]]; then
          if env "http_proxy=$PROXY_URL" "https_proxy=$PROXY_URL" wget "${WGET_ARGS[@]}" "$ZIP_URL"; then
            ZIP_OK=1
          fi
        else
          if wget "${WGET_ARGS[@]}" "$ZIP_URL"; then
            ZIP_OK=1
          fi
        fi
      else
        if "$PYTHON" -B -c '
import sys, urllib.request
url, dst, proxy, timeout = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4])
handlers = []
if proxy:
    handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
opener = urllib.request.build_opener(*handlers)
with opener.open(url, timeout=timeout) as resp, open(dst, "wb") as out:
    out.write(resp.read())
' "$ZIP_URL" "$ZIP_FILE" "$PROXY_URL" "$TIMEOUT_SEC"; then
          ZIP_OK=1
        fi
      fi

      if [[ "$ZIP_OK" -eq 1 ]] && extract_zip "$ZIP_FILE" "$TMP_ROOT/extracted"; then
        SRC_ROOT="$(resolve_extracted_root "$TMP_ROOT/extracted")"
      else
        echo "[错误] 无法拉取上游更新。" >&2
        if [[ -n "$GIT_ERR" ]]; then
          echo "  - Git 拉取：$GIT_ERR" >&2
        fi
        echo "  - HTTPS ZIP 下载失败（$ZIP_URL）" >&2
        if [[ -n "$PROXY_URL" ]]; then
          echo "  - 当前代理 ($PROXY_SOURCE)：$(mask_proxy_url "$PROXY_URL")" >&2
        fi
        echo "可尝试以下任一方式：" >&2
        echo "  1) 手动指定本机代理端口：./update_hub.sh --proxy http://127.0.0.1:7890" >&2
        echo "  2) 离线下载 Release 压缩包后本地升级：./update_hub.sh --local-source /path/to/agent-hub-starter.zip" >&2
        exit 1
      fi
    fi
  fi

  ARGS+=(--source "$SRC_ROOT")
fi

"$PYTHON" "${ARGS[@]}"
if [[ "$DRY_RUN" -eq 1 ]]; then exit 0; fi

if [[ "$NO_LINK" -eq 0 && -f "$HUB_ROOT/link_skills.sh" ]]; then
  echo ""
  echo ">>> 正在刷新 AI 客户端技能挂载与极速钩子..."
  chmod +x "$HUB_ROOT/link_skills.sh"
  "$HUB_ROOT/link_skills.sh"
fi

LEGACY_FOUND=""
check_legacy_dir() {
  local old_rel="$1"
  local new_rel="$2"
  if [[ -d "$HUB_ROOT/$old_rel" && -d "$HUB_ROOT/$new_rel" && ! -f "$HUB_ROOT/$old_rel/PROGRESS.md" ]]; then
    if [[ -z "$LEGACY_FOUND" ]]; then
      LEGACY_FOUND="$old_rel -> $new_rel"
    else
      LEGACY_FOUND="$LEGACY_FOUND; $old_rel -> $new_rel"
    fi
  fi
}
check_legacy_dir "paper-reading" "_tools/core/paper-reading"
check_legacy_dir "group-meeting-ppt" "_tools/core/group-meeting-ppt"
check_legacy_dir "plasmid-cloning" "_tools/core/plasmid-cloning"
check_legacy_dir "sangon-kbseq" "_tools/core/sequencing-order"
check_legacy_dir "_tools/core/sangon-kbseq" "_tools/core/sequencing-order"
if [[ -n "$LEGACY_FOUND" ]]; then
  echo ""
  echo "[迁移提示] 以下旧版工具目录已升级/更名至新路径（全局仅常驻 hub-sync 单入口）：$LEGACY_FOUND"
  echo "  确认旧目录内无你的私改文件后，可手动删除这些旧目录（避免与新版重复展示）。"
fi

echo ""
echo "✅ 框架事务已处理。你的个人课题、_shared/ 与 _tools/pro|custom 均已完整保留。"
