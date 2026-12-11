#!/usr/bin/env bash
# Agent Hub 一键无冲突同步上游框架脚本（macOS / Linux，兼容 Bash 3.2）
# 说明：
#   1. 从上游 GitHub 仓库增量更新公共框架与通用技能（含上游未来新增的通用技能）；
#   2. 严格保护本机个人数据：绝不碰任何个人课题目录、绝不覆盖 _shared/、绝不复活已自动清理的 check_env.*；
#   3. 同步完成后自动重跑 link_skills.sh，确保新增技能与钩子即时在所有 AI 客户端生效。
set -euo pipefail

REPO_URL="https://github.com/xk2992865977-ui/agent-hub-starter"
BRANCH="main"
LOCAL_SOURCE=""
DRY_RUN=0
NO_LINK=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --repo)
      REPO_URL="$2"; shift 2 ;;
    --branch)
      BRANCH="$2"; shift 2 ;;
    --local-source)
      LOCAL_SOURCE="$2"; shift 2 ;;
    --dry-run)
      DRY_RUN=1; shift ;;
    --no-link)
      NO_LINK=1; shift ;;
    -h|--help)
      echo "用法: ./update_hub.sh [--repo URL] [--branch main] [--dry-run] [--no-link] [--local-source DIR]"
      exit 0 ;;
    *)
      echo "[错误] 未知参数: $1" >&2; exit 2 ;;
  esac
done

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

SRC_ROOT=""
if [[ -n "$LOCAL_SOURCE" ]]; then
  SRC_ROOT="$(cd "$LOCAL_SOURCE" && pwd)"
  echo ">>> 使用本地上游目录：$SRC_ROOT"
else
  TMP_ROOT="$(mktemp -d)"
  REPO_CLEAN="${REPO_URL%/}"
  REPO_CLEAN="${REPO_CLEAN%.git}"
  if command -v git >/dev/null 2>&1; then
    echo ">>> 正在通过 Git 拉取最新上游 ($REPO_CLEAN @ $BRANCH)..."
    git clone --depth 1 --branch "$BRANCH" "${REPO_CLEAN}.git" "$TMP_ROOT/repo"
    SRC_ROOT="$TMP_ROOT/repo"
  elif command -v curl >/dev/null 2>&1 && command -v unzip >/dev/null 2>&1; then
    ZIP_URL="${REPO_CLEAN}/archive/refs/heads/${BRANCH}.zip"
    echo ">>> 本机未安装 Git，改用 curl 下载最新压缩包 ($ZIP_URL)..."
    curl -fSL "$ZIP_URL" -o "$TMP_ROOT/upstream.zip"
    mkdir -p "$TMP_ROOT/extracted"
    unzip -q "$TMP_ROOT/upstream.zip" -d "$TMP_ROOT/extracted"
    FIRST_DIR=""
    for d in "$TMP_ROOT/extracted"/*/; do
      [[ -d "$d" ]] && FIRST_DIR="${d%/}" && break
    done
    SRC_ROOT="${FIRST_DIR:-$TMP_ROOT/extracted}"
  else
    echo "[错误] 需要安装 git 或 curl+unzip 才能拉取上游更新。" >&2
    exit 1
  fi
fi

if [[ ! -f "$SRC_ROOT/AGENTS.md" || ! -f "$SRC_ROOT/hub-sync/SKILL.md" ]]; then
  echo "[错误] 上游目录校验失败（缺少 AGENTS.md 或 hub-sync/SKILL.md），已终止更新以保护本地仓库。" >&2
  exit 1
fi

ADDED=0
UPDATED=0
UNCHANGED=0
SKIPPED=0

while IFS= read -r -d '' src_file; do
  rel="${src_file#$SRC_ROOT/}"
  top="${rel%%/*}"

  case "$rel" in
    .git/*|*/.git/*|__pycache__/*|*/__pycache__/*) continue ;;
  esac
  if [[ "$rel" == "check_env.ps1" || "$rel" == "check_env.sh" ]]; then
    SKIPPED=$((SKIPPED + 1))
    continue
  fi

  dst_file="$HUB_ROOT/$rel"

  if [[ "$top" == "_shared" ]]; then
    if [[ -e "$dst_file" || "$rel" != "_shared/README.md" ]]; then
      SKIPPED=$((SKIPPED + 1))
      continue
    fi
  fi

  case "$rel" in
    _tools/pro/*|_tools/custom/*)
      if [[ -e "$dst_file" || ( "$rel" != "_tools/pro/README.md" && "$rel" != "_tools/custom/README.md" ) ]]; then
        SKIPPED=$((SKIPPED + 1))
        continue
      fi
      ;;
  esac

  if [[ "$rel" == */* && "$top" != "_template" && -f "$HUB_ROOT/$top/PROGRESS.md" ]]; then
    echo "  [保护跳过] 检测到个人课题目录 '$top'（含 PROGRESS.md），保留本地文件：$rel"
    SKIPPED=$((SKIPPED + 1))
    continue
  fi

  if [[ ! -f "$dst_file" ]]; then
    if [[ "$DRY_RUN" -eq 1 ]]; then
      echo "  [将新增] $rel"
    else
      mkdir -p "$(dirname "$dst_file")"
      cp "$src_file" "$dst_file"
      [[ "$dst_file" == *.sh ]] && chmod +x "$dst_file"
      echo "  [已新增] $rel"
    fi
    ADDED=$((ADDED + 1))
  elif ! cmp -s "$src_file" "$dst_file"; then
    if [[ "$DRY_RUN" -eq 1 ]]; then
      echo "  [将更新] $rel"
    else
      cp "$src_file" "$dst_file"
      [[ "$dst_file" == *.sh ]] && chmod +x "$dst_file"
      echo "  [已更新] $rel"
    fi
    UPDATED=$((UPDATED + 1))
  else
    UNCHANGED=$((UNCHANGED + 1))
  fi
done < <(find "$SRC_ROOT" -type f -print0)

echo ""
echo ">>> 同步汇总：新增 $ADDED 个 · 更新 $UPDATED 个 · 无变化 $UNCHANGED 个 · 保护跳过 $SKIPPED 个"
if [[ "$DRY_RUN" -eq 1 ]]; then
  echo "[预演结束] 未改动任何文件；确认无误后去掉 --dry-run 再次运行即可应用更新。"
  exit 0
fi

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
echo "✅ 框架升级完成！你的个人课题、_shared/ 与 _tools/pro|custom 均已完整保留。"
