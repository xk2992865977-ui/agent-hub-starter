#!/usr/bin/env python3
"""Ultra-fast dual-protocol hook for hub-sync (Antigravity PreInvocation + Claude Code UserPromptSubmit/PreCompact).

Architecture:
1. Antigravity follow-up tool invocations (`invocationNum > 0`): byte-level pre-filter exits
   with `{}` without importing `json` or `discover.py` (~45 ms including Windows launch).
2. Handoff / QA / Search triggers (`接力`, `续接`, `resume`, `接力提问`, `检索 <kw>`, `查避坑 <kw>`):
   runs read-only `discover.py` / `search.py` in-process (~15-40 ms) BEFORE the first model call:
   - Unambiguous keyword/auto-selected target -> injects locked file paths so Turn 1 reads target
     files directly in parallel (0 shell calls).
   - Multi-project / 0-project / disambiguation / QA / search -> injects the finished Markdown card
     directly into plain `systemMessage` (Antigravity, omitting `metadata` to avoid v2.35-v2.38
     `ScrubInternalFields` panic) or `hookSpecificOutput.additionalContext` (Claude Code).
3. Turn-based context-aware save reminder + multi-session same-track drift guard:
   - Tracks per-session turn/step counts and incremental transcript deltas in session-isolated state
     (`artifactDirectoryPath/scratch/.hub_sync_state.json` on Antigravity; OS temp dir on Claude Code)
     without writing ANY temporary file inside `agent-hub`.
   - Auto-resets when THIS session saves (`存档`/`sync` or edits a card / runs `check.py --touch`).
   - When threshold is reached (default: >= 6 turns or >= 25 steps, with real work or bound card,
     cooldown 6 turns), injects a concise non-intrusive instruction asking the model to inspect
     context before replying and append a 1-line save reminder ONLY if real progress exists.
   - Detects when another parallel session modified the bound card on disk and injects an explicit
     merge-before-write warning on `存档` or reminder turns.
   - Handles Claude Code `PreCompact` by warning before compaction and flagging post-compact remind.
"""
from __future__ import annotations

import os
import sys

# Fast UTF-8 + \uXXXX byte probes (used when reminders are disabled via HUB_SYNC_REMIND=0)
_TRIGGER_BYTES = (
    b"\xe6\x8e\xa5\xe5\x8a\x9b",                          # 接力
    b"\\u63a5\\u529b",                                    # \u63a5\u529b
    b"\xe7\xbb\xad\xe6\x8e\xa5",                          # 续接
    b"\\u7eed\\u63a5",                                    # \u7eed\u63a5
    b"\xe6\x8e\xa5\xe5\x85\xa5\xe8\xaf\xbe\xe9\xa2\x98",  # 接入课题
    b"\\u63a5\\u5165",                                    # \u63a5\u5165
    b"\xe6\xa3\x80\xe7\xb4\xa2",                          # 检索
    b"\\u68c0\\u7d22",                                    # \u68c0\u7d22
    b"\xe6\x9f\xa5\xe9\x81\xbf\xe5\x9d\x91",              # 查避坑
    b"\\u67e5\\u907f\\u5751",                             # \u67e5\u907f\u5751
    b"\xe5\xad\x98\xe6\xa1\xa3",                          # 存档
    b"\\u5b58\\u6863",                                    # \u5b58\u6863
    b"\xe5\xb7\xa5\xe5\x85\xb7",                          # 工具
    b"\\u5de5\\u5177",                                    # \u5de5\u5177
    b"\xe7\x94\xa8",                                      # 用
    b"\\u7528",                                           # \u7528
    b"resume",
    b"Resume",
    b"RESUME",
    b"tool",
    b"Tool",
    b"TOOL",
    b"hub-search",
    b"sync",
    b"Sync",
    b"PreCompact",
)

_EXACT_HANDOFF = {"接力", "续接", "接入课题", "resume", "/resume"}
_EXACT_QA = {"接力提问", "续接提问"}
_EXACT_SAVE = {"存档", "sync", "/sync", "保存进度", "存档吧", "执行存档"}
_EXACT_TOOLS = {"工具", "工具箱", "tools", "/tools", "tool", "/tool"}
_HANDOFF_PREFIXES = ("接力", "续接", "接入课题", "resume", "/resume")
_TOOLS_PREFIXES = ("工具箱", "工具", "tools", "/tools", "tool", "/tool")
_USE_PREFIXES = ("用",)
_SEARCH_PREFIXES = ("检索", "查避坑", "hub-search")
_SAVE_PREFIXES = ("存档", "sync", "/sync")
_FORBIDDEN_QUERY_CHARS = set("。！？!?，,;；\r\n")

_WRITE_TOOLS = {"edit_file", "write_file", "Edit", "Write", "MultiEdit", "NotebookEdit"}
_READ_TOOLS = {"read_file", "Read", "view_file"}
_CMD_TOOLS = {"run_command", "Bash"}
_WORK_TOOLS = _WRITE_TOOLS | _CMD_TOOLS | {"invoke_subagent", "Agent", "Task"}
_READONLY_CMD_MARKERS = ("discover.py", "search.py", "check.py --rev", "check.py --check", "git status", "git diff", "git log")

DEFAULT_REMIND_TURNS = 6
DEFAULT_REMIND_STEPS = 25
DEFAULT_REMIND_COOLDOWN = 6
MAX_TRANSCRIPT_CHUNK = 512 * 1024


def _env_bool(name: str, default: bool = True) -> bool:
    val = os.environ.get(name)
    if val is None:
        return default
    return val.strip().lower() not in {"0", "false", "off", "no"}


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    val = os.environ.get(name)
    if not val:
        return default
    try:
        return max(minimum, int(val.strip()))
    except ValueError:
        return default


def _is_antigravity_followup_bytes(raw: bytes) -> bool:
    """Fast 0-import check: return True when Antigravity invocationNum >= 1."""
    key = b'"invocationNum"'
    idx = raw.find(key)
    if idx == -1:
        return False
    j = idx + len(key)
    n = len(raw)
    while j < n and raw[j] in (32, 9, 10, 13, 58):  # space, tab, lf, cr, ':'
        j += 1
    if j < n and 49 <= raw[j] <= 57:  # ASCII '1'..'9'
        return True
    return False


def _emit(payload: dict) -> None:
    import json

    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()


def _extract_request_text(raw_text: str) -> str:
    """Strip <USER_REQUEST>...</USER_REQUEST> wrapper if present; otherwise return as-is."""
    start_tag = "<USER_REQUEST>"
    end_tag = "</USER_REQUEST>"
    i = raw_text.find(start_tag)
    if i != -1:
        j = raw_text.find(end_tag, i + len(start_tag))
        if j != -1:
            return raw_text[i + len(start_tag) : j]
    return raw_text


def _parse_user_trigger(text: str) -> tuple[str, str | None] | None:
    """Return ('handoff'|'qa'|'search'|'save'|'tools'|'use', query_or_none), or None if normal prompt."""
    s = _extract_request_text(text).strip().rstrip("。.!！?？")
    if not s or len(s) > 240 or "\n" in s or "\r" in s:
        return None
    low = s.lower()
    if low in _EXACT_QA:
        return ("qa", None)
    if low in _EXACT_HANDOFF:
        return ("handoff", None)
    if low in _EXACT_SAVE:
        return ("save", None)
    if low in _EXACT_TOOLS:
        return ("tools", None)

    for pref in _TOOLS_PREFIXES:
        if low.startswith(pref):
            rest = s[len(pref) :]
            if not rest:
                return ("tools", None)
            if rest[0] not in {" ", "\t", ":", "："}:
                continue
            q = rest.lstrip(" \t:：").strip()
            if q:
                return ("tools", q)
            return ("tools", None)

    for pref in _USE_PREFIXES:
        if s.startswith(pref):
            rest = s[len(pref) :]
            if rest and rest[0] in {" ", "\t", ":", "："}:
                q = rest.lstrip(" \t:：").strip()
                if q:
                    return ("use", q)

    if len(s) > 96:
        return None

    for pref in _SEARCH_PREFIXES:
        if low.startswith(pref):
            rest = s[len(pref) :]
            if not rest or rest[0] not in {" ", "\t", ":", "："}:
                continue
            q = rest.lstrip(" \t:：").strip()
            if q and len(q) <= 80:
                return ("search", q)
            return None

    if len(s) <= 48:
        for pref in _HANDOFF_PREFIXES:
            if low.startswith(pref):
                rest = s[len(pref) :]
                if not rest:
                    return ("handoff", None)
                if rest[0] not in {" ", "\t", ":", "："}:
                    continue
                q = rest.lstrip(" \t:：").strip()
                if not q or len(q) > 28 or any(ch in _FORBIDDEN_QUERY_CHARS for ch in q):
                    return None
                return ("handoff", q)

    if len(s) <= 24:
        for pref in _SAVE_PREFIXES:
            if low.startswith(pref):
                rest = s[len(pref) :]
                if rest and rest[0] in {" ", "\t", ":", "："}:
                    return ("save", None)
    return None


def _split_tool_query_and_task(raw_rest: str) -> tuple[str, str]:
    """Split '<tool_token> [optional task...]' cleanly on whitespace or colon/comma."""
    text = raw_rest.strip()
    for idx, ch in enumerate(text):
        if ch in {" ", "\t", ":", "：", ",", "，"}:
            head = text[:idx].strip()
            tail = text[idx + 1 :].lstrip(" \t:：,，").strip()
            return (head, tail)
    return (text, "")


def _build_tools_mapping_lines(result: dict, root_posix: str) -> str:
    if result.get("tool_count", 0) == 0:
        return (
            f"`_tools/` 当前为 0 个工具（根目录 `{root_posix}`）。"
            "如需添加工具，请在 `_tools/custom/<name>/SKILL.md` 中编写入口文档。"
        )
    lines = [
        f"下一轮用户回复工具代号（如 `1a`、`2a`，可附带具体任务）或工具名时，直接跳过 discover.py，只 read_file 对应工具的 SKILL.md 并按其流程执行："
    ]
    for t in result.get("tools", []):
        aliases = " / ".join(t.get("aliases", [])[:4])
        alias_part = f"（别名：{aliases}）" if aliases else ""
        lines.append(f"- `{t['code']}` / `{t['alt_code']}` / `{t['id']}`{alias_part} -> `{t['abs_path']}`")
    return "\n".join(lines)


def _build_locked_tool_context(hit: dict, query: str, task_text: str) -> str:
    task_instruction = (
        f"用户附带任务：`{task_text}`\n请直接按该工具 `SKILL.md` 的标准流程执行此任务。"
        if task_text
        else "用户未附带具体文件或参数：读完该工具 `SKILL.md` 后，用 2–3 行简要说明工具已就绪并询问目标输入文件或需求。"
    )
    return (
        f"[hub-sync 工具路由已锁定] 关键词 `{query}` 精准命中工具 `{hit['tool']}`（`{hit['code']}` · {hit['title']}）。\n"
        f"请跳过读取 hub-sync/SKILL.md 与运行 discover.py，本轮直接 `read_file` 目标工具入口：\n"
        f"- `{hit['abs_path']}`\n"
        f"{task_instruction}"
    )


def _detect_client(payload: dict) -> tuple[str, str]:
    """Return (client_name, event_kind): client in {'antigravity','claude_code','unknown'}."""
    if "lastUserInput" in payload or payload.get("hookEventName") == "PreInvocation":
        return ("antigravity", "prompt")
    ev = str(payload.get("hook_event_name") or "")
    if ev == "PreCompact":
        return ("claude_code", "pre_compact")
    if "prompt" in payload or ev == "UserPromptSubmit":
        return ("claude_code", "prompt")
    return ("unknown", "unknown")


def _wrap_context(client: str, text: str) -> dict:
    if client == "claude_code":
        return {
            "hookSpecificOutput": {
                "hookEventName": "UserPromptSubmit",
                "additionalContext": text,
            }
        }
    return {
        "injectSteps": [
            {
                "systemMessage": {
                    "systemMessage": text,
                }
            }
        ]
    }


def _card_response(client: str, card_md: str, next_turn_note: str) -> dict:
    """Return hook payload for displaying a finished Markdown card verbatim on Turn 1."""
    if client == "antigravity" and os.environ.get("HUB_SYNC_INSTANT_TERMINATE") == "1":
        return {
            "injectSteps": [
                {
                    "systemMessage": {
                        "systemMessage": next_turn_note,
                        "metadata": {"user_markdown": card_md},
                    }
                }
            ],
            "terminationBehavior": "terminate",
        }

    msg = (
        "[hub-sync 极速预扫描已完成] 禁止调用任何工具（严禁 read_file / run_command / 读 SKILL.md），"
        "无需额外思考或改写，直接将下方 <CARD> 与 </CARD> 之间的内容一字不改原样输出作为本轮回复（不要输出标签及下方注释）：\n"
        f"<CARD>\n{card_md}\n</CARD>\n\n"
        f"<!-- 内部备忘（切勿输出给用户）：\n{next_turn_note}\n-->"
    )
    return _wrap_context(client, msg)


def _build_mapping_lines(result: dict, root_posix: str) -> str:
    if result.get("project_count", 0) == 0:
        return (
            f"0 课题冷启动（根目录 `{root_posix}`）：下一轮用户回复 3 项课题信息后，"
            f"先查 `{root_posix}/_shared/README.md`，再从 `{root_posix}/_template/` 创建首个课题并提示重跑 link_skills。"
        )
    lines = [
        f"下一轮用户回复代号或关键词选择时，直接跳过 discover.py，并行 read_file `{root_posix}/AGENTS.md`、目标课题 SKILL.md、PROGRESS.md、目标支线卡及挂载的 _shared 档案，用 3-5 行汇报："
    ]
    for p_idx, proj in enumerate(result["projects"], start=1):
        p_name = proj["name"]
        tracks = [c for c in proj["cards"] if c["kind"] == "track"]
        if not tracks:
            lines.append(f"- `{p_idx}` -> `{p_name}`（单线）：`{root_posix}/{p_name}/PROGRESS.md`")
        elif len(tracks) == 1:
            c = tracks[0]
            lines.append(f"- `{p_idx}` / `{p_idx}a` / `{c['id']}` -> `{p_name}` / `{c['id']}`：`{c['abs_path']}`")
        else:
            for c in tracks:
                lines.append(
                    f"- `{c['code']}` / `{c['alt_code']}` / `{c['id']}` -> `{p_name}` / `{c['id']}` (`{c['state']}`)：`{c['abs_path']}`"
                )
    return "\n".join(lines)


def _build_locked_context(hit: dict, root_posix: str, query: str | None, recommended_tools: list[dict] | None = None) -> str:
    proj = hit["project"]
    track = hit.get("track")
    rel_file = hit["file"]
    files = [
        f"{root_posix}/AGENTS.md",
        f"{root_posix}/{proj}/SKILL.md",
        f"{root_posix}/{proj}/PROGRESS.md",
    ]
    if track:
        files.append(f"{root_posix}/{rel_file}")
    reason = f"关键词/代号 `{query}` 唯一命中" if query else "全仓唯一进行中目标自动锁定"
    file_bullets = "\n".join(f"- `{f}`" for f in files)
    tools_hint = ""
    if recommended_tools:
        t_items = "、".join(f"`{t['id']}` (`{t['abs_path']}`)" for t in recommended_tools)
        tools_hint = f"\n本课题常用按需工具（仅在用户需要时再 read_file，切勿预先读取）：{t_items}"
    return (
        f"[hub-sync 极速预检] {reason}：课题 `{proj}`"
        + (f" / 支线 `{track}`" if track else "")
        + "。\n请跳过读取 hub-sync/SKILL.md 与运行 discover.py，直接本轮一次性并行 read_file 以下文件（并按需读取 SKILL.md 挂载的 ../_shared/ 档案），然后用 3-5 行简洁汇报课题与支线、上次进度、并发资源占用与建议下一步（不运行代码时不探测 GPU/服务器）：\n"
        + file_bullets
        + tools_hint
    )


def _state_file_path(client: str, session_id: str, artifact_dir: str):
    from pathlib import Path

    if client == "antigravity" and artifact_dir:
        return Path(artifact_dir) / "scratch" / ".hub_sync_state.json"
    if not session_id:
        return None
    import hashlib
    import tempfile

    state_dir = Path(tempfile.gettempdir()) / "agent-hub-hook-state"
    digest = hashlib.sha256(session_id.encode("utf-8", errors="replace")).hexdigest()[:20]
    return state_dir / f"{digest}.json"


def _load_state(state_path) -> dict:
    default = {
        "total_turns": 0,
        "turns_since_save": 0,
        "last_save_steps": 0,
        "last_remind_turn": 0,
        "transcript_offset": 0,
        "work_events_since_save": 0,
        "bound_card": "",
        "bound_card_rel": "",
        "bound_card_mtime_ns": 0,
        "needs_post_compact_remind": False,
    }
    if state_path is None:
        return default
    try:
        if state_path.is_file():
            import json

            loaded = json.loads(state_path.read_text(encoding="utf-8", errors="replace"))
            if isinstance(loaded, dict):
                default.update(loaded)
    except Exception:
        pass
    return default


def _save_state(state_path, state: dict) -> None:
    if state_path is None:
        return
    try:
        import json

        state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = state_path.with_name(f".{state_path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, state_path)
    except Exception:
        pass


def _clean_arg_str(val: object) -> str:
    if not isinstance(val, str):
        return ""
    s = val.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        try:
            import json

            decoded = json.loads(s)
            if isinstance(decoded, str):
                return decoded.strip()
        except Exception:
            return s[1:-1].strip()
    return s


def _match_hub_card(path_str: str, root_real) -> tuple[str, str] | None:
    """If path_str points to a PROGRESS.md or tracks/*.md inside agent-hub, return (abs_posix, rel_posix)."""
    if not path_str or root_real is None:
        return None
    from pathlib import Path

    try:
        p = Path(path_str)
        if not p.is_absolute():
            p = root_real / p
        p_real = p.resolve(strict=False)
        rel = p_real.relative_to(root_real).as_posix()
    except Exception:
        return None

    parts = rel.split("/")
    if not parts or parts[0].startswith(("_", ".")) or parts[0] == "hub-sync":
        return None
    if len(parts) == 2 and parts[1] == "PROGRESS.md":
        return (p_real.as_posix(), rel)
    if len(parts) == 3 and parts[1] == "tracks" and parts[2].lower().endswith(".md") and not parts[2].startswith(("_", ".")):
        return (p_real.as_posix(), rel)
    return None


def _extract_tool_calls_from_entry(obj: dict) -> list[tuple[str, dict]]:
    """Extract (tool_name, args_dict) from both Antigravity and Claude Code transcript JSONL entries."""
    calls: list[tuple[str, dict]] = []
    # Antigravity compact transcript
    if obj.get("type") == "PLANNER_RESPONSE" and isinstance(obj.get("tool_calls"), list):
        for tc in obj["tool_calls"]:
            if isinstance(tc, dict) and tc.get("name"):
                args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
                calls.append((str(tc["name"]), args))
    # Claude Code transcript JSONL
    msg = obj.get("message")
    if isinstance(msg, dict) and isinstance(msg.get("content"), list):
        for block in msg["content"]:
            if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("name"):
                inp = block.get("input") if isinstance(block.get("input"), dict) else {}
                calls.append((str(block["name"]), inp))
    return calls


def _extract_entry_ts(obj: dict) -> float | None:
    raw_ts = obj.get("created_at") or obj.get("timestamp")
    if not isinstance(raw_ts, str) or not raw_ts.strip():
        return None
    try:
        from datetime import datetime

        s = raw_ts.strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        return datetime.fromisoformat(s).timestamp()
    except Exception:
        return None


def _scan_transcript_delta(transcript_path: str, state: dict, root_real, current_steps: int) -> None:
    """Incrementally scan new transcript JSONL lines for bound card, work signals, and self-saves."""
    if not transcript_path:
        return
    from pathlib import Path
    import json

    tpath = Path(transcript_path)
    try:
        if not tpath.is_file():
            return
        file_size = tpath.stat().st_size
    except OSError:
        return

    offset = int(state.get("transcript_offset") or 0)
    if offset < 0 or offset > file_size:
        offset = 0
    if offset == file_size:
        return

    try:
        with tpath.open("rb") as fh:
            fh.seek(offset)
            chunk = fh.read(MAX_TRANSCRIPT_CHUNK)
    except OSError:
        return

    if not chunk:
        return
    last_nl = chunk.rfind(b"\n")
    if last_nl == -1:
        # Wait for full line flush on next turn (unless chunk hit cap)
        if len(chunk) < MAX_TRANSCRIPT_CHUNK:
            return
        processable = chunk
        new_offset = offset + len(chunk)
    else:
        processable = chunk[: last_nl + 1]
        new_offset = offset + last_nl + 1

    state["transcript_offset"] = new_offset

    for raw_line in processable.splitlines():
        raw_line = raw_line.strip()
        if not raw_line:
            continue
        try:
            obj = json.loads(raw_line.decode("utf-8", errors="replace"))
        except Exception:
            continue
        if not isinstance(obj, dict):
            continue

        entry_ts = _extract_entry_ts(obj)
        for name, args in _extract_tool_calls_from_entry(obj):
            path_arg = _clean_arg_str(
                args.get("Path") or args.get("file_path") or args.get("path") or ""
            )
            cmd_arg = _clean_arg_str(args.get("CommandLine") or args.get("command") or "")

            card_hit = _match_hub_card(path_arg, root_real) if path_arg else None
            if card_hit is not None:
                abs_posix, rel_posix = card_hit
                if name in _WRITE_TOOLS:
                    # This session saved its card -> reset reminder counters & refresh baseline mtime
                    state["turns_since_save"] = 0
                    state["work_events_since_save"] = 0
                    state["last_save_steps"] = current_steps
                    state["needs_post_compact_remind"] = False
                    state["bound_card"] = abs_posix
                    state["bound_card_rel"] = rel_posix
                    try:
                        state["bound_card_mtime_ns"] = Path(abs_posix).stat().st_mtime_ns
                    except OSError:
                        pass
                    continue
                if name in _READ_TOOLS:
                    # Track bound card; prefer track card over PROGRESS.md if already bound to a track of same project
                    prev_rel = str(state.get("bound_card_rel") or "")
                    prefer_new = True
                    if "/tracks/" in prev_rel and rel_posix.endswith("/PROGRESS.md"):
                        if prev_rel.split("/")[0] == rel_posix.split("/")[0]:
                            prefer_new = False
                    if prefer_new:
                        state["bound_card"] = abs_posix
                        state["bound_card_rel"] = rel_posix
                        try:
                            st_ns = Path(abs_posix).stat().st_mtime_ns
                            # If file was already modified AFTER this read_file step, keep the read_file timestamp as baseline
                            if entry_ts is not None and (st_ns / 1_000_000_000) > (entry_ts + 2.0):
                                state["bound_card_mtime_ns"] = int(entry_ts * 1_000_000_000)
                            else:
                                state["bound_card_mtime_ns"] = st_ns
                        except OSError:
                            pass

            # Detect `check.py --touch` self-save via shell
            if name in _CMD_TOOLS and "check.py" in cmd_arg and "--touch" in cmd_arg:
                state["turns_since_save"] = 0
                state["work_events_since_save"] = 0
                state["last_save_steps"] = current_steps
                state["needs_post_compact_remind"] = False
                if state.get("bound_card"):
                    try:
                        state["bound_card_mtime_ns"] = Path(str(state["bound_card"])).stat().st_mtime_ns
                    except OSError:
                        pass
                continue

            # Count real work signals (ignoring pure read-only discovery/search/status commands)
            if name in _WORK_TOOLS:
                if name in _CMD_TOOLS and any(marker in cmd_arg for marker in _READONLY_CMD_MARKERS):
                    continue
                state["work_events_since_save"] = int(state.get("work_events_since_save") or 0) + 1


def _check_bound_card_drift(state: dict) -> str | None:
    """Return formatted latest mtime if bound_card on disk was modified by another session."""
    bound = str(state.get("bound_card") or "").strip()
    recorded_ns = int(state.get("bound_card_mtime_ns") or 0)
    if not bound or recorded_ns <= 0:
        return None
    from pathlib import Path
    import time

    try:
        st = Path(bound).stat()
        # > 1s newer than what this session last read/wrote
        if st.st_mtime_ns > recorded_ns + 1_000_000_000:
            return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime))
    except OSError:
        return None
    return None


def _resolve_root_safe():
    from pathlib import Path

    script_dir = str(Path(__file__).resolve().parent)
    if script_dir not in sys.path:
        sys.path.insert(0, script_dir)
    import discover

    try:
        return discover.resolve_root(Path(__file__)), discover
    except Exception:
        return None, discover


def _handle_pre_compact(payload: dict) -> dict:
    session_id = str(payload.get("session_id") or "")
    transcript_path = str(payload.get("transcript_path") or "")
    state_path = _state_file_path("claude_code", session_id, "")
    state = _load_state(state_path)
    root_real, _ = _resolve_root_safe()
    _scan_transcript_delta(transcript_path, state, root_real, 0)

    turns = int(state.get("turns_since_save") or 0)
    works = int(state.get("work_events_since_save") or 0)
    rel = str(state.get("bound_card_rel") or "")

    if turns >= 2 or works >= 1:
        state["needs_post_compact_remind"] = True
        _save_state(state_path, state)
        target_part = f"，关联 `{rel}`" if rel else ""
        return {
            "systemMessage": (
                f"⚠️ [hub-sync] 上下文即将压缩：本会话距上次存档已推进 {turns} 轮"
                f"（含 {works} 次操作{target_part}）。压缩完成后建议立即发送「存档」同步进展，避免细节遗忘。"
            ),
            "continue": True,
        }

    _save_state(state_path, state)
    return {}


def handle_payload(payload: dict) -> dict:
    client, event_kind = _detect_client(payload)
    if client == "unknown":
        return {}

    if event_kind == "pre_compact":
        return _handle_pre_compact(payload)

    if client == "antigravity":
        if int(payload.get("invocationNum") or 0) != 0:
            return {}
        raw_input = payload.get("lastUserInput")
        session_id = str(payload.get("conversationId") or "")
        transcript_path = str(payload.get("transcriptPath") or "")
        artifact_dir = str(payload.get("artifactDirectoryPath") or "")
        current_steps = int(payload.get("initialNumSteps") or 0)
        cwd = payload.get("cwd")
        if not cwd:
            ws = payload.get("workspacePaths")
            if isinstance(ws, list) and ws:
                cwd = ws[0]
    else:
        raw_input = payload.get("prompt")
        session_id = str(payload.get("session_id") or "")
        transcript_path = str(payload.get("transcript_path") or "")
        artifact_dir = ""
        current_steps = 0
        cwd = payload.get("cwd")

    if not isinstance(raw_input, str):
        return {}

    parsed = _parse_user_trigger(raw_input)

    # Maintain per-session state & scan transcript delta on Turn start
    state_path = _state_file_path(client, session_id, artifact_dir)
    state = _load_state(state_path)
    root_real: object = None
    discover_mod: object = None

    if parsed is not None or (state_path is not None and _env_bool("HUB_SYNC_REMIND", True)):
        root_real, discover_mod = _resolve_root_safe()

    if state_path is not None and transcript_path:
        _scan_transcript_delta(transcript_path, state, root_real, current_steps)

    # Explicit save trigger -> reset counter + warn immediately if another parallel session modified the bound card!
    if parsed is not None and parsed[0] == "save":
        drift_time = _check_bound_card_drift(state)
        bound_rel = str(state.get("bound_card_rel") or "")
        state["total_turns"] = int(state.get("total_turns") or 0) + 1
        state["turns_since_save"] = 0
        state["work_events_since_save"] = 0
        state["last_save_steps"] = current_steps
        state["needs_post_compact_remind"] = False
        _save_state(state_path, state)

        if drift_time and bound_rel:
            msg = (
                f"[hub-sync 并发存档防覆盖提醒] 检测到本会话关联的进度卡 `{bound_rel}` 在磁盘上已被另一并行会话更新"
                f"（最新修改时间 `{drift_time}`）。执行「存档」前请务必：\n"
                "1. 立即重新 `read_file` 读取最新文件，切勿依据旧上下文覆盖；\n"
                "2. 保留并合并前序并行会话已写入的进展、待办与 `summary`；\n"
                "3. 严禁 `write_file(Overwrite=True)` 整文件覆盖；优先窄范围 `edit_file` + `check.py --rev` + "
                "`check.py --touch --expect-rev <rev>`（跨进程文件锁 + 并发冲突拦截）。"
            )
            return _wrap_context(client, msg)
        return {}

    # Handoff / QA / Search / Tools triggers
    if parsed is not None:
        mode, query = parsed
        from pathlib import Path

        if discover_mod is None:
            root_real, discover_mod = _resolve_root_safe()
        discover = discover_mod

        if mode in {"tools", "use"}:
            try:
                root = root_real if root_real is not None else discover.resolve_root(Path(__file__))
                bound_rel = str(state.get("bound_card_rel") or "")
                bound_proj = bound_rel.split("/")[0] if "/" in bound_rel else None
                t_res = discover.discover_tools(root, 4096, project=bound_proj)
                root_posix = t_res["root"]

                if query is None:
                    state["total_turns"] = int(state.get("total_turns") or 0) + 1
                    _save_state(state_path, state)
                    card = discover.render_tree(t_res)
                    return _card_response(client, card, _build_tools_mapping_lines(t_res, root_posix))

                head, tail = _split_tool_query_and_task(query)
                matched_query = head
                matches = discover.match_tools(t_res, head)
                task_text = tail
                if (not matches) and tail and mode == "tools":
                    full_matches = discover.match_tools(t_res, query)
                    if full_matches:
                        matches = full_matches
                        matched_query = query
                        task_text = ""

                best_rank = min((item["rank"] for item in matches), default=None)
                selected = [item for item in matches if item["rank"] == best_rank] if best_rank is not None else []

                if mode == "use":
                    # Guard against false triggers on ordinary phrases like "用 Python 写脚本":
                    # require exact rank-0 unique match on code / id / alias.
                    if len(selected) == 1 and best_rank == 0:
                        state["total_turns"] = int(state.get("total_turns") or 0) + 1
                        state["turns_since_save"] = int(state.get("turns_since_save") or 0) + 1
                        _save_state(state_path, state)
                        return _wrap_context(client, _build_locked_tool_context(selected[0], matched_query, task_text))
                    # Fall through to normal conversation turn
                    parsed = None
                else:
                    state["total_turns"] = int(state.get("total_turns") or 0) + 1
                    if len(selected) == 1 and best_rank is not None and best_rank <= 1:
                        if task_text:
                            state["turns_since_save"] = int(state.get("turns_since_save") or 0) + 1
                        _save_state(state_path, state)
                        return _wrap_context(client, _build_locked_tool_context(selected[0], matched_query, task_text))

                    _save_state(state_path, state)
                    t_res["query"] = matched_query
                    t_res["matches"] = matches
                    t_res["best_rank"] = best_rank
                    t_res["selected"] = selected
                    card = discover.render_tree(t_res)
                    return _card_response(client, card, _build_tools_mapping_lines(t_res, root_posix))
            except Exception as exc:
                if mode == "use":
                    parsed = None
                else:
                    err_md = f"> ⚠️ **hub-sync 工具扫描失败**\n> \n> `{exc}`"
                    return _card_response(client, err_md, f"hub-sync 工具钩子报错：{exc}")

    if parsed is not None:
        mode, query = parsed
        state["total_turns"] = int(state.get("total_turns") or 0) + 1
        _save_state(state_path, state)

        from pathlib import Path

        if discover_mod is None:
            root_real, discover_mod = _resolve_root_safe()
        discover = discover_mod

        try:
            root = root_real if root_real is not None else discover.resolve_root(Path(__file__))
            if mode == "qa":
                qa_res = discover.discover_qa(root, 4096)
                card = discover.render_tree(qa_res)
                sys_note = (
                    f"QA 模式（已识别 {qa_res['index_count']} 个答疑索引，仅读 README 未开已封箱分册）："
                    "等待用户点名具体未封箱分册或问题；涉及机制口径以 ../_shared/ 标准档案为准，绝不改写 PROGRESS.md 或 tracks/*.md。"
                )
                return _card_response(client, card, sys_note)

            if mode == "search" and query:
                import search as search_mod

                s_res = search_mod.search_hub(root, query, limit=8)
                card = search_mod.render_search_card(s_res)
                sys_note = (
                    f"跨课题检索 `{query}` 已完成（命中 {s_res['total_hits']} 篇）；"
                    "若用户随后点名某篇文档或行号，再按需 read_file 展开对应片段。"
                )
                return _card_response(client, card, sys_note)

            def _proj_rec_tools(project_name: str) -> list[dict]:
                try:
                    t_info = discover.discover_tools(root, 4096, project=project_name)
                    return [t for t in t_info.get("tools", []) if t.get("recommended")]
                except Exception:
                    return []

            res = discover.discover(root, 4096, cwd=cwd)
            root_posix = res["root"]

            if res["project_count"] == 0:
                card = discover.render_tree(res)
                return _card_response(client, card, _build_mapping_lines(res, root_posix))

            if query is not None:
                res["query"] = query
                matches = discover.match_cards(res, query)
                res["matches"] = matches
                best_rank = min((item["rank"] for item in matches), default=None)
                res["best_rank"] = best_rank
                selected = [item for item in matches if item["rank"] == best_rank] if best_rank is not None else []
                res["selected"] = selected

                if len(selected) == 1 and best_rank is not None and best_rank <= 2:
                    hit = dict(selected[0])
                    if hit.get("track") is None:
                        proj_obj = next((p for p in res["projects"] if p["name"] == hit["project"]), None)
                        if proj_obj and not proj_obj["is_single_track"]:
                            active_tracks = [c for c in proj_obj["cards"] if c["kind"] == "track" and c["state"] == "active"]
                            if len(active_tracks) == 1:
                                hit["track"] = active_tracks[0]["id"]
                                hit["file"] = active_tracks[0]["file"]
                            elif len(active_tracks) > 1:
                                res["selected"] = [
                                    {
                                        "project": proj_obj["name"],
                                        "rank": 0,
                                        "source": "project_tracks",
                                        "track": c["id"],
                                        "state": c["state"],
                                        "file": c["file"],
                                    }
                                    for c in active_tracks
                                ]
                                card = discover.render_tree(res)
                                return _card_response(client, card, _build_mapping_lines(res, root_posix))
                    return _wrap_context(
                        client,
                        _build_locked_context(hit, root_posix, query, _proj_rec_tools(hit["project"])),
                    )

                card = discover.render_tree(res)
                return _card_response(client, card, _build_mapping_lines(res, root_posix))

            if res.get("auto_select"):
                auto_hit = res["auto_select"]
                return _wrap_context(
                    client,
                    _build_locked_context(auto_hit, root_posix, None, _proj_rec_tools(auto_hit["project"])),
                )

            card = discover.render_tree(res)
            return _card_response(client, card, _build_mapping_lines(res, root_posix))
        except Exception as exc:
            err_md = f"> ⚠️ **hub-sync 接力扫描失败**\n> \n> `{exc}`"
            return _card_response(client, err_md, f"hub-sync 钩子报错：{exc}")

    # Normal conversation turn -> update counters & evaluate context-aware save reminder
    if state_path is None or not _env_bool("HUB_SYNC_REMIND", True):
        return {}

    state["total_turns"] = int(state.get("total_turns") or 0) + 1
    state["turns_since_save"] = int(state.get("turns_since_save") or 0) + 1

    total_turns = int(state["total_turns"])
    turns_since_save = int(state["turns_since_save"])
    last_remind_turn = int(state.get("last_remind_turn") or 0)
    work_events = int(state.get("work_events_since_save") or 0)
    delta_steps = max(0, current_steps - int(state.get("last_save_steps") or 0))
    bound_rel = str(state.get("bound_card_rel") or "")
    post_compact = bool(state.get("needs_post_compact_remind"))

    remind_turns = _env_int("HUB_SYNC_REMIND_TURNS", DEFAULT_REMIND_TURNS, minimum=1)
    remind_steps = _env_int("HUB_SYNC_REMIND_STEPS", DEFAULT_REMIND_STEPS, minimum=1)
    cooldown = _env_int("HUB_SYNC_REMIND_COOLDOWN", DEFAULT_REMIND_COOLDOWN, minimum=1)

    cooldown_ok = (last_remind_turn == 0) or ((total_turns - last_remind_turn) >= cooldown)
    has_signal = (work_events >= 1) or bool(bound_rel)
    threshold_hit = (turns_since_save >= remind_turns) or (current_steps > 0 and delta_steps >= remind_steps)

    should_remind = post_compact or (cooldown_ok and has_signal and threshold_hit)
    if not should_remind:
        _save_state(state_path, state)
        return {}

    state["last_remind_turn"] = total_turns
    state["needs_post_compact_remind"] = False
    _save_state(state_path, state)

    target_hint = f"，关联 `{bound_rel}`" if bound_rel else ""
    compact_hint = "（刚刚发生过上下文压缩，请优先检查是否有未同步的阶段成果）" if post_compact else ""
    drift_time = _check_bound_card_drift(state)
    drift_hint = (
        f"\n注意：检测到 `{bound_rel}` 在磁盘上已被另一并行会话更新（`{drift_time}`），"
        "若随后执行存档，请务必先重读最新文件合并进展，切勿覆盖。"
        if drift_time and bound_rel
        else ""
    )

    reminder_msg = (
        f"[hub-sync 轮数自检存档提醒] 本会话距上次存档已推进 {turns_since_save} 轮"
        f"（累计实质操作 {work_events} 次{target_hint}）{compact_hint}。"
        "请先正常完成用户本轮请求，严禁打断主任务；输出回复前快速自检本会话上下文："
        "若已产出阶段性进展、关键结论、参数变更或新避坑，请在回复最末尾附 1 行轻量提醒"
        "（例如 `> 💾 本会话围绕 <课题/支线> 已有阶段性进展（一句话概括），需要顺手执行「存档」吗？`）；"
        "若仅为闲聊或半截排查尚未收口，请静默忽略本提醒，勿打扰用户。"
        + drift_hint
    )
    return _wrap_context(client, reminder_msg)


def main() -> int:
    raw = sys.stdin.buffer.read()
    if not raw:
        sys.stdout.buffer.write(b"{}")
        sys.stdout.buffer.flush()
        return 0

    # Hot-path 0-import exit for Antigravity follow-up tool invocations (invocationNum >= 1)
    if _is_antigravity_followup_bytes(raw):
        sys.stdout.buffer.write(b"{}")
        sys.stdout.buffer.flush()
        return 0

    # When reminders are explicitly disabled, retain pure byte-probe 0-import exit
    if not _env_bool("HUB_SYNC_REMIND", True) and not any(tok in raw for tok in _TRIGGER_BYTES):
        sys.stdout.buffer.write(b"{}")
        sys.stdout.buffer.flush()
        return 0

    try:
        import json

        payload = json.loads(raw.decode("utf-8", errors="replace"))
        if not isinstance(payload, dict):
            sys.stdout.buffer.write(b"{}")
            sys.stdout.buffer.flush()
            return 0
    except Exception:
        sys.stdout.buffer.write(b"{}")
        sys.stdout.buffer.flush()
        return 0

    result = handle_payload(payload)
    _emit(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
