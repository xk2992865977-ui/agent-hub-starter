#!/usr/bin/env python3
"""Ultra-fast, read-only discovery & card renderer for the agent-hub handoff workflow.

Reads only directory metadata and bounded head(/tail) windows of PROGRESS/tracks
(or qa_notes/README.md in --mode qa). Heavy stdlib modules (json, concurrent.futures,
unicodedata) are lazy-loaded only when needed so typical discovery runs in a few ms.
"""
from __future__ import annotations

import os
import re
import stat as stat_mod
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

DATE_RE = re.compile(r"(?:20\d{2}[-/]\d{1,2}[-/]\d{1,2}|20\d{6})")
STATUS_RE = re.compile(r"(?:支线状态|课题状态)[^：:\r\n]{0,16}[：:]\s*([^\r\n]+)")
PROJECT_NAME_RE = re.compile(r"^\s*[-*+]?\s*(?:\*\*)?课题名称(?:\*\*)?\s*[：:]\s*(.+?)\s*$", re.MULTILINE)
ASCII_PAREN_RE = re.compile(r"[（(][A-Za-z0-9\s/_.,:+-]{2,48}[）)]")
H1_RE = re.compile(r"^#\s+(.+?)\s*$", re.MULTILINE)
FM_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.DOTALL)
TRACK_LINK_RE = re.compile(r"\((?:\./)?tracks/([^)/#\s]+\.md)(?:#[^)]*)?\)")
STATUS_DETAIL_RE = re.compile(r"[（(](.+)[）)]\s*$")
STATUS_PREFIX_RE = re.compile(r"^(?:[🟢🟡🔴✅⚪]\s*)?(?:进行中|运行中|已完成|已结项|暂停|待启动|阻塞)\s*[：:，,]?\s*")
CODE_QUERY_RE = re.compile(r"^(\d+)(?:([a-z])|\.(\d+))?$")
TIME_ONLY_DATE_RE = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})$")
DATE_TIME_RE = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})[T ](\d{1,2}):(\d{2})(?::(\d{2}))?$")

STATE_MAP = {
    "active": "active",
    "in_progress": "active",
    "paused": "paused",
    "done": "completed",
    "completed": "completed",
    "blocked": "blocked",
}
STATE_PRIORITY = {
    "active": 0,
    "blocked": 1,
    "paused": 2,
    "unknown": 3,
    "completed": 4,
}
STATE_LABELS = {
    "active": "进行中",
    "blocked": "阻塞",
    "paused": "暂停",
    "completed": "已完成",
    "unknown": "状态未标注",
}
STATE_BADGES = {
    "active": "🟢 进行中",
    "blocked": "🔴 阻塞",
    "paused": "🟡 暂停",
    "completed": "✅ 已完成",
    "unknown": "⚪ 状态未标注",
}


def configure_stdio() -> None:
    """Force UTF-8 output on Windows consoles to avoid mojibake."""
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except OSError:
                pass


def normalize(value: str) -> str:
    if value.isascii():
        return value.lower().strip()
    import unicodedata

    return unicodedata.normalize("NFKC", value).casefold().strip()


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        inner = value[1:-1]
        if value[0] == '"':
            inner = inner.replace('\\"', '"').replace("\\\\", "\\")
        return inner
    return value


TOOL_TIERS = ("core", "pro", "custom")
TOOL_TIER_LABELS = {
    "core": "Core",
    "pro": "Pro",
    "custom": "Custom",
}
TOOL_CATEGORY_ORDER = ("bio", "writing", "data", "general")
TOOL_CATEGORY_LABELS = {
    "bio": "🔬 分子与湿实验",
    "writing": "📄 文献与汇报",
    "data": "📊 生信与数据绘图",
    "general": "🧰 通用效率",
}


def frontmatter(text: str) -> dict[str, object]:
    if not text.startswith("---"):
        return {}
    match = FM_RE.match(text)
    if not match:
        return {}
    result: dict[str, object] = {}
    lines = match.group(1).splitlines()
    idx = 0
    total = len(lines)
    while idx < total:
        line = lines[idx]
        if not line.strip() or line.lstrip().startswith("#") or line[0] in {" ", "\t"} or ":" not in line:
            idx += 1
            continue
        key, value = line.split(":", 1)
        key, value = key.strip(), value.strip()
        idx += 1
        if not key:
            continue
        if value in {">", ">-", "|", "|-"}:
            block_lines: list[str] = []
            while idx < total:
                nxt = lines[idx]
                if nxt.startswith((" ", "\t")):
                    block_lines.append(nxt.strip())
                    idx += 1
                elif not nxt.strip():
                    block_lines.append("")
                    idx += 1
                else:
                    break
            joined = (" ".join(x for x in block_lines if x) if value.startswith(">") else "\n".join(block_lines)).strip()
            result[key] = joined
        elif value.startswith("[") and value.endswith("]"):
            result[key] = [
                _unquote(x.strip())
                for x in value[1:-1].split(",")
                if _unquote(x.strip())
            ]
        elif value == "":
            # Support simple YAML bullet list under key:
            items: list[str] = []
            while idx < total:
                nxt = lines[idx]
                stripped = nxt.strip()
                if nxt.startswith((" ", "\t")) and stripped.startswith("- "):
                    val_item = _unquote(stripped[2:].strip())
                    if val_item:
                        items.append(val_item)
                    idx += 1
                elif not stripped:
                    idx += 1
                else:
                    break
            result[key] = items if items else ""
        else:
            result[key] = _unquote(value)
    return result


def parse_timestamp(value: str) -> tuple[float, str, str, bool] | None:
    """Parse ISO/local date or datetime into (epoch_ts, YYYY-MM-DD, display_str, has_time)."""
    raw = value.strip()
    if not raw:
        return None
    normalized = raw.replace("/", "-")

    # Pure YYYY-MM-DD (no time component)
    m_date = TIME_ONLY_DATE_RE.match(normalized)
    if m_date:
        try:
            dt = datetime(int(m_date.group(1)), int(m_date.group(2)), int(m_date.group(3)), tzinfo=timezone.utc)
            date_str = dt.strftime("%Y-%m-%d")
            return dt.timestamp(), date_str, date_str, False
        except ValueError:
            return None

    # Local YYYY-MM-DD HH:MM[:SS] (no explicit timezone)
    m_dt = DATE_TIME_RE.match(normalized)
    if m_dt:
        try:
            dt = datetime(
                int(m_dt.group(1)),
                int(m_dt.group(2)),
                int(m_dt.group(3)),
                int(m_dt.group(4)),
                int(m_dt.group(5)),
                int(m_dt.group(6) or 0),
            )
            return dt.timestamp(), dt.strftime("%Y-%m-%d"), dt.strftime("%Y-%m-%d %H:%M"), True
        except ValueError:
            return None

    # Full ISO-8601 (with timezone Z or +/-HH:MM)
    iso = normalized[:-1] + "+00:00" if normalized.endswith("Z") else normalized
    try:
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            return dt.timestamp(), dt.strftime("%Y-%m-%d"), dt.strftime("%Y-%m-%d %H:%M"), True
        dt_utc = dt.astimezone(timezone.utc)
        dt_local = dt.astimezone()
        return dt_utc.timestamp(), dt_utc.strftime("%Y-%m-%d"), dt_local.strftime("%Y-%m-%d %H:%M"), True
    except ValueError:
        return None


def valid_root(path: Path) -> bool:
    """Validate an agent-hub root (supports both populated hubs and 0-project starter hubs)."""
    try:
        if not path.is_dir():
            return False
        if not (path / "AGENTS.md").is_file() or not (path / "_shared" / "README.md").is_file():
            return False
        # Starter / fresh hub with 0 projects is valid if hub-sync or _template is present
        if (path / "hub-sync" / "SKILL.md").is_file() or (path / "_template" / "PROGRESS.md").is_file():
            return True
        with os.scandir(path) as entries:
            for entry in entries:
                if entry.name.startswith(("_", ".")) or entry.name == "hub-sync":
                    continue
                try:
                    if entry.is_dir(follow_symlinks=True) and os.path.isfile(os.path.join(entry.path, "PROGRESS.md")):
                        return True
                except OSError:
                    continue
        return False
    except OSError:
        return False


def _read_root_pointer() -> list[Path]:
    """Optional root hints for global plugin installs (env var & ~/.config/agent-hub/root)."""
    candidates: list[Path] = []
    env_root = os.environ.get("AGENT_HUB_ROOT", "").strip()
    if env_root:
        candidates.append(Path(env_root).expanduser())
    pointer = Path.home() / ".config" / "agent-hub" / "root"
    try:
        if pointer.is_file():
            raw = pointer.read_text(encoding="utf-8", errors="replace").strip()
            if raw:
                candidates.append(Path(raw.splitlines()[0].strip()).expanduser())
    except OSError:
        pass
    return candidates


def resolve_root(script_file: Path | None = None) -> Path:
    anchor = script_file if script_file is not None else Path(__file__)
    try:
        script_root = anchor.resolve(strict=True).parent.parent
        if valid_root(script_root):
            return script_root
    except OSError:
        pass
    logical_root = anchor.parent.parent
    if valid_root(logical_root):
        try:
            return logical_root.resolve(strict=True)
        except OSError:
            pass
    for hint in _read_root_pointer():
        if valid_root(hint):
            try:
                return hint.resolve(strict=True)
            except OSError:
                pass
    raise RuntimeError(
        "技能链接未解析或找不到有效的 agent-hub 根目录（需含 AGENTS.md、_shared/README.md；"
        "若是原生插件安装，请设置环境变量 AGENT_HUB_ROOT 或运行一次 link_skills 自动写入 ~/.config/agent-hub/root）"
    )


def _head_has_complete_track_meta(head: bytes) -> bool:
    """Fast-path check: skip tail seek/read if frontmatter already carries status & summary."""
    if not head.startswith(b"---"):
        return False
    end = head.find(b"\n---", 3)
    if end == -1:
        return False
    fm = head[:end]
    return (b"\nstatus:" in fm) and (b"\nsummary:" in fm)


def read_bounded(path: Path, limit: int) -> tuple[Path, str | None, int, int, bool, str | None]:
    """Read bounded head (and tail only when needed); isolate per-file OSErrors."""
    try:
        stat = path.stat()
        with path.open("rb") as handle:
            head = handle.read(limit)
            skip_tail = (path.name == "SKILL.md") or (path.name != "PROGRESS.md" and _head_has_complete_track_meta(head))
            if not skip_tail and stat.st_size > limit:
                tail_offset = max(limit, stat.st_size - limit)
                handle.seek(tail_offset)
                tail = handle.read(limit)
            else:
                tail = b""
        truncated = stat.st_size > (len(head) + len(tail))
        data = head if not tail else head + b"\n" + tail
        return (
            path,
            data.decode("utf-8", errors="replace"),
            len(head) + len(tail),
            stat.st_mtime_ns,
            truncated,
            None,
        )
    except OSError as exc:
        return path, None, 0, 0, False, str(exc)


SIBLING_FIELD_RE = re.compile(r"^[-*+]\s+\*\*[^*]+\*\*\s*[：:]")


def first_nonempty_after(lines: list[str], needle: str) -> str | None:
    for i, line in enumerate(lines):
        if needle in line:
            pos = line.find(needle) + len(needle)
            rest = line[pos:].lstrip("*_` \t")
            if rest and rest[0] in {"：", ":"}:
                inline = rest[1:].strip()
                if (
                    inline
                    and inline not in {"...", "…", "-", "*"}
                    and not (inline.startswith("*(") and inline.endswith(")*"))
                ):
                    return inline[:240]
            for candidate in lines[i + 1 : i + 8]:
                candidate = candidate.strip()
                if candidate and candidate not in {"*", "-"} and not candidate.startswith("#"):
                    if SIBLING_FIELD_RE.match(candidate):
                        break
                    return candidate[:240]
            return None
    return None


def clean_one_liner(text: str, max_len: int = 120, keep_code: bool = False) -> str:
    s = re.sub(r"^\s*(?:[-*+]\s+|\d+[.)]\s+)", "", text).strip()
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
    s = re.sub(r"\*\*([^*]+)\*\*", r"\1", s)
    if not keep_code:
        s = re.sub(r"`([^`]+)`", r"\1", s)
    s = re.sub(r"\s+", " ", s)
    if len(s) > max_len:
        cut = s[: max_len - 1].rstrip()
        if keep_code and cut.count("`") % 2 == 1:
            last_bt = cut.rfind("`")
            if last_bt > 0:
                cut = cut[:last_bt].rstrip()
        return cut + "…"
    return s


def extract_project_label(text: str, meta: dict[str, object], h1_title: str) -> str:
    raw = str(meta.get("title", "")).strip()
    if not raw:
        m = PROJECT_NAME_RE.search(text)
        if m:
            raw = m.group(1).strip()
    if not raw and h1_title and "总控台" not in h1_title and h1_title != "PROGRESS.md":
        raw = h1_title
    if not raw:
        return ""
    cleaned = clean_one_liner(raw, max_len=80, keep_code=False)
    # Avoid clumsy nested parentheses like （...（Demo-A / Demo-B）... | 最近更新：...）
    compact = ASCII_PAREN_RE.sub("", cleaned).strip()
    return compact or cleaned


def extract_status_detail(status_text: str) -> str:
    if not status_text:
        return ""
    m = STATUS_DETAIL_RE.search(status_text)
    if m:
        return m.group(1).strip()
    rest = STATUS_PREFIX_RE.sub("", status_text).strip()
    return rest


def summarize(
    path: Path,
    text: str,
    nbytes: int,
    mtime_ns: int,
    truncated: bool,
    root: Path,
    kind: str,
) -> dict:
    lines = text.splitlines()
    meta = frontmatter(text)
    h1 = H1_RE.search(text)
    h1_title = h1.group(1).strip() if h1 else path.name
    status_match = STATUS_RE.search(text) if ("支线状态" in text or "课题状态" in text) else None
    status_text = status_match.group(1).strip()[:320] if status_match else ""

    declared = normalize(str(meta.get("status", "")))
    state = STATE_MAP.get(declared, "")
    state_source = "frontmatter" if state else ""

    if not state:
        if "进行中" in status_text or "运行中" in status_text or "🟢" in status_text:
            state, state_source = "active", "fallback"
        elif "已完成" in status_text or "结项" in status_text or "✅" in status_text:
            state, state_source = "completed", "fallback"
        elif "暂停" in status_text or "待启动" in status_text or "🟡" in status_text:
            state, state_source = "paused", "fallback"
        elif "阻塞" in status_text or "🔴" in status_text:
            state, state_source = "blocked", "fallback"
        else:
            state, state_source = "unknown", "unknown"

    aliases = meta.get("aliases", [])
    if isinstance(aliases, str):
        aliases = [aliases] if aliases.strip() else []
    elif not isinstance(aliases, list):
        aliases = []

    workspaces = meta.get("workspace", [])
    if isinstance(workspaces, str):
        workspaces = [workspaces.strip()] if workspaces.strip() else []
    elif isinstance(workspaces, list):
        workspaces = [str(x).strip() for x in workspaces if str(x).strip()]
    else:
        workspaces = []

    mtime_ts = mtime_ns / 1_000_000_000
    mtime_local = time.localtime(mtime_ts)
    mtime_str = time.strftime("%Y-%m-%d", mtime_local)
    mtime_display = time.strftime("%Y-%m-%d %H:%M", mtime_local)

    updated_raw = str(meta.get("updated_at", "")).strip()
    parsed_updated = parse_timestamp(updated_raw)
    if parsed_updated is not None:
        effective_ts, effective_date, display_updated, has_time = parsed_updated
        updated_source = "frontmatter"
        if not has_time and mtime_str == effective_date:
            # Same calendar day: refine display & tie-break with precise mtime HH:MM
            effective_ts = mtime_ts
            display_updated = mtime_display
    else:
        effective_ts, effective_date, display_updated = mtime_ts, mtime_str, mtime_display
        updated_source = "mtime"

    dates = DATE_RE.findall(text)
    next_step = first_nonempty_after(lines, "下次接着做什么") if "下次接着做什么" in text else None
    recent_work = first_nonempty_after(lines, "做了什么") if "做了什么" in text else None
    fm_summary = str(meta.get("summary", "")).strip()
    if fm_summary:
        summary = clean_one_liner(fm_summary, max_len=180, keep_code=True)
    else:
        detail = extract_status_detail(status_text)
        if detail:
            summary = clean_one_liner(detail, max_len=120, keep_code=True)
        elif recent_work and next_step:
            summary = clean_one_liner(f"{recent_work}；下一步：{next_step}", max_len=120, keep_code=True)
        elif recent_work:
            summary = clean_one_liner(recent_work, max_len=120, keep_code=True)
        elif next_step:
            summary = clean_one_liner(next_step, max_len=120, keep_code=True)
        else:
            summary = clean_one_liner(status_text, max_len=120, keep_code=True) if status_text else ""

    result = {
        "kind": kind,
        "file": path.relative_to(root).as_posix(),
        "abs_path": path.as_posix(),
        "uri": path.as_uri(),
        "title": h1_title,
        "id": str(meta.get("id", path.stem)),
        "aliases": aliases,
        "workspaces": workspaces,
        "updated_at": updated_raw,
        "effective_updated": effective_date,
        "display_updated": display_updated,
        "updated_source": updated_source,
        "_sort_ts": effective_ts,
        "state": state,
        "state_source": state_source,
        "status": status_text,
        "next": next_step or "",
        "summary": summary,
        "mtime": mtime_str,
        "date_in_card": dates[-1] if dates else "",
        "bytes_read": nbytes,
        "truncated": truncated,
    }
    if kind == "progress":
        result["project_label"] = extract_project_label(text, meta, h1_title)
    return result


def is_link_entry(path: Path) -> bool:
    """Return True if path itself is a symlink or Windows NTFS junction (single lstat)."""
    try:
        st = os.lstat(path)
        if stat_mod.S_ISLNK(st.st_mode):
            return True
        reparse = getattr(st, "st_reparse_tag", 0)
        return reparse in (0xA000000C, 0xA0000003)
    except OSError:
        return False


def is_broken_symlink(path: Path) -> bool:
    try:
        return is_link_entry(path) and not path.exists()
    except OSError:
        return True


def is_within(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def detect_index_drift(
    project_name: str,
    progress_text: str,
    progress_truncated: bool,
    actual_track_files: list[Path],
) -> list[dict[str, str]]:
    """Detect orphan/stale track links between PROGRESS.md and tracks/*.md."""
    warnings: list[dict[str, str]] = []
    referenced = {
        m.group(1)
        for m in TRACK_LINK_RE.finditer(progress_text)
        if not m.group(1).startswith("_")
    }
    if not referenced:
        return warnings
    actual_names = {p.name for p in actual_track_files}
    for stale in sorted(referenced - actual_names):
        warnings.append(
            {
                "code": "index_drift_stale",
                "path": f"{project_name}/PROGRESS.md",
                "message": f"总控台引用的 tracks/{stale} 在文件系统中不存在（可能已移入 _done/ 或被重命名）",
            }
        )
    if not progress_truncated:
        for orphan in sorted(actual_names - referenced):
            warnings.append(
                {
                    "code": "index_drift_orphan",
                    "path": f"{project_name}/tracks/{orphan}",
                    "message": f"文件系统存在 tracks/{orphan}，但未在 {project_name}/PROGRESS.md 索引登记",
                }
            )
    return warnings


def _read_files(files: list[tuple[Path, str, str]], limit: int) -> dict[Path, tuple[str | None, int, int, bool, str | None]]:
    """Read files directly when small (avoids thread-pool startup latency); parallelize on large hubs."""
    if len(files) <= 16:
        raw = [read_bounded(item[0], limit) for item in files]
    else:
        from concurrent.futures import ThreadPoolExecutor

        workers = min(32, len(files))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            raw = list(pool.map(lambda item: read_bounded(item[0], limit), files))
    return {
        path: (text, nbytes, mtime_ns, truncated, err)
        for path, text, nbytes, mtime_ns, truncated, err in raw
    }


def _track_letter(index_zero_based: int) -> str:
    if index_zero_based < 26:
        return chr(ord("a") + index_zero_based)
    return f".{index_zero_based + 1}"


def _annotate_workspace(projects: list[dict], root_real: Path, cwd: str | Path | None) -> str | None:
    """Identify which active track (or project) corresponds to the caller's workspace directory."""
    if not cwd:
        return None
    raw_cwd = str(cwd).strip()
    if not raw_cwd:
        return None
    cwd_path = Path(raw_cwd)
    try:
        cwd_real = cwd_path.resolve(strict=False)
    except OSError:
        cwd_real = cwd_path
    # Skip tagging when running inside agent-hub itself (unless inside a specific project folder)
    if cwd_real == root_real or (is_within(cwd_real, root_real) and cwd_real.parent == root_real and cwd_real.name in {"hub-sync", "_shared", "_template"}):
        return None
    cwd_name = normalize(cwd_path.name)
    if not cwd_name:
        return None

    # Pass 1: explicit frontmatter `workspace:` match (active tracks / single-track progress first)
    matched = False
    for pass_active_only in (True, False):
        for project in projects:
            for card in project["cards"]:
                if card["kind"] != "track" and not (project.get("is_single_track") and card["kind"] == "progress"):
                    continue
                if pass_active_only and card["state"] != "active":
                    continue
                ws_set = {normalize(w) for w in card.get("workspaces", [])}
                if cwd_name in ws_set:
                    card["workspace_match"] = raw_cwd
                    matched = True
        if matched:
            return raw_cwd

    # Pass 2: fallback match by track id / stem or single-track project folder name
    for project in projects:
        proj_norm = normalize(project["name"])
        tracks = [c for c in project["cards"] if c["kind"] == "track"]
        for card in tracks:
            if card["state"] != "active":
                continue
            stem = normalize(Path(card["file"]).stem)
            if cwd_name == normalize(card["id"]) or cwd_name == stem:
                card["workspace_match"] = raw_cwd
                matched = True
        if matched:
            return raw_cwd
        if cwd_name == proj_norm:
            if len(tracks) == 1:
                tracks[0]["workspace_match"] = raw_cwd
                return raw_cwd
            if not tracks:
                project["cards"][0]["workspace_match"] = raw_cwd
                return raw_cwd
    return None


def discover(root: Path, limit: int, cwd: str | Path | None = None) -> dict:
    if not root.exists():
        raise RuntimeError(f"agent-hub 根目录不存在或为断链: {root}")
    root_real = root.resolve(strict=True)
    if not valid_root(root_real):
        raise RuntimeError(
            f"不是有效的 agent-hub 根目录: {root}（需含 AGENTS.md、_shared/README.md 及至少一个含 PROGRESS.md 的课题）"
        )

    warnings: list[dict[str, str]] = []
    projects: list[dict] = []
    files: list[tuple[Path, str, str]] = []
    seen_projects: dict[Path, str] = {}

    # Visit canonical non-link directories before symlinks/junctions so real directories win deduplication
    root_entries = [(p, is_link_entry(p)) for p in root_real.iterdir()]
    root_entries.sort(key=lambda item: (1 if item[1] else 0, item[0].name.lower()))
    for project, project_is_link in root_entries:
        if project.name.startswith(("_", ".")) or project.name == "hub-sync":
            continue
        if is_broken_symlink(project):
            warnings.append(
                {
                    "code": "broken_link",
                    "path": project.name,
                    "message": f"根目录条目 {project.name} 是损坏的符号链接，已跳过",
                }
            )
            continue
        try:
            if not project.is_dir():
                continue
            project_real = project.resolve(strict=True) if project_is_link else project
        except OSError as exc:
            warnings.append(
                {
                    "code": "unreadable_dir",
                    "path": project.name,
                    "message": f"无法解析课题目录 {project.name}: {exc}",
                }
            )
            continue

        if not is_within(project_real, root_real):
            warnings.append(
                {
                    "code": "escape_link",
                    "path": project.name,
                    "message": f"课题链接 {project.name} 指向仓库根目录之外，已拒绝",
                }
            )
            continue
        if project_real in seen_projects:
            warnings.append(
                {
                    "code": "duplicate_link",
                    "path": project.name,
                    "message": f"课题链接 {project.name} 与 {seen_projects[project_real]} 指向同一真实目录，已去重",
                }
            )
            continue

        progress = project_real / "PROGRESS.md"
        if is_broken_symlink(progress):
            warnings.append(
                {
                    "code": "broken_link",
                    "path": f"{project.name}/PROGRESS.md",
                    "message": f"{project.name}/PROGRESS.md 是损坏的符号链接，已跳过",
                }
            )
            continue
        if not progress.is_file():
            continue
        try:
            progress_real = progress.resolve(strict=True) if is_link_entry(progress) else progress
        except OSError as exc:
            warnings.append(
                {
                    "code": "unreadable_card",
                    "path": f"{project.name}/PROGRESS.md",
                    "message": f"无法解析总控台 {project.name}/PROGRESS.md: {exc}",
                }
            )
            continue
        if not is_within(progress_real, root_real):
            warnings.append(
                {
                    "code": "escape_link",
                    "path": f"{project.name}/PROGRESS.md",
                    "message": f"总控台链接 {project.name}/PROGRESS.md 指向仓库根目录之外，已拒绝",
                }
            )
            continue

        seen_projects[project_real] = project.name
        files.append((progress_real, project.name, "progress"))

        tracks_dir = project_real / "tracks"
        tracks: list[Path] = []
        seen_tracks: dict[Path, str] = {}
        has_tracks_dir = False

        if is_broken_symlink(tracks_dir):
            warnings.append(
                {
                    "code": "broken_link",
                    "path": f"{project.name}/tracks",
                    "message": f"{project.name}/tracks 是损坏的符号链接，已跳过",
                }
            )
        elif tracks_dir.exists() and tracks_dir.is_dir():
            tracks_dir_real = tracks_dir.resolve(strict=True) if is_link_entry(tracks_dir) else tracks_dir
            if not is_within(tracks_dir_real, root_real):
                warnings.append(
                    {
                        "code": "escape_link",
                        "path": f"{project.name}/tracks",
                        "message": f"{project.name}/tracks 指向仓库根目录之外，已拒绝",
                    }
                )
            else:
                has_tracks_dir = True
                try:
                    raw_tracks = [(p, is_link_entry(p)) for p in tracks_dir_real.iterdir()]
                    raw_tracks.sort(key=lambda item: (1 if item[1] else 0, item[0].name.lower()))
                    track_entries = raw_tracks
                except OSError as exc:
                    warnings.append(
                        {
                            "code": "unreadable_dir",
                            "path": f"{project.name}/tracks",
                            "message": f"无法列出 {project.name}/tracks: {exc}",
                        }
                    )
                    track_entries = []
                for track, track_is_link in track_entries:
                    if track.name.startswith(("_", ".")):
                        continue
                    rel_hint = f"{project.name}/tracks/{track.name}"
                    if is_broken_symlink(track):
                        warnings.append(
                            {
                                "code": "broken_link",
                                "path": rel_hint,
                                "message": f"支线卡 {rel_hint} 是损坏的符号链接，已跳过",
                            }
                        )
                        continue
                    try:
                        if not track.is_file() or track.suffix.lower() != ".md":
                            continue
                        track_real = track.resolve(strict=True) if track_is_link else track
                    except OSError as exc:
                        warnings.append(
                            {
                                "code": "unreadable_card",
                                "path": rel_hint,
                                "message": f"无法解析支线卡 {rel_hint}: {exc}",
                            }
                        )
                        continue
                    if not is_within(track_real, root_real):
                        warnings.append(
                            {
                                "code": "escape_link",
                                "path": rel_hint,
                                "message": f"支线卡链接 {rel_hint} 指向仓库根目录之外，已拒绝",
                            }
                        )
                        continue
                    if track_real in seen_tracks:
                        warnings.append(
                            {
                                "code": "duplicate_link",
                                "path": rel_hint,
                                "message": f"支线卡链接 {rel_hint} 与 {seen_tracks[track_real]} 指向同一文件，已去重",
                            }
                        )
                        continue
                    seen_tracks[track_real] = rel_hint
                    tracks.append(track_real)
                    files.append((track_real, project.name, "track"))

        projects.append(
            {
                "name": project.name,
                "tracks": tracks,
                "has_tracks_dir": has_tracks_dir,
                "progress": progress_real,
            }
        )

    by_path = _read_files(files, limit)

    output_projects: list[dict] = []
    for project in projects:
        p_path = project["progress"]
        p_text, p_bytes, p_mtime, p_trunc, p_err = by_path[p_path]
        if p_err is not None or p_text is None:
            warnings.append(
                {
                    "code": "unreadable_card",
                    "path": p_path.relative_to(root_real).as_posix(),
                    "message": f"无法读取总控台 {p_path.name}: {p_err}",
                }
            )
            p_card = {
                "kind": "progress",
                "file": p_path.relative_to(root_real).as_posix(),
                "abs_path": p_path.as_posix(),
                "uri": p_path.as_uri(),
                "title": p_path.name,
                "project_label": "",
                "id": "PROGRESS",
                "aliases": [],
                "workspaces": [],
                "updated_at": "",
                "effective_updated": "",
                "display_updated": "",
                "updated_source": "unknown",
                "_sort_ts": 0.0,
                "state": "unknown",
                "state_source": "unknown",
                "status": "",
                "next": "",
                "summary": "",
                "mtime": "",
                "date_in_card": "",
                "bytes_read": 0,
                "truncated": False,
            }
        else:
            p_card = summarize(p_path, p_text, p_bytes, p_mtime, p_trunc, root_real, "progress")
            warnings.extend(detect_index_drift(project["name"], p_text, p_trunc, project["tracks"]))

        track_cards: list[dict] = []
        for track in project["tracks"]:
            t_text, t_bytes, t_mtime, t_trunc, t_err = by_path[track]
            if t_err is not None or t_text is None:
                warnings.append(
                    {
                        "code": "unreadable_card",
                        "path": track.relative_to(root_real).as_posix(),
                        "message": f"无法读取支线卡 {track.name}: {t_err}",
                    }
                )
                continue
            track_cards.append(summarize(track, t_text, t_bytes, t_mtime, t_trunc, root_real, "track"))

        # Deterministic sort: active/in-progress first, then latest effective_updated desc, then relative path asc
        track_cards.sort(
            key=lambda c: (STATE_PRIORITY.get(c["state"], 3), -c["_sort_ts"], c["file"].lower())
        )

        # Compute project latest timestamp from its tracks (or PROGRESS.md for single-track projects)
        ts_candidates = track_cards if track_cards else [p_card]
        best_card = max(ts_candidates, key=lambda c: c["_sort_ts"])
        latest_ts = best_card["_sort_ts"]
        latest_date = best_card["effective_updated"] or p_card["effective_updated"]
        latest_display = best_card["display_updated"] or p_card["display_updated"]

        active_count = sum(1 for c in track_cards if c["state"] == "active")
        is_single_track = len(track_cards) == 0

        cards = [p_card] + track_cards
        output_projects.append(
            {
                "name": project["name"],
                "label": p_card.get("project_label", ""),
                "latest_updated": latest_date,
                "latest_display": latest_display,
                "_latest_ts": latest_ts,
                "is_single_track": is_single_track,
                "active_tracks": active_count,
                "track_count": len(track_cards),
                "cards": cards,
            }
        )

    # Sort projects: projects with active work first, then latest updated desc, then name asc
    output_projects.sort(
        key=lambda p: (
            0 if (p["active_tracks"] > 0 or (p["is_single_track"] and p["cards"][0]["state"] == "active")) else 1,
            -p["_latest_ts"],
            p["name"].lower(),
        )
    )

    # Assign deterministic display codes (1, 2, 2a, 2b, ...) and strip internal sort keys
    for p_idx, p in enumerate(output_projects, start=1):
        p["code"] = str(p_idx)
        p.pop("_latest_ts", None)
        t_idx = 0
        for c in p["cards"]:
            c.pop("_sort_ts", None)
            if c["kind"] == "track":
                c["code"] = str(p_idx) if p["track_count"] == 1 else f"{p_idx}{_track_letter(t_idx)}"
                c["alt_code"] = f"{p_idx}.{t_idx + 1}"
                t_idx += 1

    matched_cwd = _annotate_workspace(output_projects, root_real, cwd)

    active_targets = [
        {"project": p["name"], "track": c["id"], "code": c["code"], "file": c["file"], "state": c["state"]}
        for p in output_projects
        for c in p["cards"]
        if c["kind"] == "track" and c["state"] == "active"
    ]
    active_targets.extend(
        {"project": p["name"], "track": None, "code": p["code"], "file": p["cards"][0]["file"], "state": "active"}
        for p in output_projects if p["is_single_track"] and p["cards"][0]["state"] == "active"
    )
    auto_select = active_targets[0] if len(active_targets) == 1 else None

    return {
        "mode": "handoff",
        "root": root_real.as_posix(),
        "cwd": matched_cwd or (str(cwd) if cwd else ""),
        "read_limit": limit,
        "projects": output_projects,
        "project_count": len(output_projects),
        "track_count": sum(p["track_count"] for p in output_projects),
        "active_track_count": sum(p["active_tracks"] for p in output_projects),
        "auto_select": auto_select,
        "warnings": warnings,
    }


def route_handoff(result, query=None):
    """One decision per discovery snapshot, shared by the CLI and hooks."""
    decision = {"action": "SELECT_PROJECT", "target": None}
    result["decision"] = decision
    if not result["projects"]:
        decision["action"] = "EMPTY"
    elif query is None:
        if result.get("auto_select"):
            decision.update(action="LOCKED", target=result["auto_select"])
    else:
        hits = match_cards(result, query)
        rank = min((hit["rank"] for hit in hits), default=None)
        best = [hit for hit in hits if hit["rank"] == rank]
        result.update(query=query, matches=hits, best_rank=rank, selected=best)
        if not best:
            decision["action"] = "NO_MATCH"
        elif len({hit["project"] for hit in best}) == 1:
            project = next(p for p in result["projects"] if p["name"] == best[0]["project"])
            if not project["is_single_track"]:
                decision["action"] = "SELECT_TRACK"
            if len(best) == 1 and rank <= 2:
                hit = best[0]
                if not hit["track"] and not project["is_single_track"]:
                    tracks = [c for c in project["cards"] if c["kind"] == "track"]
                    active = [c for c in tracks if c["state"] == "active"]
                    result["selected"] = [
                        dict(hit, source="project_tracks", track=c["id"], file=c["file"],
                             code=c["code"], state=c["state"]) for c in active or tracks]
                    if len(active) != 1:
                        return decision
                    hit = result["selected"][0]
                if hit["state"] == "active" or hit["source"] in {"id/alias", "code", "project_exact"} or normalize(query) == normalize(Path(hit["file"]).stem):
                    decision.update(action="LOCKED", target=hit)
    return decision


def match_cards(result: dict, query: str) -> list[dict]:
    q = normalize(query)
    if not q:
        return []

    # Support shorthand code selection: "1", "2", "2a", "2b", "2.1", "1.1"
    m_code = CODE_QUERY_RE.match(q)
    if m_code:
        p_num = int(m_code.group(1))
        letter = m_code.group(2)
        dot_num = int(m_code.group(3)) if m_code.group(3) else None
        if 1 <= p_num <= len(result["projects"]):
            project = result["projects"][p_num - 1]
            tracks = [c for c in project["cards"] if c["kind"] == "track"]
            if letter is not None:
                t_idx = ord(letter) - ord("a")
                if 0 <= t_idx < len(tracks):
                    c = tracks[t_idx]
                    return [
                        {
                            "project": project["name"],
                            "rank": 0,
                            "source": "code",
                            "track": c["id"],
                            "code": c.get("code", q),
                            "state": c["state"],
                            "file": c["file"],
                        }
                    ]
            elif dot_num is not None:
                t_idx = dot_num - 1
                if 0 <= t_idx < len(tracks):
                    c = tracks[t_idx]
                    return [
                        {
                            "project": project["name"],
                            "rank": 0,
                            "source": "code",
                            "track": c["id"],
                            "code": c.get("code", q),
                            "state": c["state"],
                            "file": c["file"],
                        }
                    ]
            else:
                if not tracks:
                    p_card = project["cards"][0]
                    return [
                        {
                            "project": project["name"],
                            "rank": 0,
                            "source": "code",
                            "track": None,
                            "code": str(p_num),
                            "state": p_card["state"],
                            "file": p_card["file"],
                        }
                    ]
                active = [c for c in tracks if c["state"] == "active"]
                if len(active) == 1:
                    c = active[0]
                    return [
                        {
                            "project": project["name"],
                            "rank": 0,
                            "source": "code",
                            "track": c["id"],
                            "code": c.get("code", str(p_num)),
                            "state": c["state"],
                            "file": c["file"],
                        }
                    ]
                targets = active if active else tracks
                return [
                    {
                        "project": project["name"],
                        "rank": 0,
                        "source": "code",
                        "track": c["id"],
                        "code": c.get("code", ""),
                        "state": c["state"],
                        "file": c["file"],
                    }
                    for c in targets
                ]

    hits: list[dict] = []
    for project in result["projects"]:
        project_name = normalize(project["name"])
        if q == project_name:
            hits.append(
                {
                    "project": project["name"],
                    "rank": 1,
                    "source": "project_exact",
                    "track": None,
                    "state": project["cards"][0]["state"] if project["is_single_track"] else ("active" if project["active_tracks"] else "completed"),
                    "file": project["cards"][0]["file"],
                }
            )
        elif q in project_name:
            hits.append(
                {
                    "project": project["name"],
                    "rank": 2,
                    "source": "project_substring",
                    "track": None,
                    "state": project["cards"][0]["state"] if project["is_single_track"] else ("active" if project["active_tracks"] else "completed"),
                    "file": project["cards"][0]["file"],
                }
            )
        for card in project["cards"]:
            if card["kind"] != "track":
                if not (project["is_single_track"] and card["kind"] == "progress"):
                    continue
                aliases = {normalize(str(x)) for x in card.get("aliases", [])}
                title = normalize(card["title"])
                label = normalize(project.get("label", ""))
                body = normalize(" ".join([card.get("status", ""), card.get("next", ""), card.get("summary", "")]))
                if q == normalize(card["id"]) or q in aliases:
                    rank, source = 0, "id/alias"
                elif (title and q in title) or (label and q in label):
                    rank, source = 2, "title"
                elif q in body:
                    rank, source = 3, "bounded fallback"
                else:
                    continue
                hits.append(
                    {
                        "project": project["name"],
                        "rank": rank,
                        "source": source,
                        "track": None,
                        "state": card["state"],
                        "file": card["file"],
                    }
                )
                continue
            aliases = {normalize(str(x)) for x in card.get("aliases", [])}
            stem = normalize(Path(card["file"]).stem)
            title = normalize(card["title"])
            body = normalize(" ".join([card.get("status", ""), card.get("next", ""), card.get("summary", "")]))
            if q == normalize(card["id"]) or q in aliases:
                rank, source = 0, "id/alias"
            elif q == stem or q in stem:
                rank, source = 1, "filename"
            elif q in title:
                rank, source = 2, "title"
            elif q in body:
                rank, source = 3, "bounded fallback"
            else:
                continue
            hits.append(
                {
                    "project": project["name"],
                    "rank": rank,
                    "source": source,
                    "track": card["id"],
                    "state": card["state"],
                    "file": card["file"],
                }
            )
    ranked = sorted(hits, key=lambda x: (x["rank"], x.get("file") or x["project"]))
    deduped: list[dict] = []
    seen_targets: set[tuple[str, object, str]] = set()
    for item in ranked:
        key = (item["project"], item.get("track"), item.get("file", ""))
        if key in seen_targets:
            continue
        seen_targets.add(key)
        deduped.append(item)
    return deduped


def parse_qa_readme(text: str) -> dict:
    """Parse qa_notes/README.md table without opening any sealed volume."""
    h1 = H1_RE.search(text)
    sealed: list[dict[str, str]] = []
    open_items: list[dict[str, str]] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|") or stripped.startswith("| :---") or stripped.startswith("|---"):
            continue
        cells = [c.strip() for c in stripped.strip("|").split("|")]
        if len(cells) < 5 or "编号" in cells[0] or "分册" in cells[1]:
            continue
        num = re.sub(r"\*+", "", cells[0]).strip()
        entry = {
            "id": num,
            "file_col": cells[1],
            "topic": clean_one_liner(cells[2], 80),
            "status": cells[3],
            "summary": clean_one_liner(cells[4], 140),
        }
        if "已封箱" in cells[3] or "✅" in cells[3]:
            sealed.append(entry)
        else:
            open_items.append(entry)
    return {
        "title": h1.group(1).strip() if h1 else "qa_notes",
        "sealed_count": len(sealed),
        "sealed": sealed,
        "open_items": open_items,
    }


def discover_qa(root: Path, limit: int) -> dict:
    """Read-only QA index discovery; strictly never opens sealed volumes or falls back to handoff."""
    if not root.exists():
        raise RuntimeError(f"agent-hub 根目录不存在或为断链: {root}")
    root_real = root.resolve(strict=True)
    if not valid_root(root_real):
        raise RuntimeError(
            f"不是有效的 agent-hub 根目录: {root}（需含 AGENTS.md、_shared/README.md 及至少一个含 PROGRESS.md 的课题）"
        )

    warnings: list[dict[str, str]] = []
    targets: list[tuple[Path, str]] = []
    seen_readmes: set[Path] = set()

    for project in sorted(root_real.iterdir(), key=lambda p: (1 if is_link_entry(p) else 0, p.name.lower())):
        if project.name.startswith(("_", ".")) or project.name == "hub-sync":
            continue
        if is_broken_symlink(project):
            warnings.append({"code": "broken_link", "path": project.name, "message": f"断链目录 {project.name} 已跳过"})
            continue
        if not project.is_dir():
            continue
        project_real = project.resolve(strict=True)
        if not is_within(project_real, root_real):
            warnings.append({"code": "escape_link", "path": project.name, "message": f"越界目录 {project.name} 已拒绝"})
            continue
        readme = project_real / "references" / "qa_notes" / "README.md"
        if is_broken_symlink(readme):
            warnings.append(
                {"code": "broken_link", "path": f"{project.name}/references/qa_notes/README.md", "message": "答疑索引是断链"}
            )
            continue
        if not readme.is_file():
            continue
        readme_real = readme.resolve(strict=True)
        if not is_within(readme_real, root_real):
            warnings.append(
                {"code": "escape_link", "path": f"{project.name}/references/qa_notes/README.md", "message": "答疑索引指向根外，已拒绝"}
            )
            continue
        if readme_real in seen_readmes:
            warnings.append(
                {
                    "code": "duplicate_link",
                    "path": f"{project.name}/references/qa_notes/README.md",
                    "message": "答疑索引与已有目录指向同一文件，已去重",
                }
            )
            continue
        seen_readmes.add(readme_real)
        targets.append((readme_real, project.name))

    by_path = _read_files([(p, name, "qa") for p, name in targets], limit)

    indexes: list[dict] = []
    for readme_real, project_name in targets:
        text, nbytes, mtime_ns, truncated, err = by_path[readme_real]
        rel = readme_real.relative_to(root_real).as_posix()
        if err is not None or text is None:
            warnings.append({"code": "unreadable_card", "path": rel, "message": f"无法读取答疑索引: {err}"})
            continue
        parsed = parse_qa_readme(text)
        indexes.append(
            {
                "project": project_name,
                "file": rel,
                "uri": readme_real.as_uri(),
                "title": parsed["title"],
                "sealed_count": parsed["sealed_count"],
                "sealed": parsed["sealed"],
                "open_items": parsed["open_items"],
                "mtime": time.strftime("%Y-%m-%d %H:%M", time.localtime(mtime_ns / 1_000_000_000)),
                "bytes_read": nbytes,
                "truncated": truncated,
            }
        )

    return {
        "mode": "qa",
        "root": root_real.as_posix(),
        "read_limit": limit,
        "index_count": len(indexes),
        "indexes": indexes,
        "message": "没有答疑索引" if not indexes else f"发现 {len(indexes)} 个答疑索引",
        "warnings": warnings,
    }


def _collect_project_tools(root_real: Path, project_name: str | None) -> list[str]:
    """Read optional frontmatter `tools: [...]` from a project's PROGRESS.md."""
    if not project_name:
        return []
    proj_dir = root_real / project_name
    prog = proj_dir / "PROGRESS.md"
    if not prog.is_file():
        return []
    try:
        real_prog = prog.resolve(strict=True)
        if not is_within(real_prog, root_real):
            return []
        raw = real_prog.read_bytes()[:4096].decode("utf-8", errors="replace")
    except OSError:
        return []
    meta = frontmatter(raw)
    tools_val = meta.get("tools")
    if isinstance(tools_val, list):
        return [str(x).strip() for x in tools_val if str(x).strip()]
    if isinstance(tools_val, str) and tools_val.strip():
        return [x.strip() for x in tools_val.split(",") if x.strip()]
    return []


def discover_tools(root: Path, limit: int = 4096, project: str | None = None) -> dict:
    """Read-only discovery of unified tool skills under `_tools/{core,pro,custom}/`."""
    if not root.exists():
        raise RuntimeError(f"agent-hub 根目录不存在或为断链: {root}")
    root_real = root.resolve(strict=True)
    if not valid_root(root_real):
        raise RuntimeError(
            f"不是有效的 agent-hub 根目录: {root}（需含 AGENTS.md、_shared/README.md）"
        )

    warnings: list[dict[str, str]] = []
    tools_root = root_real / "_tools"
    targets: list[tuple[Path, str, str]] = []  # (skill_md_real, default_tier, dir_name)
    seen_real: set[Path] = set()

    if tools_root.is_dir():
        try:
            tools_root_real = tools_root.resolve(strict=True)
            if not is_within(tools_root_real, root_real):
                warnings.append({"code": "escape_link", "path": "_tools", "message": "越界目录 _tools 已拒绝"})
                tools_root_real = None
        except OSError:
            warnings.append({"code": "broken_link", "path": "_tools", "message": "断链目录 _tools 已跳过"})
            tools_root_real = None

        if tools_root_real is not None:
            # Scan standard tier folders (_tools/core, _tools/pro, _tools/custom) first,
            # plus any direct `_tools/<tool>/SKILL.md` fallback as tier='custom'.
            scan_buckets: list[tuple[Path, str]] = []
            for tier in TOOL_TIERS:
                tdir = tools_root_real / tier
                if is_broken_symlink(tdir):
                    warnings.append({"code": "broken_link", "path": f"_tools/{tier}", "message": f"断链目录 _tools/{tier} 已跳过"})
                    continue
                if tdir.is_dir():
                    tdir_real = tdir.resolve(strict=True)
                    if not is_within(tdir_real, root_real):
                        warnings.append({"code": "escape_link", "path": f"_tools/{tier}", "message": f"越界目录 _tools/{tier} 已拒绝"})
                        continue
                    scan_buckets.append((tdir_real, tier))

            def _register_tool_dir(tool_dir: Path, tier: str, rel_label: str) -> None:
                if is_broken_symlink(tool_dir):
                    warnings.append({"code": "broken_link", "path": rel_label, "message": f"断链工具目录 {rel_label} 已跳过"})
                    return
                if not tool_dir.is_dir():
                    return
                tool_real = tool_dir.resolve(strict=True)
                if not is_within(tool_real, root_real):
                    warnings.append({"code": "escape_link", "path": rel_label, "message": f"越界工具目录 {rel_label} 已拒绝"})
                    return
                skill_md = tool_real / "SKILL.md"
                if is_broken_symlink(skill_md):
                    warnings.append({"code": "broken_link", "path": f"{rel_label}/SKILL.md", "message": "工具 SKILL.md 是断链"})
                    return
                if not skill_md.is_file():
                    return
                skill_real = skill_md.resolve(strict=True)
                if not is_within(skill_real, root_real):
                    warnings.append({"code": "escape_link", "path": f"{rel_label}/SKILL.md", "message": "工具 SKILL.md 指向根外，已拒绝"})
                    return
                if skill_real in seen_real:
                    warnings.append({"code": "duplicate_link", "path": rel_label, "message": "工具与已有条目指向同一文件，已去重"})
                    return
                seen_real.add(skill_real)
                targets.append((skill_real, tier, tool_dir.name))

            for bucket_dir, tier in scan_buckets:
                for entry in sorted(bucket_dir.iterdir(), key=lambda p: (1 if is_link_entry(p) else 0, p.name.lower())):
                    if entry.name.startswith(("_", ".")):
                        continue
                    _register_tool_dir(entry, tier, f"_tools/{tier}/{entry.name}")

            for entry in sorted(tools_root_real.iterdir(), key=lambda p: (1 if is_link_entry(p) else 0, p.name.lower())):
                if entry.name.startswith(("_", ".")) or entry.name in TOOL_TIERS:
                    continue
                if entry.is_dir() and (entry / "SKILL.md").exists():
                    _register_tool_dir(entry, "custom", f"_tools/{entry.name}")

    by_path = _read_files([(p, name, "tool") for p, _tier, name in targets], min(limit, 4096))

    rec_norm = {normalize(x) for x in _collect_project_tools(root_real, project)}
    raw_tools: list[dict] = []
    seen_ids: dict[str, str] = {}

    for skill_real, default_tier, dir_name in targets:
        text, _nbytes, _mtime_ns, _trunc, err = by_path[skill_real]
        rel = skill_real.relative_to(root_real).as_posix()
        if err is not None or text is None:
            warnings.append({"code": "unreadable_card", "path": rel, "message": f"无法读取工具入口: {err}"})
            continue
        meta = frontmatter(text)
        tool_id = str(meta.get("name") or dir_name).strip() or dir_name
        norm_id = normalize(tool_id)
        if norm_id in seen_ids:
            warnings.append(
                {
                    "code": "duplicate_tool_id",
                    "path": rel,
                    "message": f"工具 id '{tool_id}' 与 {seen_ids[norm_id]} 重复",
                }
            )
            continue
        seen_ids[norm_id] = rel

        h1 = H1_RE.search(text)
        title = str(meta.get("title") or (h1.group(1).strip() if h1 else tool_id)).strip()
        title = clean_one_liner(title, 48, keep_code=False)

        raw_cat = normalize(str(meta.get("category") or "general")) or "general"
        raw_tier = normalize(str(meta.get("tier") or default_tier))
        tier = raw_tier if raw_tier in TOOL_TIER_LABELS else default_tier

        aliases_val = meta.get("aliases")
        if isinstance(aliases_val, list):
            aliases = [str(x).strip() for x in aliases_val if str(x).strip()]
        elif isinstance(aliases_val, str) and aliases_val.strip():
            aliases = [x.strip() for x in aliases_val.split(",") if x.strip()]
        else:
            aliases = []

        desc_raw = str(meta.get("description") or "").strip()
        summary_raw = str(meta.get("summary") or "").strip()
        if not summary_raw and desc_raw:
            summary_raw = re.split(r"[。！？\n]", desc_raw, maxsplit=1)[0].strip()
        summary = clean_one_liner(summary_raw or title, 110, keep_code=True)

        is_rec = norm_id in rec_norm or any(normalize(a) in rec_norm for a in aliases)
        raw_tools.append(
            {
                "id": tool_id,
                "title": title,
                "category": raw_cat,
                "tier": tier,
                "aliases": aliases,
                "summary": summary,
                "description": clean_one_liner(desc_raw, 260, keep_code=False) if desc_raw else "",
                "file": rel,
                "abs_path": skill_real.as_posix(),
                "uri": skill_real.as_uri(),
                "recommended": is_rec,
            }
        )

    # Group by category in deterministic order and assign compact codes (1a, 1b, 2a, 2b...)
    by_cat: dict[str, list[dict]] = {}
    for t in raw_tools:
        by_cat.setdefault(t["category"], []).append(t)

    known_cats = [c for c in TOOL_CATEGORY_ORDER if c in by_cat]
    extra_cats = sorted(c for c in by_cat if c not in TOOL_CATEGORY_ORDER)
    ordered_cats = known_cats + extra_cats

    categories: list[dict] = []
    flat_tools: list[dict] = []
    tier_rank = {"pro": 0, "core": 1, "custom": 2}
    for c_idx, cat in enumerate(ordered_cats, start=1):
        items = sorted(by_cat[cat], key=lambda t: (tier_rank.get(t["tier"], 9), t["id"].lower()))
        for t_idx, t in enumerate(items):
            code = f"{c_idx}{_track_letter(t_idx)}"
            t["code"] = code
            t["alt_code"] = f"{c_idx}.{t_idx + 1}"
            flat_tools.append(t)
        categories.append(
            {
                "index": c_idx,
                "id": cat,
                "label": TOOL_CATEGORY_LABELS.get(cat, f"🔧 {cat}"),
                "tools": items,
            }
        )

    return {
        "mode": "tools",
        "root": root_real.as_posix(),
        "project": project or "",
        "tool_count": len(flat_tools),
        "category_count": len(categories),
        "categories": categories,
        "tools": flat_tools,
        "recommended": [t["id"] for t in flat_tools if t["recommended"]],
        "warnings": warnings,
    }


def match_tools(result: dict, query: str) -> list[dict]:
    """Match a tool query against codes, ids, aliases, titles, and summaries."""
    q = normalize(query)
    if not q:
        return []
    tools = result.get("tools", [])
    categories = result.get("categories", [])

    # 1. Code match: "1a", "1.1", "2b", or single-tool category "1"
    m_code = CODE_QUERY_RE.match(q)
    if m_code:
        c_num = int(m_code.group(1))
        letter = m_code.group(2)
        dot_num = int(m_code.group(3)) if m_code.group(3) else None
        if 1 <= c_num <= len(categories):
            cat_tools = categories[c_num - 1]["tools"]
            if letter is not None:
                idx = ord(letter) - ord("a")
                if 0 <= idx < len(cat_tools):
                    t = cat_tools[idx]
                    return [{"tool": t["id"], "code": t["code"], "rank": 0, "source": "code", "file": t["file"], "abs_path": t["abs_path"], "title": t["title"], "tier": t["tier"]}]
            elif dot_num is not None:
                idx = dot_num - 1
                if 0 <= idx < len(cat_tools):
                    t = cat_tools[idx]
                    return [{"tool": t["id"], "code": t["code"], "rank": 0, "source": "code", "file": t["file"], "abs_path": t["abs_path"], "title": t["title"], "tier": t["tier"]}]
            else:
                return [
                    {"tool": t["id"], "code": t["code"], "rank": 0, "source": "category_code", "file": t["file"], "abs_path": t["abs_path"], "title": t["title"], "tier": t["tier"]}
                    for t in cat_tools
                ]

    hits: list[dict] = []
    for t in tools:
        tid = normalize(t["id"])
        aliases = [normalize(a) for a in t.get("aliases", [])]
        title = normalize(t.get("title", ""))
        summary = normalize(t.get("summary", ""))
        desc = normalize(t.get("description", ""))

        if q == tid or q in aliases:
            rank, source = 0, "id/alias"
        elif q in tid or any(q in a or (len(a) >= 2 and a in q) for a in aliases) or (title and q in title):
            rank, source = 1, "name/title"
        elif (summary and q in summary) or (desc and q in desc):
            rank, source = 2, "summary"
        else:
            continue
        hits.append(
            {
                "tool": t["id"],
                "code": t["code"],
                "rank": rank,
                "source": source,
                "file": t["file"],
                "abs_path": t["abs_path"],
                "title": t["title"],
                "tier": t["tier"],
            }
        )
    hits.sort(key=lambda h: (h["rank"], h["code"], h["tool"]))
    return hits


def _render_tools_card(result: dict) -> str:
    lines: list[str] = []
    if result["tool_count"] == 0:
        lines.append("扫描到 `_tools/` 下当前为 **0 个工具技能**。")
        lines.append("")
        lines.append("可将开源工具放入 `_tools/core/<name>/SKILL.md`，或将个人/课题组自定义工具放入 `_tools/custom/<name>/SKILL.md`。")
    else:
        proj_note = f"（当前课题 `{result['project']}` 常用已置顶 ⭐）" if result.get("project") and result.get("recommended") else ""
        lines.append(f"扫描到 `_tools/` 下有 **{result['tool_count']} 个按需工具**{proj_note}（未调用前 0 上下文占用）：")
        lines.append("")

        rec_tools = [t for t in result["tools"] if t.get("recommended")]
        if rec_tools:
            lines.append("⭐ **当前课题常用**")
            for t in rec_tools:
                tier_tag = f" `[{TOOL_TIER_LABELS.get(t['tier'], t['tier'])}]`" if t["tier"] != "core" else ""
                link = f"[{t['id']}]({t['uri']})" if t.get("uri") else f"`{t['id']}`"
                lines.append(f"   * `{t['code']}` {link}{tier_tag}（{t['title']}）— {t['summary']}")
            lines.append("")

        rec_codes: list[str] = []
        for cat in result["categories"]:
            lines.append(f"{cat['index']}. **{cat['label']}**")
            for t in cat["tools"]:
                tier_tag = f" `[{TOOL_TIER_LABELS.get(t['tier'], t['tier'])}]`" if t["tier"] != "core" else ""
                link = f"[{t['id']}]({t['uri']})" if t.get("uri") else f"`{t['id']}`"
                lines.append(f"   * `{t['code']}` {link}{tier_tag}（{t['title']}）— {t['summary']}")
                rec_codes.append(t["code"])

        lines.append("")
        if "query" in result:
            selected = result.get("selected", [])
            if not selected:
                lines.append(f"工具关键词 `{result['query']}` 零命中，请回复上方代号（如 `1a`、`2a`）或工具名启用。")
            elif len(selected) == 1:
                hit = selected[0]
                lines.append(f"工具关键词 `{result['query']}` 唯一命中：`{hit['code']}` `{hit['tool']}`（`{hit['file']}`）")
            else:
                lines.append(f"工具关键词 `{result['query']}` 命中多个工具，请回复代号确认：")
                for hit in selected:
                    lines.append(f"* `{hit['code']}` `{hit['tool']}`（{hit['title']}，`{hit['file']}`）")
        else:
            examples = "、".join(f"`{c}`" for c in rec_codes[:3])
            lines.append(
                f"请回复代号（如 {examples}）直接启用，或附带任务一步直达（如 `1a 帮我检查某质粒读码框` / `用 测序 填表`）。"
            )

    if result.get("warnings"):
        lines.append("")
        lines.append("> ⚠️ **发现异常提醒**")
        for w in result["warnings"]:
            lines.append(f"> - `[{w['code']}]` `{w['path']}`: {w['message']}")
    return "\n".join(lines)


def _state_badge(card: dict) -> str:
    badge = STATE_BADGES.get(card["state"], "⚪ 状态未标注")
    if card.get("state_source") == "fallback":
        badge += "[低置信度]"
    return badge


def _workspace_suffix(card: dict) -> str:
    ws = card.get("workspace_match")
    if ws:
        return f"；与当前工作区 *`{ws}`* 对应"
    return ""


def render_tree(result: dict) -> str:
    """Render clickable, publication-grade Markdown card matching user's preferred handoff format."""
    if result.get("mode") == "tools":
        return _render_tools_card(result)
    lines: list[str] = []
    if result.get("mode") == "qa":
        if not result["indexes"]:
            lines.append("没有答疑索引（不回退到普通课题接力）")
        else:
            lines.append(f"扫描到 **{result['index_count']} 个答疑索引**（仅读索引，未打开已封箱分册）：")
            lines.append("")
            for idx, item in enumerate(result["indexes"], start=1):
                link = f"[README.md]({item['uri']})" if item.get("uri") else item["file"]
                lines.append(
                    f"{idx}. `{item['project']}`（已封箱 {item['sealed_count']} 册 | 最近更新：`{item['mtime']}`）—— {link}"
                )
                for s in item["sealed"]:
                    lines.append(f"   * [已封箱 {s['id']}] {s['topic']}")
                for o in item["open_items"]:
                    lines.append(f"   * [待续 {o['id']}] {o['topic']}：{o['summary']}")
        if result.get("warnings"):
            lines.append("")
            lines.append("> ⚠️ **警告**")
            for w in result["warnings"]:
                lines.append(f"> - `[{w['code']}]` `{w['path']}`: {w['message']}")
        return "\n".join(lines)

    if result["project_count"] == 0:
        lines.append("扫描到 `agent-hub` 当前为 **0 个课题**（首次使用冷启动模式）：")
        lines.append("")
        lines.append("请告诉我以下 3 件事，我立即为你同步建好 `agent-hub/<课题名>/` 进度档案（基于 `_template/`）以及平级 `../<工作区目录>/` 数据文件夹：")
        lines.append("1. **课题简称**（全小写连字符，如 `rna-seq-study`）与中文课题名称")
        lines.append("2. **一句话研究目标 / 当前做到哪了**")
        lines.append("3. **平级外置数据工作区目录名**（默认与课题简称同名并自动在 `agent-hub` 平级创建，大文件与代码工程放这里、绝不入 `agent-hub`；如已有目录或无需外置目录请注明）")
        if result.get("warnings"):
            lines.append("")
            lines.append("> ⚠️ **发现异常提醒**")
            for w in result["warnings"]:
                lines.append(f"> - `[{w['code']}]` `{w['path']}`: {w['message']}")
        return "\n".join(lines)

    lines.append(f"扫描到 `agent-hub` 下有 **{result['project_count']} 个课题**（按最近修改时间从新到旧排序）：")
    lines.append("")

    recommended_codes: list[str] = []
    for p_idx, project in enumerate(result["projects"], start=1):
        p_card = project["cards"][0]
        latest = project.get("latest_display") or project.get("latest_updated") or "未知"
        label = project.get("label", "").strip()
        meta_part = f"{label} | 最近更新：`{latest}`" if label else f"最近更新：`{latest}`"
        progress_link = f"[PROGRESS.md]({p_card['uri']})" if p_card.get("uri") else "`PROGRESS.md`"
        lines.append(f"{p_idx}. `{project['name']}`（{meta_part}）—— {progress_link}")

        tracks = project["cards"][1:]
        if not tracks:
            badge = _state_badge(p_card)
            note = p_card["summary"] or "无摘要"
            ws_note = _workspace_suffix(p_card)
            lines.append(f"   * 单线（无子课题卡）：{badge}：{note}{ws_note}")
            if p_card["state"] != "completed":
                recommended_codes.append(str(p_idx))
        elif len(tracks) == 1:
            card = tracks[0]
            badge = _state_badge(card)
            basename = Path(card["file"]).name
            card_link = f"[{basename}]({card['uri']})" if card.get("uri") else f"`{basename}`"
            summary = card["summary"] or ("已结项" if card["state"] == "completed" else "无摘要")
            ws_note = _workspace_suffix(card)
            prefix = "活跃支线：" if card["state"] == "active" else "支线："
            lines.append(f"   * {prefix}{card_link}（{badge}：{summary}{ws_note}）")
            if card["state"] == "active":
                recommended_codes.append(str(p_idx))
        else:
            for t_idx, card in enumerate(tracks):
                code = card.get("code") or f"{p_idx}{_track_letter(t_idx)}"
                badge = _state_badge(card)
                basename = Path(card["file"]).name
                card_link = f"[{basename}]({card['uri']})" if card.get("uri") else f"`{basename}`"
                date_tag = card.get("display_updated") or card.get("effective_updated") or card.get("mtime") or "未知"
                summary = card["summary"] or ("已结项" if card["state"] == "completed" else "无摘要")
                ws_note = _workspace_suffix(card)
                lines.append(f"   * `{code}` {card_link}（{badge}，`{date_tag}`：{summary}{ws_note}）")
                if card["state"] == "active":
                    recommended_codes.append(code)

    lines.append("")
    if "query" in result:
        selected = result.get("selected", [])
        best_rank = result.get("best_rank")
        if not selected:
            lines.append(f"关键词 `{result['query']}` 零命中，请回复数字或支线代号选择要接力的课题与支线。")
        elif len(selected) == 1 and best_rank is not None and best_rank <= 2 and result.get("decision", {}).get("action", "LOCKED") == "LOCKED":
            hit = selected[0]
            target = hit["track"] or f"课题 {hit['project']}"
            lines.append(
                f"关键词 `{result['query']}` 唯一命中：`{target}`（来源：{hit['source']}，状态：{STATE_LABELS.get(hit['state'], hit['state'])}，路径：`{hit['file']}`）"
            )
        else:
            tag = "仅低置信度正文提示" if best_rank == 3 else ("请明确选择" if len(selected) == 1 else "存在多命中，请确认")
            lines.append(f"关键词 `{result['query']}` {tag}：")
            for hit in selected:
                target = hit["track"] or f"课题 {hit['project']}"
                lines.append(f"* `{target}`（来源：{hit['source']}，路径：`{hit['file']}`）")
    elif result.get("auto_select"):
        auto = result["auto_select"]
        lines.append(f"唯一进行中目标，可直接锁定：`{auto['track'] or auto['project']}`（`{auto['file']}`）")
    else:
        if recommended_codes:
            examples = "、".join(f"`{c}`" for c in recommended_codes[:4])
            lines.append(f"请回复数字或支线代号（如 {examples} 或关键词）选择要接力的课题与支线。")
        else:
            lines.append("请回复数字、支线代号或关键词选择要接力的课题与支线。")

    if result.get("warnings"):
        lines.append("")
        lines.append("> ⚠️ **发现异常提醒**")
        for w in result["warnings"]:
            lines.append(f"> - `[{w['code']}]` `{w['path']}`: {w['message']}")

    return "\n".join(lines)


def _parse_cli_args(argv: list[str]) -> dict[str, object]:
    """Zero-overhead CLI argument parser (avoids ~4ms argparse import on hot path)."""
    opts: dict[str, object] = {
        "root": None,
        "limit": 4096,
        "query": None,
        "mode": "handoff",
        "format": "card",
        "cwd": os.getcwd(),
        "project": None,
    }
    i = 0
    n = len(argv)
    while i < n:
        arg = argv[i]
        if arg in {"-h", "--help"}:
            print("Usage: discover.py [--root PATH] [--limit N] [--query TEXT] [--mode handoff|qa|tools] [--project NAME] [--format card|tree|json] [--cwd PATH | --no-cwd]")
            raise SystemExit(0)
        if arg == "--no-cwd":
            opts["cwd"] = None
            i += 1
            continue
        if arg in {"--root", "--limit", "--query", "--mode", "--format", "--cwd", "--project"}:
            if i + 1 >= n:
                raise ValueError(f"缺少参数值: {arg}")
            val = argv[i + 1]
            if arg == "--root":
                opts["root"] = Path(val)
            elif arg == "--limit":
                opts["limit"] = int(val)
            elif arg == "--mode":
                if val not in {"handoff", "qa", "tools"}:
                    raise ValueError(f"无效的 --mode: {val}")
                opts["mode"] = val
            elif arg == "--format":
                if val not in {"json", "tree", "card"}:
                    raise ValueError(f"无效的 --format: {val}")
                opts["format"] = val
            elif arg == "--query":
                opts["query"] = val
            elif arg == "--cwd":
                opts["cwd"] = val
            elif arg == "--project":
                opts["project"] = val
            i += 2
            continue
        raise ValueError(f"未知参数: {arg}")
    return opts


def main(argv: list[str] | None = None) -> int:
    configure_stdio()
    started = time.perf_counter()
    try:
        opts = _parse_cli_args(sys.argv[1:] if argv is None else argv)
        root = opts["root"] if opts["root"] is not None else resolve_root()
        limit = max(1024, int(opts["limit"]))
        if opts["mode"] == "qa":
            result = discover_qa(root, limit)
        elif opts["mode"] == "tools":
            result = discover_tools(root, limit, project=opts["project"])  # type: ignore[arg-type]
            if opts["query"] is not None:
                query = str(opts["query"])
                result["query"] = query
                matches = match_tools(result, query)
                result["matches"] = matches
                best_rank = min((item["rank"] for item in matches), default=None)
                result["best_rank"] = best_rank
                result["selected"] = (
                    [item for item in matches if item["rank"] == best_rank]
                    if best_rank is not None
                    else []
                )
        else:
            result = discover(root, limit, cwd=opts["cwd"])
            route_handoff(result, opts["query"])
        result["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 2)
        if opts["format"] in {"tree", "card"}:
            print(render_tree(result))
        else:
            import json

            print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (OSError, RuntimeError, ValueError) as exc:
        import json

        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
