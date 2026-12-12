#!/usr/bin/env python3
"""Write-path guard, concurrency-safe card updater, and full-repo validator for agent-hub.

Pure Python 3.8+ standard library (zero third-party dependencies).
Kept separate from `discover.py` so the ~11 ms handoff hot path pays zero import overhead.

Modes:
  --rev <path>     Compute optimistic-concurrency revision hash & metadata for a card.
  --touch <path>   Lock-protected, atomic, CAS-checked update of frontmatter & session log.
  --check          Validate frontmatter, index drift, relative links, absolute path leaks, and .sh hygiene.

Exit codes:
  0  Success (check passed with 0 errors / touch succeeded / rev printed)
  1  Validation errors found (--check)
  2  CLI / path / runtime error
  3  Optimistic concurrency conflict (--touch --expect-rev mismatch)
"""
from __future__ import annotations

import uuid
import hashlib
import json
import os
import random
import re
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

SCRIPT_DIR = str(Path(__file__).resolve().parent)
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import discover

VALID_STATUSES = set(discover.STATE_MAP.keys())
FENCE_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})")
INLINE_CODE_RE = re.compile(r"`[^`\r\n]*`")
MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)\r\n]+)\)")
WIN_ABS_RE = re.compile(r"^[A-Za-z]:[/\\]")
UNIX_HOME_ABS_RE = re.compile(r"^/(?:Users|home|root|mnt|Volumes)/")
RECENT_HEADER_RE = re.compile(r"^(##\s+最近一次会话记录\s*)$", re.MULTILINE)
NEXT_H2_RE = re.compile(r"^##\s+", re.MULTILINE)
PLACEHOLDER_RE = re.compile(r"<[^<>]+>|xxx", re.IGNORECASE)

DEFAULT_LOCK_TIMEOUT = 8.0
DEFAULT_MERGE_WINDOW_HOURS = 6.0


def _normalize_lf(raw: bytes) -> bytes:
    return raw.replace(b"\r\n", b"\n")


def compute_rev(raw: bytes) -> str:
    """Return deterministic 16-char SHA-256 fingerprint (LF-normalized)."""
    return hashlib.sha256(_normalize_lf(raw)).hexdigest()[:16]


class FileLock:
    """Kernel lock. Never unlink the inode while another process can open it."""

    def __init__(self, target_real: Path, timeout: float = DEFAULT_LOCK_TIMEOUT, stale_sec=None):
        folder = Path(tempfile.gettempdir()) / "agent-hub-locks"
        folder.mkdir(exist_ok=True)
        key = hashlib.sha256(os.path.normcase(str(target_real.resolve())).encode()).hexdigest()
        self.lock_path = folder / (key + ".guard")
        self.timeout = timeout
        self._file = None

    def acquire(self):
        if self._file is not None:
            raise RuntimeError("重复获取同一个锁")
        end = time.monotonic() + self.timeout
        stream = self.lock_path.open("a+b")
        try:
            while True:
                try:
                    stream.seek(0)
                    if os.name == "nt":
                        import msvcrt
                        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                    else:
                        import fcntl
                        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    self._file = stream
                    return
                except (BlockingIOError, PermissionError) as exc:
                    if time.monotonic() >= end:
                        raise TimeoutError("等待写锁超时") from exc
                    time.sleep(random.uniform(.01, .04))
        except BaseException:
            stream.close()
            raise

    def release(self):
        if self._file is not None:
            self._file.close()
            self._file = None

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *args):
        self.release()


def atomic_write_bytes(target: Path, data: bytes) -> None:
    """Atomically write bytes via sibling dot-prefixed temp file + fsync + os.replace."""
    tmp_name = f".{target.name}.{os.getpid()}.{random.randint(10000, 99999)}.tmp"
    tmp_path = target.parent / tmp_name
    try:
        with tmp_path.open("wb") as fh:
            fh.write(data)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        last_err: OSError | None = None
        for attempt in range(8):
            try:
                os.replace(tmp_path, target)
                last_err = None
                break
            except PermissionError as exc:
                last_err = exc
                time.sleep(0.03 * (attempt + 1))
        if last_err is not None:
            raise last_err
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def resolve_target(target_arg: str, root_real: Path) -> Path:
    raw = Path(target_arg)
    candidates = [raw] if raw.is_absolute() else [root_real / raw, Path.cwd() / raw]
    chosen: Path | None = None
    for cand in candidates:
        if cand.exists():
            chosen = cand
            break
    if chosen is None:
        raise FileNotFoundError(f"找不到目标文件: {target_arg}")
    target_real = chosen.resolve(strict=True)
    if not discover.is_within(target_real, root_real):
        raise ValueError(f"目标文件位于 agent-hub 根目录之外，已拒绝: {target_arg}")
    if not target_real.is_file():
        raise ValueError(f"目标路径不是普通文件: {target_arg}")
    return target_real


def _quote_yaml_str(value: str) -> str:
    cleaned = re.sub(r"[\r\n]+", " ", value).strip()
    escaped = cleaned.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _extract_recent_section(text: str) -> str:
    m = RECENT_HEADER_RE.search(text)
    if not m:
        return ""
    body_start = m.end()
    m_next = NEXT_H2_RE.search(text, body_start)
    end = m_next.start() if m_next else len(text)
    return text[m.start() : end].strip()


def inspect_card(target_real: Path, root_real: Path, include_body=False) -> dict:
    raw = target_real.read_bytes()
    text = raw.decode("utf-8-sig", errors="replace")
    meta = discover.frontmatter(text)
    st = target_real.stat()
    mtime_str = time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime))
    return {
        "file": target_real.relative_to(root_real).as_posix(),
        "abs_path": target_real.as_posix(),
        "rev": compute_rev(raw),
        "mtime": mtime_str,
        "mtime_ns": st.st_mtime_ns,
        "size": len(raw),
        "has_frontmatter": bool(meta),
        "id": str(meta.get("id", target_real.stem)),
        "status": str(meta.get("status", "")),
        "updated_at": str(meta.get("updated_at", "")),
        "summary": str(meta.get("summary", "")),
        "recent_log": _extract_recent_section(text),
        **({"body": text} if include_body else {}),
    }


def _merge_summary(existing: str, incoming: str, mode: str) -> str:
    inc = re.sub(r"[\r\n]+", " ", incoming).strip()
    if mode != "append" or not existing.strip():
        return inc
    cur = existing.strip()
    if not inc:
        return cur
    if inc in cur:
        return cur
    if cur in inc:
        return inc
    merged = f"{cur}；{inc}"
    if len(merged) > 180:
        # Keep the newest contribution intact while trimming older prefix gracefully
        keep_cur = max(36, 175 - len(inc))
        trimmed = cur[:keep_cur].rstrip("；;，, ")
        if trimmed.count("`") % 2 == 1:
            last_bt = trimmed.rfind("`")
            if last_bt > 0:
                trimmed = trimmed[:last_bt].rstrip("；;，, ")
        merged = f"{trimmed}…；{inc}"
    return merged


def update_frontmatter_text(
    text: str,
    *,
    card_id: str,
    updated_at: str,
    status: str | None = None,
    summary: str | None = None,
    summary_mode: str = "replace",
    create_if_missing: bool = False,
) -> tuple[str, dict[str, str]]:
    """Update YAML frontmatter keys in place while preserving key order & untouched fields."""
    if status is not None:
        norm_status = discover.normalize(status)
        if norm_status not in VALID_STATUSES:
            raise ValueError(f"无效的 status: {status}（允许：{', '.join(sorted(VALID_STATUSES))}）")
        status_val = norm_status
    else:
        status_val = None

    meta = discover.frontmatter(text)
    existing_summary = str(meta.get("summary", "")).strip()
    final_summary = _merge_summary(existing_summary, summary, summary_mode) if summary is not None else None

    m = discover.FM_RE.match(text)
    if not m:
        if not create_if_missing:
            return text, {
                "updated_at": updated_at,
                "status": status_val or "",
                "summary": final_summary or "",
                "frontmatter_updated": "false",
            }
        fm_lines = [
            "---",
            f"id: {card_id}",
            f"status: {status_val or 'active'}",
            f"updated_at: {updated_at}",
        ]
        if final_summary is not None:
            fm_lines.append(f"summary: {_quote_yaml_str(final_summary)}")
        fm_lines.append("---")
        prefix = "\n".join(fm_lines) + "\n\n"
        return prefix + text.lstrip("\r\n"), {
            "updated_at": updated_at,
            "status": status_val or "active",
            "summary": final_summary or "",
            "frontmatter_updated": "created",
        }

    fm_body = m.group(1)
    fm_lines = fm_body.splitlines()
    updates: dict[str, str] = {"updated_at": updated_at}
    if status_val is not None:
        updates["status"] = status_val
    if final_summary is not None:
        updates["summary"] = _quote_yaml_str(final_summary)

    seen_keys: set[str] = set()
    new_lines: list[str] = []
    replacing_block = False
    for line in fm_lines:
        if replacing_block and (not line.strip() or line.startswith((" ", "\t"))):
            continue
        replacing_block = False
        if ":" in line and not line.startswith((" ", "\t", "#")):
            k = line.split(":", 1)[0].strip()
            if k in updates:
                replacing_block = line.split(":", 1)[1].strip() in {">", ">-", "|", "|-"}
                new_lines.append(f"{k}: {updates[k]}")
                seen_keys.add(k)
                continue
        new_lines.append(line)

    for k in ("status", "updated_at", "summary"):
        if k in updates and k not in seen_keys:
            new_lines.append(f"{k}: {updates[k]}")

    rest = text[m.end() :]
    rebuilt = "---\n" + "\n".join(new_lines) + "\n---\n" + rest
    return rebuilt, {
        "updated_at": updated_at,
        "status": status_val or str(meta.get("status", "")),
        "summary": final_summary if final_summary is not None else existing_summary,
        "frontmatter_updated": "true",
    }


def _parse_recent_block(section_body: str) -> dict[str, object]:
    date_val = ""
    done_val = ""
    next_val = ""
    parallel_entries: list[str] = []
    for line in section_body.splitlines():
        s = line.strip()
        if not s:
            continue
        m_date = re.match(r"^[-*+]\s+\*\*日期\*\*\s*[：:]\s*(.+)$", s)
        if m_date:
            date_val = m_date.group(1).strip()
            continue
        m_done = re.match(r"^[-*+]\s+\*\*做了什么\*\*\s*[：:]\s*(.+)$", s)
        if m_done:
            done_val = m_done.group(1).strip()
            continue
        m_next = re.match(r"^[-*+]\s+\*\*下次接着做什么\*\*\s*[：:]\s*(.+)$", s)
        if m_next:
            next_val = m_next.group(1).strip()
            continue
        m_par = re.match(r"^[-*+]\s+\*\*并行会话（([^）]+)）\*\*\s*[：:]\s*(.+)$", s)
        if m_par:
            parallel_entries.append(f"* **并行会话（{m_par.group(1).strip()}）**：{m_par.group(2).strip()}")
    return {
        "date": date_val,
        "done": done_val,
        "next": next_val,
        "parallel": parallel_entries,
    }


def update_recent_session_log(
    text: str,
    *,
    updated_at: str,
    done: str | None,
    next_step: str | None,
    preserve_recent: bool = False,
    merge_window_hours: float = DEFAULT_MERGE_WINDOW_HOURS,
) -> tuple[str, bool]:
    """Update `## 最近一次会话记录` safely; preserves recent parallel session records."""
    if done is None and next_step is None:
        return text, False

    now_parsed = discover.parse_timestamp(updated_at)
    now_ts = now_parsed[0] if now_parsed else time.time()

    m = RECENT_HEADER_RE.search(text)
    existing = {"date": "", "done": "", "next": "", "parallel": []}
    if m:
        body_start = m.end()
        m_next = NEXT_H2_RE.search(text, body_start)
        sec_end = m_next.start() if m_next else len(text)
        existing = _parse_recent_block(text[body_start:sec_end])
    else:
        sec_end = len(text)

    old_date = str(existing["date"])
    old_done = str(existing["done"])
    old_next = str(existing["next"])
    parallel_lines: list[str] = list(existing["parallel"])  # type: ignore[arg-type]

    should_preserve = preserve_recent
    if not should_preserve and old_date and (old_done or old_next):
        old_parsed = discover.parse_timestamp(old_date)
        if old_parsed is not None:
            delta_hours = abs(now_ts - old_parsed[0]) / 3600.0
            if delta_hours <= merge_window_hours:
                should_preserve = True

    new_done = re.sub(r"[\r\n]+", " ", done).strip() if done is not None else old_done
    new_next = re.sub(r"[\r\n]+", " ", next_step).strip() if next_step is not None else old_next

    merged_parallel = False
    if should_preserve and old_next and new_next != old_next:
        if preserve_recent:
            new_next = old_next + ("；" + new_next if new_next and new_next not in old_next.split("；") else "")
    if should_preserve and (old_done or old_next) and (old_done != new_done or old_next != new_next):
        tag = old_date or "前序"
        entry = f"* **并行会话（{tag}）**：{old_done}" + (f"（待办：{old_next}）" if old_next else "")
        if entry not in parallel_lines:
            parallel_lines.insert(0, entry)
        parallel_lines = parallel_lines[:5]
        merged_parallel = True
    elif not should_preserve:
        # New work block (> merge window) starts clean
        parallel_lines = []

    block_lines = [
        "## 最近一次会话记录",
        f"* **日期**：{updated_at}",
        f"* **做了什么**：{new_done}",
    ]
    block_lines.extend(parallel_lines)
    if new_next:
        block_lines.append(f"* **下次接着做什么**：{new_next}")
    new_block = "\n".join(block_lines) + "\n"

    if m:
        prefix = text[: m.start()]
        suffix = text[sec_end:]
        if suffix and not suffix.startswith("\n"):
            new_block += "\n"
        return prefix + new_block + suffix, merged_parallel

    sep = "\n\n" if text and not text.endswith("\n\n") else ("\n" if text and not text.endswith("\n") else "")
    return text + sep + new_block, merged_parallel


def patch_body(text, edits):
    """Exact, non-overlapping replacements in the original Markdown body."""
    fm = re.match(r"\ufeff?---[ \t]*\n.*?\n---[ \t]*(?:\n|$)", text, re.S)
    if not fm or not isinstance(edits, list) or not edits:
        raise ValueError("正文补丁需要有效的 frontmatter 和非空数组")
    marker = RECENT_HEADER_RE.search(text, fm.end())
    end = marker.start() if marker else len(text)
    body = text[fm.end():end]
    spans = []
    for item in edits:
        if not isinstance(item, dict) or set(item) != {"old", "new"} or not all(isinstance(v, str) for v in item.values()):
            raise ValueError("每项必须包含 old 和 new 字符串")
        old, new = (item[k].replace("\r\n", "\n") for k in ("old", "new"))
        start = body.find(old)
        if not old or start < 0 or body.find(old, start + 1) >= 0:
            raise ValueError("正文匹配缺失或不唯一")
        spans.append((start, start + len(old), new))
    boundary = len(body)
    for start, stop, new in sorted(spans, reverse=True):
        if stop > boundary:
            raise ValueError("正文修改范围重叠")
        body = body[:start] + new + body[stop:]
        boundary = start
    if RECENT_HEADER_RE.search(body) or (marker and body and not body.endswith("\n")):
        raise ValueError("不能改变会话章节边界")
    return text[:fm.end()] + body + text[end:]


def history_pending(target, root):
    rel = target.relative_to(root)
    if len(rel.parts) < 2:
        raise ValueError("存档目标必须位于课题内")
    directory = root / rel.parts[0] / "history"
    if directory.resolve() != directory:
        raise ValueError("history 必须是课题内的真实目录")
    key = hashlib.sha256(rel.as_posix().encode()).hexdigest()[:20]
    return directory / ("." + key + ".pending")


def recover_history(target, root):
    pending = history_pending(target, root)
    if not pending.exists():
        return
    event = json.loads(pending.read_text(encoding="utf-8"))
    rev = compute_rev(target.read_bytes())
    if rev == event["after"]:
        path = pending.parent / (datetime.now().strftime("%Y-%m-%d") + "-" + uuid.uuid4().hex + ".json")
        pending.rename(path)
        return path.relative_to(root).as_posix()
    if rev == event["before"]:
        pending.unlink()
        return
    raise RuntimeError("存在未完成的历史记录且卡片又已变化，请核对 " + str(pending))


def write_with_history(target, root, event, data):
    pending = history_pending(target, root)
    pending.parent.mkdir(exist_ok=True)
    atomic_write_bytes(pending, json.dumps(event, ensure_ascii=False, indent=2).encode())
    if compute_rev(target.read_bytes()) != event["before"]:
        pending.unlink()
        raise RuntimeError("检测到锁外修改，请重新读取卡片")
    atomic_write_bytes(target, data)
    try:
        return recover_history(target, root)
    except (OSError, RuntimeError):
        # Card committed. Do not encourage retry of an already committed edit.
        return pending.relative_to(root).as_posix()


def touch_card(
    target_real: Path,
    root_real: Path,
    *,
    expect_rev: str | None = None,
    on_conflict: str = "fail",
    status: str | None = None,
    summary: str | None = None,
    summary_mode: str = "replace",
    updated_at: str | None = None,
    done: str | None = None,
    next_step: str | None = None,
    preserve_recent: bool = False,
    create_frontmatter: bool = False,
    lock_timeout: float = DEFAULT_LOCK_TIMEOUT,
    patch=None,
    session=None,
) -> tuple[int, dict]:
    """Lock-protected, atomic, CAS-checked card updater."""
    ts_str = updated_at
    if not ts_str or ts_str.lower() == "now":
        ts_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    elif discover.parse_timestamp(ts_str) is None:
        raise ValueError(f"无法解析的时间戳格式: {ts_str}（请使用 YYYY-MM-DD HH:MM）")

    with FileLock(target_real, timeout=lock_timeout):
        recover_history(target_real, root_real)
        raw = target_real.read_bytes()
        current_rev = compute_rev(raw)
        has_crlf = b"\r\n" in raw
        text = raw.decode("utf-8-sig").replace("\r\n", "\n")

        conflict_detected = bool(expect_rev and expect_rev != current_rev)
        if conflict_detected and (on_conflict != "merge" or status is not None or patch is not None):
            info = inspect_card(target_real, root_real)
            return 3, {
                "ok": False,
                "conflict": True,
                "file": info["file"],
                "expected_rev": expect_rev,
                "current_rev": current_rev,
                "current_updated_at": info["updated_at"],
                "current_summary": info["summary"],
                "current_recent_log": info["recent_log"],
                "message": (
                    "检测到另一并行会话已更新本进度卡，已拦截覆盖！"
                    "请先重读最新文件并合并两边的进展与 summary，再使用 current_rev 重试"
                    "。正文与状态变更不允许自动合并。"
                ),
            }

        original = text
        if patch is not None:
            if not expect_rev:
                raise ValueError("正文修改必须指定 --expect-rev")
            text = patch_body(text, patch)
        eff_summary_mode = "append" if (conflict_detected and on_conflict == "merge") else summary_mode
        eff_preserve_recent = preserve_recent or (conflict_detected and on_conflict == "merge")

        updated_text, fm_info = update_frontmatter_text(
            text,
            card_id=target_real.stem if target_real.name != "PROGRESS.md" else target_real.parent.name,
            updated_at=ts_str,
            status=status,
            summary=summary,
            summary_mode=eff_summary_mode,
            create_if_missing=create_frontmatter,
        )
        if fm_info["frontmatter_updated"] == "false" and (status is not None or summary is not None):
            raise ValueError("卡片缺少有效 frontmatter，请核对后使用 --create-frontmatter")
        updated_text, merged_parallel = update_recent_session_log(
            updated_text,
            updated_at=ts_str,
            done=done,
            next_step=next_step,
            preserve_recent=eff_preserve_recent,
        )

        out_text = updated_text.replace("\n", "\r\n") if has_crlf else updated_text
        out_bytes = out_text.encode("utf-8-sig" if raw.startswith(b"\xef\xbb\xbf") else "utf-8")
        new_rev = compute_rev(out_bytes)
        event = {"session": session or uuid.uuid4().hex, "time": ts_str,
                 "card": target_real.relative_to(root_real).as_posix(),
                 "before": current_rev, "after": new_rev, "summary": summary,
                 "done": done, "next": next_step, "status": status, "patch": patch,
                 "previous_log": _extract_recent_section(original),
                 "previous_summary": discover.frontmatter(original).get("summary", "")}
        history = write_with_history(target_real, root_real, event, out_bytes)


        return 0, {
            "ok": True,
            "conflict": False,
            "merged_concurrent": conflict_detected and on_conflict == "merge",
            "merged_parallel_log": merged_parallel,
            "file": target_real.relative_to(root_real).as_posix(),
            "previous_rev": current_rev,
            "history": history,
            "history_pending": bool(history and history.endswith(".pending")),
            "rev": new_rev,
            "updated_at": fm_info["updated_at"],
            "status": fm_info["status"],
            "summary": fm_info["summary"],
            "frontmatter_updated": fm_info["frontmatter_updated"],
        }


def _strip_code_segments(text: str) -> list[tuple[int, str]]:
    """Yield (1-based line_no, line_without_inline_code) skipping fenced code blocks."""
    out: list[tuple[int, str]] = []
    in_fence = False
    fence_char = ""
    fence_len = 0
    for idx, line in enumerate(text.splitlines(), start=1):
        m = FENCE_RE.match(line)
        if m:
            marker = m.group(1)
            if not in_fence:
                in_fence = True
                fence_char = marker[0]
                fence_len = len(marker)
                continue
            if marker[0] == fence_char and len(marker) >= fence_len and line.strip() == marker:
                in_fence = False
                continue
        if in_fence:
            continue
        cleaned = INLINE_CODE_RE.sub("", line)
        out.append((idx, cleaned))
    return out


def _check_markdown_links(md_path: Path, root_real: Path, text: str) -> list[dict[str, object]]:
    issues: list[dict[str, object]] = []
    rel = md_path.relative_to(root_real).as_posix()
    for line_no, line in _strip_code_segments(text):
        for m in MD_LINK_RE.finditer(line):
            raw_dest = m.group(1).strip()
            if not raw_dest:
                continue
            # Handle optional title: [text](path "title")
            if raw_dest.startswith("<") and ">" in raw_dest:
                dest = raw_dest[1 : raw_dest.index(">")].strip()
            else:
                dest = raw_dest.split()[0].strip()
            if not dest or dest.startswith("#"):
                continue
            low = dest.lower()
            if low.startswith(("http://", "https://", "mailto:", "conversation://")):
                continue
            if PLACEHOLDER_RE.search(dest):
                continue

            if low.startswith("file:///") or WIN_ABS_RE.match(dest) or UNIX_HOME_ABS_RE.match(dest):
                issues.append(
                    {
                        "severity": "error",
                        "code": "absolute_link_path",
                        "path": rel,
                        "line": line_no,
                        "message": f"文档链接硬编码了绝对路径 ({dest})，违反 AGENTS.md 相对路径规范",
                    }
                )
                continue

            path_part = dest.split("#", 1)[0].split("?", 1)[0].strip()
            if not path_part:
                continue
            # Decode simple URL-encoded spaces if present
            path_part = path_part.replace("%20", " ")
            candidate = (md_path.parent / path_part)
            try:
                resolved = candidate.resolve(strict=False)
            except OSError:
                continue

            # Links intentionally targeting sibling external workspaces (../my-workspace/, ../literature/)
            # lie outside agent-hub root and are allowed to be absent on other machines.
            if not discover.is_within(resolved, root_real):
                continue

            if not candidate.exists():
                issues.append(
                    {
                        "severity": "error",
                        "code": "broken_relative_link",
                        "path": rel,
                        "line": line_no,
                        "message": f"相对路径链接不存在: {dest}",
                    }
                )
    return issues


def _check_card_frontmatter(card_path: Path, root_real: Path, text: str, *, is_track: bool, is_single_track: bool) -> list[dict[str, object]]:
    issues: list[dict[str, object]] = []
    rel = card_path.relative_to(root_real).as_posix()
    has_fm = bool(discover.FM_RE.match(text))
    if not has_fm:
        if is_track or is_single_track:
            issues.append(
                {
                    "severity": "warning",
                    "code": "missing_frontmatter",
                    "path": rel,
                    "line": 1,
                    "message": "缺少 YAML frontmatter（建议补齐 id/status/updated_at/summary 以启用毫秒级精确排序与直出）",
                }
            )
        return issues

    meta = discover.frontmatter(text)
    status_val = str(meta.get("status", "")).strip()
    if not status_val:
        issues.append(
            {
                "severity": "warning",
                "code": "missing_status",
                "path": rel,
                "line": 1,
                "message": "frontmatter 缺少 status 字段",
            }
        )
    elif discover.normalize(status_val) not in VALID_STATUSES:
        issues.append(
            {
                "severity": "error",
                "code": "invalid_status",
                "path": rel,
                "line": 1,
                "message": f"frontmatter status 无效: {status_val}（允许：{', '.join(sorted(VALID_STATUSES))}）",
            }
        )

    upd = str(meta.get("updated_at", "")).strip()
    if not upd:
        issues.append(
            {
                "severity": "warning",
                "code": "missing_updated_at",
                "path": rel,
                "line": 1,
                "message": "frontmatter 缺少 updated_at 字段",
            }
        )
    else:
        parsed = discover.parse_timestamp(upd)
        if parsed is None:
            issues.append(
                {
                    "severity": "error",
                    "code": "invalid_updated_at",
                    "path": rel,
                    "line": 1,
                    "message": f"frontmatter updated_at 无法解析: {upd}（应为 YYYY-MM-DD HH:MM）",
                }
            )
        elif not parsed[3]:
            issues.append(
                {
                    "severity": "warning",
                    "code": "date_only_updated_at",
                    "path": rel,
                    "line": 1,
                    "message": f"frontmatter updated_at 仅精确到天 ({upd})，建议写精确到分钟 YYYY-MM-DD HH:MM",
                }
            )

    summary = str(meta.get("summary", "")).strip()
    if not summary:
        issues.append(
            {
                "severity": "warning",
                "code": "missing_summary",
                "path": rel,
                "line": 1,
                "message": "frontmatter 缺少 summary 字段（接力首屏将退化为正文回退提取）",
            }
        )
    return issues


def run_check(root_real: Path, target_file: Path | None = None, check_scripts: bool = True) -> dict:
    issues: list[dict[str, object]] = []
    checked_files = 0

    if target_file is not None:
        text = target_file.read_text(encoding="utf-8", errors="replace")
        checked_files = 1
        is_track = target_file.parent.name == "tracks" and not target_file.name.startswith(("_", "."))
        is_progress = target_file.name == "PROGRESS.md"
        is_single = is_progress and not (target_file.parent / "tracks").is_dir()
        if is_track or is_progress:
            issues.extend(
                _check_card_frontmatter(target_file, root_real, text, is_track=is_track, is_single_track=is_single)
            )
        issues.extend(_check_markdown_links(target_file, root_real, text))
    else:
        # 1. Run structural discovery (index drift, broken/escape/duplicate links) + _tools check
        disc = discover.discover(root_real, 65536, cwd=None)
        for w in disc.get("warnings", []):
            sev = "error" if w["code"] in {"broken_link", "escape_link", "index_drift_stale"} else "warning"
            issues.append(
                {
                    "severity": sev,
                    "code": w["code"],
                    "path": w["path"],
                    "line": 1,
                    "message": w["message"],
                }
            )
        tools_disc = discover.discover_tools(root_real, 4096)
        for w in tools_disc.get("warnings", []):
            sev = "error" if w["code"] in {"broken_link", "escape_link", "duplicate_tool_id"} else "warning"
            issues.append(
                {
                    "severity": sev,
                    "code": w["code"],
                    "path": w["path"],
                    "line": 1,
                    "message": w["message"],
                }
            )

        # 2. Check frontmatter & duplicate track ids per project
        for proj in disc["projects"]:
            seen_ids: dict[str, str] = {}
            is_single = proj["is_single_track"]
            for card in proj["cards"]:
                c_path = root_real / card["file"]
                try:
                    text = c_path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                is_track = card["kind"] == "track"
                issues.extend(
                    _check_card_frontmatter(c_path, root_real, text, is_track=is_track, is_single_track=is_single)
                )
                if is_track:
                    cid = discover.normalize(card["id"])
                    if cid in seen_ids:
                        issues.append(
                            {
                                "severity": "error",
                                "code": "duplicate_track_id",
                                "path": card["file"],
                                "line": 1,
                                "message": f"支线 id '{card['id']}' 与 {seen_ids[cid]} 重复",
                            }
                        )
                    else:
                        seen_ids[cid] = card["file"]

        # 3. Walk all markdown and shell files in hub (skipping .git, _template, __pycache__)
        skip_dirs = {".git", "__pycache__", "_template", "node_modules"}
        for dirpath, dirnames, filenames in os.walk(root_real):
            dirnames[:] = [d for d in dirnames if d not in skip_dirs and not d.startswith(".")]
            cur_dir = Path(dirpath)
            for fname in sorted(filenames):
                fpath = cur_dir / fname
                if fname.startswith("."):
                    continue
                if discover.is_link_entry(fpath):
                    try:
                        if not discover.is_within(fpath.resolve(strict=True), root_real):
                            continue
                    except OSError:
                        continue
                suffix = fpath.suffix.lower()
                if suffix == ".md":
                    checked_files += 1
                    try:
                        text = fpath.read_text(encoding="utf-8", errors="replace")
                    except OSError as exc:
                        issues.append(
                            {
                                "severity": "error",
                                "code": "unreadable_file",
                                "path": fpath.relative_to(root_real).as_posix(),
                                "line": 1,
                                "message": f"无法读取 Markdown: {exc}",
                            }
                        )
                        continue
                    issues.extend(_check_markdown_links(fpath, root_real, text))
                elif check_scripts and suffix == ".sh":
                    checked_files += 1
                    try:
                        raw = fpath.read_bytes()
                    except OSError:
                        continue
                    rel = fpath.relative_to(root_real).as_posix()
                    if raw.startswith(b"\xef\xbb\xbf"):
                        issues.append(
                            {
                                "severity": "error",
                                "code": "sh_bom",
                                "path": rel,
                                "line": 1,
                                "message": "Shell 脚本包含 UTF-8 BOM，会导致 macOS/Linux shebang 执行失败",
                            }
                        )
                    if b"\r\n" in raw:
                        issues.append(
                            {
                                "severity": "error",
                                "code": "sh_crlf",
                                "path": rel,
                                "line": 1,
                                "message": "Shell 脚本包含 Windows CRLF 换行，须统一为 LF",
                            }
                        )

    errors = [i for i in issues if i["severity"] == "error"]
    warnings = [i for i in issues if i["severity"] == "warning"]
    return {
        "ok": len(errors) == 0,
        "root": root_real.as_posix(),
        "target": target_file.relative_to(root_real).as_posix() if target_file else None,
        "checked_files": checked_files,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "issues": issues,
    }


def render_check_card(res: dict) -> str:
    scope = f"`{res['target']}`" if res.get("target") else f"全仓 `{res['root']}`"
    if res["error_count"] == 0 and res["warning_count"] == 0:
        return f"✅ **agent-hub 校验通过**（{scope}，共检查 {res['checked_files']} 个文件，0 错误 · 0 警告）。"
    lines = [
        f"{'✅' if res['error_count'] == 0 else '❌'} **agent-hub 校验结果**（{scope}，检查 {res['checked_files']} 个文件 · **{res['error_count']} 错误** · **{res['warning_count']} 警告**）：",
        "",
    ]
    for item in res["issues"]:
        icon = "❌" if item["severity"] == "error" else "⚠️"
        loc = f"`{item['path']}:L{item['line']}`" if item.get("line", 1) > 1 else f"`{item['path']}`"
        lines.append(f"* {icon} `[{item['code']}]` {loc} — {item['message']}")
    return "\n".join(lines)


def _parse_args(argv: list[str]) -> dict[str, object]:
    opts: dict[str, object] = {
        "root": None,
        "mode": None,
        "target": None,
        "expect_rev": None,
        "on_conflict": "fail",
        "status": None,
        "summary": None,
        "summary_mode": "replace",
        "updated_at": "now",
        "done": None,
        "next": None,
        "preserve_recent": False,
        "create_frontmatter": False,
        "strict": False,
        "no_scripts": False,
        "format": "card",
        "lock_timeout": DEFAULT_LOCK_TIMEOUT,
    }
    i = 0
    n = len(argv)
    while i < n:
        arg = argv[i]
        if arg in {"-h", "--help"}:
            print(
                "Usage:\n"
                "  check.py --check [--target FILE] [--strict] [--no-scripts] [--format card|json]\n"
                "  check.py --rev FILE [--include-body] [--format json|text]\n"
                "  check.py --touch FILE --expect-rev HASH [--on-conflict fail|merge]\n"
                "           [--status active|paused|done|blocked] [--summary TEXT] [--summary-mode replace|append]\n"
                "           [--updated-at 'YYYY-MM-DD HH:MM'|now] [--done TEXT] [--next TEXT]\n"
                "           [--patch JSON_FILE] [--session ID] [--preserve-recent] [--create-frontmatter] [--lock-timeout SEC] [--format json|card]"
            )
            raise SystemExit(0)
        if arg == "--check":
            opts["mode"] = "check"
            i += 1
        elif arg in {"--rev", "--touch"}:
            if i + 1 >= n:
                raise ValueError(f"缺少参数值: {arg}")
            opts["mode"] = arg[2:]
            opts["target"] = argv[i + 1]
            if arg in {"--rev", "--touch"} and opts["format"] == "card":
                opts["format"] = "json"
            i += 2
        elif arg in {"--include-body", "--preserve-recent", "--create-frontmatter", "--strict", "--no-scripts"}:
            opts[arg[2:].replace("-", "_")] = True
            i += 1
        elif arg in {
            "--root",
            "--target",
            "--expect-rev",
            "--on-conflict",
            "--status",
            "--summary",
            "--patch",
            "--session",
            "--summary-mode",
            "--updated-at",
            "--done",
            "--next",
            "--format",
            "--lock-timeout",
        }:
            if i + 1 >= n:
                raise ValueError(f"缺少参数值: {arg}")
            val = argv[i + 1]
            key = arg[2:].replace("-", "_")
            if key == "root":
                opts["root"] = Path(val)
            elif key == "lock_timeout":
                opts["lock_timeout"] = float(val)
            elif key == "on_conflict":
                if val not in {"fail", "merge"}:
                    raise ValueError(f"无效的 --on-conflict: {val}")
                opts[key] = val
            elif key == "summary_mode":
                if val not in {"replace", "append"}:
                    raise ValueError(f"无效的 --summary-mode: {val}")
                opts[key] = val
            elif key == "format":
                if val not in {"card", "json", "text"}:
                    raise ValueError(f"无效的 --format: {val}")
                opts[key] = val
            else:
                opts[key] = val
            i += 2
        else:
            raise ValueError(f"未知参数: {arg}")
    if opts["mode"] is None:
        opts["mode"] = "check"
    return opts


def main(argv: list[str] | None = None) -> int:
    discover.configure_stdio()
    try:
        opts = _parse_args(sys.argv[1:] if argv is None else argv)
        root_real = (opts["root"] if opts["root"] is not None else discover.resolve_root()).resolve(strict=True)
        if not discover.valid_root(root_real):
            raise RuntimeError(f"不是有效的 agent-hub 根目录: {root_real}")

        mode = opts["mode"]
        if mode == "rev":
            target_real = resolve_target(str(opts["target"]), root_real)
            info = inspect_card(target_real, root_real, include_body=opts.get("include_body", False))
            if opts["format"] == "text":
                print(f"{info['rev']}  {info['file']}  (updated_at={info['updated_at'] or info['mtime']})")
            else:
                print(json.dumps(info, ensure_ascii=False, indent=2))
            return 0

        if mode == "touch":
            if not opts["expect_rev"]:
                raise ValueError("请先通过 --rev CARD --include-body 获取卡片与指纹，再指定 --expect-rev")
            target_real = resolve_target(str(opts["target"]), root_real)
            code, res = touch_card(
                target_real,
                root_real,
                expect_rev=opts["expect_rev"],  # type: ignore[arg-type]
                on_conflict=str(opts["on_conflict"]),
                status=opts["status"],  # type: ignore[arg-type]
                summary=opts["summary"],  # type: ignore[arg-type]
                summary_mode=str(opts["summary_mode"]),
                updated_at=str(opts["updated_at"]),
                done=opts["done"],  # type: ignore[arg-type]
                next_step=opts["next"],  # type: ignore[arg-type]
                preserve_recent=bool(opts["preserve_recent"]),
                create_frontmatter=bool(opts["create_frontmatter"]),
                lock_timeout=float(opts["lock_timeout"]),
                patch=json.loads(Path(opts["patch"]).read_text(encoding="utf-8-sig")) if opts.get("patch") else None,
                session=opts.get("session"),
            )
            if opts["format"] == "card":
                if res.get("conflict"):
                    print(f"⚠️ **并发存档冲突**：`{res['file']}` 已被另一会话更新（当前 rev `{res['current_rev']}`，时间 `{res['current_updated_at']}`）。\n{res['message']}")
                else:
                    if res.get("history_pending"):
                        print("历史记录待下次存档自动恢复：" + res["history"])
                    merged_tag = "（已合并并发进展）" if res.get("merged_concurrent") or res.get("merged_parallel_log") else ""
                    print(f"✅ 已原子更新 `{res['file']}`{merged_tag}（rev `{res['rev']}` · `updated_at={res['updated_at']}`）")
            else:
                print(json.dumps(res, ensure_ascii=False, indent=2))
            return code

        # mode == "check"
        target_real = resolve_target(str(opts["target"]), root_real) if opts["target"] else None
        res = run_check(root_real, target_file=target_real, check_scripts=not bool(opts["no_scripts"]))
        if opts["format"] == "json":
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            print(render_check_card(res))
        if res["error_count"] > 0:
            return 1
        if opts["strict"] and res["warning_count"] > 0:
            return 1
        return 0
    except (OSError, RuntimeError, ValueError, TimeoutError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
