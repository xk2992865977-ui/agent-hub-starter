#!/usr/bin/env bash
# Agent Hub 本机环境与工作流自检脚本（macOS / Linux）
# 说明：
#   1. 100% 只读检测，绝不自动下载或修改系统配置，避免重复下载已有程序；
#   2. 自检全部正常完成后，会自动删除本目录内的一次性自检脚本（check_env.sh / check_env.ps1），保持仓库整洁；
#   3. 如需调试保留自检脚本，请加参数：--keep
set -u

KEEP_SCRIPT=0
for arg in "$@"; do
  if [[ "$arg" == "--keep" ]]; then
    KEEP_SCRIPT=1
  fi
done

SELF_PATH="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/$(basename "${BASH_SOURCE[0]}")"
HUB_ROOT="$(dirname "$SELF_PATH")"
SELF_CHECK_OK=1

echo "============================================================"
echo "  Agent Hub 本机环境与工作流自检（只读 · 完成后自动清理）"
echo "============================================================"

# 1. Python 与依赖
echo ""
echo "[1/6] Python 与常用脚本依赖"
PY_EXE=""
for c in python3 python; do
  if command -v "$c" >/dev/null 2>&1; then
    PY_EXE="$(command -v "$c")"
    break
  fi
done

if [[ -n "$PY_EXE" ]]; then
  echo "  [已装 - 无需重下] Python: $($PY_EXE --version 2>&1) ($PY_EXE)"
  if command -v conda >/dev/null 2>&1; then
    echo "  [已装 - 无需重下] Conda: $(command -v conda)"
  fi
  echo "  - plasmid-cloning（分子克隆/引物设计/SnapGene图谱）: 纯 Python 标准库零依赖，已可直接运行！"
  echo "  - sequencing-order（通用测序送样填表：内置生工 Sanger+KBSeq 双空白模板，支持任意公司模板）: 纯 Python 标准库零依赖，已可直接运行！"
  "$PY_EXE" -B - <<'PY'
import importlib.util
has = lambda m: importlib.util.find_spec(m) is not None
pil = has("PIL")
pdf = has("fitz") or has("pdfplumber") or has("pypdf")
pptx = has("pptx")
if pil and pdf:
    print("  - paper-reading（文献 PDF 切图）: [已就绪]")
else:
    miss = ([] if pil else ["pillow"]) + ([] if pdf else ["pymupdf"])
    print(f"  - paper-reading（文献 PDF 切图）: [按需补装] 缺: {', '.join(miss)}")
if pptx and pil:
    print("  - group-meeting-ppt（PPT 生成）: [已就绪]")
else:
    miss = ([] if pptx else ["python-pptx"]) + ([] if pil else ["pillow"])
    print(f"  - group-meeting-ppt（PPT 生成）: [按需补装] 缺: {', '.join(miss)}")
PY
else
  echo "  [未检测到] Python 3（仅在运行脚本技能时按需安装）"
fi

# 2. Node.js / uv / Git
echo ""
echo "[2/6] Node.js / uv / Git（MCP 与同步工具）"
if command -v node >/dev/null 2>&1; then
  NVER="$(node -v)"
  NMAJ="${NVER#v}"; NMAJ="${NMAJ%%.*}"
  if [[ "$NMAJ" -ge 20 ]] 2>/dev/null; then
    echo "  [已装 - 无需重下] Node.js: $NVER ($(command -v node)) -> 满足 Illustrator MCP (>=20)"
  else
    echo "  [版本偏低] Node.js: $NVER -> 如需使用 Illustrator MCP 建议升级至 Node 20+"
  fi
else
  echo "  [未检测到] Node.js（仅启用 Illustrator MCP 时需要，要求 Node 20+）"
fi

if command -v uvx >/dev/null 2>&1; then
  echo "  [已装 - 无需重下] uvx: $(uvx --version 2>&1) -> 满足 PowerPoint MCP"
else
  echo "  [未检测到] uv/uvx（仅启用 office-powerpoint-mcp 时按需安装：pip install uv）"
fi

if command -v git >/dev/null 2>&1; then
  echo "  [已装 - 无需重下] Git: $(git --version 2>&1)"
else
  echo "  [未检测到] Git（可选，仅需多电脑 Git 同步时安装）"
fi

# 3. 本机科研与绘图软件
echo ""
echo "[3/6] 本机科研与绘图软件（有则直接联动，无则按需跳过）"
if ls -d /Applications/Adobe\ Illustrator* >/dev/null 2>&1; then
  echo "  [已装 - 无需重下] Adobe Illustrator: $(ls -d /Applications/Adobe\ Illustrator* | head -n 1)"
else
  echo "  [未检测到] Adobe Illustrator（如日常不用 AI 矢量作图，跳过 Illustrator MCP 即可）"
fi

if command -v soffice >/dev/null 2>&1; then
  echo "  [已装 - 无需重下] LibreOffice: $(command -v soffice)"
elif [[ -d "/Applications/Microsoft PowerPoint.app" ]]; then
  echo "  [已装 - 无需重下] Microsoft PowerPoint (/Applications/Microsoft PowerPoint.app)"
else
  echo "  [未检测到] LibreOffice / PowerPoint（仅做 PPT 逐页渲染质检时需要其一）"
fi

if command -v Rscript >/dev/null 2>&1; then
  echo "  [已装 - 无需重下] Rscript: $(command -v Rscript)（可按需启用 r-mcptools）"
else
  echo "  [未检测到] R 语言（不用 R 作图可直接忽略）"
fi

# 4. 已安装的 AI 客户端
echo ""
echo "[4/6] 已安装的 AI 客户端（将由 link_skills.sh 自动挂载）"
FOUND=0
for pair in "Antigravity:$HOME/.gemini" "Codex / GPT:$HOME/.codex" "Claude Code:$HOME/.claude" "DSH NEXT:$HOME/.dsh"; do
  NAME="${pair%%:*}"
  DIR="${pair#*:}"
  if [[ -d "$DIR" ]]; then
    echo "  [已检测到] $NAME ($DIR)"
    FOUND=1
  fi
done
if [[ "$FOUND" -eq 0 ]]; then
  echo "  [提示] 暂未检测到常见 AI 客户端配置目录，请先安装并打开一次客户端后再运行 ./link_skills.sh。"
fi

# 5. hub-sync 极速发现脚本连通性自检
echo ""
echo "[5/6] Agent Hub 极速接力引擎（hub-sync/discover.py）自检"
DISCOVER_PY="$HUB_ROOT/hub-sync/discover.py"
if [[ ! -f "$DISCOVER_PY" ]]; then
  echo "  [异常] 缺少 hub-sync/discover.py，请检查解压是否完整！"
  SELF_CHECK_OK=0
elif [[ -n "$PY_EXE" ]]; then
  if DISC_OUT="$("$PY_EXE" -B "$DISCOVER_PY" --root "$HUB_ROOT" --format json --no-cwd 2>&1)"; then
    "$PY_EXE" -B -c '
import json, sys
d = json.loads(sys.argv[1])
print(f"  [通过] hub-sync 发现引擎运行正常（已识别 {d[\"project_count\"]} 个课题，耗时 {d.get(\"elapsed_ms\", 0)} ms，警告 {len(d.get(\"warnings\", []))} 条）")
for w in d.get("warnings", []):
    print(f"    ! [{w[\"code\"]}] {w[\"path\"]}: {w[\"message\"]}")
' "$DISC_OUT"
    if TOOLS_OUT="$("$PY_EXE" -B "$DISCOVER_PY" --root "$HUB_ROOT" --mode tools --format json --no-cwd 2>&1)"; then
      "$PY_EXE" -B -c '
import json, sys
t = json.loads(sys.argv[1])
print(f"  [通过] _tools/ 统一工具路由就绪（已识别 {t[\"tool_count\"]} 个按需工具，耗时 {t.get(\"elapsed_ms\", 0)} ms）")
' "$TOOLS_OUT"
    fi
  else
    echo "  [异常] hub-sync/discover.py 返回异常：$DISC_OUT"
    SELF_CHECK_OK=0
  fi
else
  echo "  [跳过] 本机未装 Python，待安装 Python 后即可启用 hub-sync 毫秒级脚本加速。"
fi

echo ""
echo "[6/6] 下一步建议"
echo "  * 第一步（必做）：运行 ./link_skills.sh 将工作流挂载到 AI 客户端"
echo "  * 第二步（按需）：如需 Illustrator / PowerPoint / R 等 MCP，查看 ./mcp/README.md"
echo "  * 第三步（开工）：打开 AI 客户端，输入「接力」创建你的第一个课题，输入「工具」打开科研工具箱！"

# 自检完成后自动安全清理一次性自检脚本（三重护栏：未指定 --keep + 自检通过 + 位于含 AGENTS.md 的根目录；兼容 macOS Bash 3.2）
if [[ "$KEEP_SCRIPT" -eq 0 && "$SELF_CHECK_OK" -eq 1 && -f "$HUB_ROOT/AGENTS.md" ]]; then
  REMOVED=""
  for target in "$HUB_ROOT/check_env.ps1" "$SELF_PATH"; do
    if [[ -f "$target" ]]; then
      rm -f -- "$target"
      base_name="$(basename "$target")"
      if [[ -z "$REMOVED" ]]; then
        REMOVED="$base_name"
      else
        REMOVED="$REMOVED、$base_name"
      fi
    fi
  done
  if [[ -n "$REMOVED" ]]; then
    echo ""
    echo "[已自动清理] 自检全部完成，已自动删除一次性自检程序：$REMOVED。"
  fi
elif [[ "$SELF_CHECK_OK" -eq 0 ]]; then
  echo ""
  echo "[保留脚本] 检测到自检异常，已保留自检脚本以便排查后重试。"
  exit 1
elif [[ "$KEEP_SCRIPT" -eq 1 ]]; then
  echo ""
  echo "[已保留] 已指定 --keep，未删除自检脚本。"
fi
