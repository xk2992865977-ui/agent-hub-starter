#!/usr/bin/env bash
# 将 agent-hub 总控路由（hub-sync）一键软链接到本机已安装的 AI 客户端（兼容 macOS Bash 3.2）
# 默认采用「单入口精简挂载」：全局仅常驻 hub-sync，所有 _tools/ 技能与课题按需加载，杜绝提示词膨胀；
# 如需挂载全部一级含 SKILL.md 目录，可传参：--include-all
set -euo pipefail

INCLUDE_ALL=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --include-all) INCLUDE_ALL=1; shift ;;
    -h|--help)
      echo "用法: ./link_skills.sh [--include-all]"
      exit 0 ;;
    *)
      echo "[错误] 未知参数: $1" >&2; exit 2 ;;
  esac
done

HUB_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WORKSPACE_ROOT="$(dirname "$HUB_ROOT")"

# 0. 写入全局轻量根指针（~/.config/agent-hub/root），供全局原生插件安装定位个人 agent-hub 仓库
mkdir -p "$HOME/.config/agent-hub"
printf '%s\n' "$HUB_ROOT" > "$HOME/.config/agent-hub/root"

# 1. 自动在 agent-hub 平级创建轻便外部目录（已存在则保留）
echo ">>> 检查平级外部工作目录（大文件不进 agent-hub）"
for folder in 00_inbox literature paper-notes; do
  p="$WORKSPACE_ROOT/$folder"
  if [[ ! -d "$p" ]]; then
    mkdir -p "$p"
    echo "  [已创建空目录] $p"
  else
    echo "  [已存在，保留] $p"
  fi
done

should_keep_name() {
  local name="$1"
  if [[ "$INCLUDE_ALL" -eq 0 ]]; then
    [[ "$name" == "hub-sync" ]]
    return
  fi
  [[ "$name" != _* && "$name" != .* && "$name" != "mcp" && -f "$HUB_ROOT/$name/SKILL.md" ]]
}

sync_target() {
  local name="$1"
  local target_root="$2"
  local check_root="$3"
  local always_create="${4:-false}"

  if [[ "$always_create" != "true" && ! -d "$check_root" ]]; then
    echo "[跳过未安装客户端] $name"
    return
  fi

  mkdir -p "$target_root"
  echo ""
  echo ">>> 正在挂载到 $name: $target_root"

  # 清理指向本 agent-hub 内部的历史旧软链（不触碰第三方技能或普通目录）
  for item in "$target_root"/*; do
    [[ -L "$item" ]] || continue
    local bname target_dest
    bname="$(basename "$item")"
    if should_keep_name "$bname"; then
      continue
    fi
    target_dest="$(readlink "$item" || true)"
    case "$target_dest" in
      "$HUB_ROOT"|"$HUB_ROOT"/*)
        rm -f -- "$item"
        echo "  [已清理旧联接] $bname -> $target_dest"
        ;;
    esac
  done

  if [[ "$INCLUDE_ALL" -eq 0 ]]; then
    if [[ -f "$HUB_ROOT/hub-sync/SKILL.md" ]]; then
      local link_path="$target_root/hub-sync"
      if [[ -L "$link_path" ]]; then
        rm -f -- "$link_path"
      elif [[ -e "$link_path" ]]; then
        echo "  [跳过] hub-sync 已存在普通文件夹，请手动确认。"
        return
      fi
      ln -s -- "$HUB_ROOT/hub-sync" "$link_path"
      echo "  [已关联] hub-sync -> $HUB_ROOT/hub-sync"
    fi
    return
  fi

  for dir in "$HUB_ROOT"/*/; do
    [[ -d "$dir" ]] || continue
    local base
    base="$(basename "$dir")"
    [[ "$base" == _* || "$base" == .* || "$base" == "mcp" ]] && continue
    [[ -f "$dir/SKILL.md" ]] || continue

    local link_path="$target_root/$base"
    if [[ -L "$link_path" ]]; then
      rm -f -- "$link_path"
    elif [[ -e "$link_path" ]]; then
      echo "  [跳过] $base 已存在普通文件夹，请手动确认。"
      continue
    fi

    ln -s -- "${dir%/}" "$link_path"
    echo "  [已关联] $base -> ${dir%/}"
  done
}

sync_target "Antigravity (.gemini)" "$HOME/.gemini/config/skills" "$HOME/.gemini" "false"
sync_target "Codex / GPT (.codex)"  "$HOME/.codex/skills"         "$HOME/.codex"  "false"
sync_target "DSH NEXT (.dsh)"       "$HOME/.dsh/skills"           "$HOME/.dsh"    "false"
sync_target "Claude Code (.claude)" "$HOME/.claude/skills"        "$HOME/.claude" "false"
sync_target "通用 Agent (.agents)"  "$HOME/.agents/skills"        "$HOME/.agents" "true"

HOOK_PY="$HUB_ROOT/hub-sync/hook.py"

# 若检测到 .gemini 目录，安全合并 ~/.gemini/config/skills.json、默认中文规则与 hooks.json
if [[ -d "$HOME/.gemini" ]]; then
  mkdir -p "$HOME/.gemini/config"
  SKILLS_JSON="$HOME/.gemini/config/skills.json"
  if command -v python3 >/dev/null 2>&1; then
    python3 -B - "$SKILLS_JSON" "$HUB_ROOT" "$INCLUDE_ALL" <<'PY'
import json, sys
from pathlib import Path

p = Path(sys.argv[1])
hub = sys.argv[2].rstrip("/")
include_all = sys.argv[3] == "1"

if p.is_file():
    raw = p.read_text(encoding="utf-8").strip()
    if raw:
        try:
            cfg = json.loads(raw)
        except json.JSONDecodeError as exc:
            print(f"\n[警告] {p} JSON 格式异常，已跳过写入以免破坏原文件: {exc}")
            sys.exit(0)
    else:
        cfg = {"entries": []}
elif include_all:
    cfg = {"entries": []}
else:
    sys.exit(0)

if not isinstance(cfg, dict):
    print(f"\n[警告] {p} 顶层不是 JSON 对象，已跳过写入。")
    sys.exit(0)

entries = cfg.get("entries")
if not isinstance(entries, list):
    entries = []
    cfg["entries"] = entries

if include_all:
    if not any(isinstance(e, dict) and str(e.get("path", "")).rstrip("/") == hub for e in entries):
        entries.append({"path": hub, "exclude": ["_.*", "mcp"]})
        p.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"\n[已更新配置] {p} (全挂载模式已登记 {hub})")
else:
    kept = [e for e in entries if not (isinstance(e, dict) and str(e.get("path", "")).rstrip("/") == hub)]
    if len(kept) != len(entries):
        cfg["entries"] = kept
        p.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"\n[已精简配置] {p} (已移除整仓扫描，仅常驻 skills/hub-sync 单入口)")
PY
  fi

  if [[ ! -f "$HOME/.gemini/GEMINI.md" ]]; then
    printf '除非我另有要求，请始终使用简体中文回复。\n' > "$HOME/.gemini/GEMINI.md"
    echo "[已创建默认全局规则] $HOME/.gemini/GEMINI.md"
  fi

  # 安全合并 ~/.gemini/config/hooks.json：为 hub-sync 注册极速预注入 + 工具路由 + 轮数自检存档提醒 PreInvocation 钩子
  HOOKS_JSON="$HOME/.gemini/config/hooks.json"
  if [[ -f "$HOOK_PY" ]] && command -v python3 >/dev/null 2>&1; then
    python3 -B - "$HOOKS_JSON" <<'PY'
import json, sys
from pathlib import Path

p = Path(sys.argv[1])
if p.is_file():
    raw = p.read_text(encoding="utf-8").strip()
    if raw:
        try:
            cfg = json.loads(raw)
        except json.JSONDecodeError as exc:
            print(f"[警告] {p} JSON 格式异常，已跳过写入以免破坏原配置: {exc}")
            sys.exit(0)
    else:
        cfg = {}
else:
    cfg = {}

if not isinstance(cfg, dict):
    print(f"[警告] {p} 顶层不是 JSON 对象，已跳过写入。")
    sys.exit(0)

cfg["hub-sync-instant"] = {
    "PreInvocation": [
        {
            "type": "command",
            "command": "python3 -B -S skills/hub-sync/hook.py",
            "timeout": 5,
        }
    ]
}
p.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(f"[已启用极速钩子] {p} (hub-sync-instant: 极速接力 + 工具路由 + 轮数自检提醒)")
PY
  fi
fi

# 若检测到 Claude Code (.claude)，安全合并 ~/.claude/settings.json（UserPromptSubmit + PreCompact 钩子）
if [[ -d "$HOME/.claude" && -f "$HOOK_PY" ]] && command -v python3 >/dev/null 2>&1; then
  CLAUDE_SETTINGS="$HOME/.claude/settings.json"
  python3 -B - "$CLAUDE_SETTINGS" "$HOOK_PY" <<'PY'
import json, shlex, sys
from pathlib import Path

p = Path(sys.argv[1])
hook_py = sys.argv[2]
if p.is_file():
    raw = p.read_text(encoding="utf-8").strip()
    if raw:
        try:
            cfg = json.loads(raw)
        except json.JSONDecodeError as exc:
            print(f"[警告] {p} JSON 格式异常，已跳过写入以免破坏原配置: {exc}")
            sys.exit(0)
    else:
        cfg = {}
else:
    cfg = {}

if not isinstance(cfg, dict):
    print(f"[警告] {p} 顶层不是 JSON 对象，已跳过写入。")
    sys.exit(0)

hooks_map = cfg.get("hooks")
if not isinstance(hooks_map, dict):
    hooks_map = {}
    cfg["hooks"] = hooks_map

cmd = f"python3 -B -S {shlex.quote(hook_py)}"
for ev_name, matcher in (("UserPromptSubmit", ""), ("PreCompact", "auto|manual")):
    existing = hooks_map.get(ev_name)
    kept = []
    if isinstance(existing, list):
        for grp in existing:
            is_old = False
            if isinstance(grp, dict) and isinstance(grp.get("hooks"), list):
                for h in grp["hooks"]:
                    if isinstance(h, dict) and "hub-sync/hook.py" in str(h.get("command", "")):
                        is_old = True
                        break
            if not is_old:
                kept.append(grp)
    kept.append({
        "matcher": matcher,
        "hooks": [{"type": "command", "command": cmd, "timeout": 5}],
    })
    hooks_map[ev_name] = kept

p.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(f"[已启用 Claude Code 钩子] {p} (UserPromptSubmit + PreCompact)")
PY
fi

echo ""
if [[ "$INCLUDE_ALL" -eq 1 ]]; then
  echo "全部完成（全挂载模式）！打开 AI 客户端输入「接力」或「工具」开始使用。"
else
  echo "全部完成（单入口精简模式：仅常驻 hub-sync，所有 _tools/ 工具与课题按需加载）！"
  echo "下一步：打开 AI 客户端，输入「接力」接入或创建课题，输入「工具」按需打开科研工具箱！"
fi
