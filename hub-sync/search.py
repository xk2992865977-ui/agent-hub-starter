#!/usr/bin/env python3
"""Zero-dependency, read-only cross-topic full-text search for agent-hub.

Scans `_shared/`, `PROGRESS.md`, `tracks/`, `tracks/_done/`, `references/`,
and `references/qa_notes/` directly in memory (pure Python 3.8+ stdlib, no
SQLite cache files, no Git/cloud-sync conflicts, full CJK + English support).

Usage:
  python -B hub-sync/search.py "<query>" [--project NAME] [--scope all|shared|refs|tracks|done|qa|history|progress] [--regex] [--limit 10] [--format card|json]
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

SCRIPT_DIR = str(Path(__file__).resolve().parent)
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import discover

MAX_FILE_BYTES = 2 * 1024 * 1024
SKIP_DIRS = {".git", "__pycache__", "_template", "node_modules", ".claude-plugin"}
HEADING_RE = re.compile(r"^(#{1,4})\s+(.+?)\s*$")
TOKEN_RE = re.compile(r'"([^"]+)"|\'([^\']+)\'|(\S+)')

SCOPE_LABELS = {
    "shared": "共享红线",
    "progress": "总控台",
    "history": "会话历史",
    "tracks": "支线",
    "done": "已归档",
    "qa": "答疑本",
    "refs": "避坑/参考",
    "skill": "入口",
    "other": "文档",
}
VALID_SCOPES = {"all", "shared", "refs", "tracks", "done", "qa", "progress", "skill", "history"}


def parse_query_terms(query: str) -> list[str]:
    terms: list[str] = []
    seen: set[str] = set()
    for m in TOKEN_RE.finditer(query.strip()):
        raw = m.group(1) or m.group(2) or m.group(3) or ""
        norm = discover.normalize(raw)
        if norm and norm not in seen:
            seen.add(norm)
            terms.append(norm)
    return terms


def classify_file(rel_posix: str) -> tuple[str, str]:
    """Return (project_name, scope) for a repo-relative POSIX markdown path."""
    parts = rel_posix.split("/")
    if len(parts) == 1:
        return ("_shared", "shared")
    top = parts[0]
    if top == "_shared":
        return ("_shared", "shared")
    if top == "_tools":
        # _tools/<tier>/<tool-id>/...
        tool_name = parts[2] if len(parts) >= 3 and parts[1] in {"core", "pro", "custom"} else (parts[1] if len(parts) >= 2 else "_tools")
        tail_low = parts[-1].lower()
        if "references" in [p.lower() for p in parts]:
            return (tool_name, "refs")
        if tail_low == "skill.md":
            return (tool_name, "skill")
        return (tool_name, "other")
    if len(parts) == 2:
        name_low = parts[1].lower()
        if name_low == "progress.md":
            return (top, "progress")
        if name_low == "skill.md":
            return (top, "skill")
        return (top, "other")
    sub = parts[1].lower()
    if sub == "history":
        return (top, "history")
    if sub == "tracks":
        if len(parts) >= 3 and parts[2].lower() == "_done":
            return (top, "done")
        return (top, "tracks")
    if sub == "references":
        if len(parts) >= 3 and parts[2].lower() == "qa_notes":
            return (top, "qa")
        return (top, "refs")
    return (top, "other")


def iter_searchable_files(
    root_real: Path,
    *,
    project_filter: str | None = None,
    scope_filter: str = "all",
) -> list[tuple[Path, str, str, str]]:
    """Collect (abs_path, rel_posix, project, scope) safely within root_real."""
    proj_norm = discover.normalize(project_filter) if project_filter else None
    seen_real: set[Path] = set()
    collected: list[tuple[Path, str, str, str]] = []

    for dirpath, dirnames, filenames in os.walk(root_real):
        dirnames[:] = sorted(
            d
            for d in dirnames
            if d not in SKIP_DIRS and not d.startswith(".") and d != "hub-sync"
        )
        cur = Path(dirpath)
        for fname in sorted(filenames):
            is_event = cur.name == "history" and re.fullmatch(r"\d{4}-\d{2}-\d{2}-[0-9a-f]{32}\.json", fname)
            if fname.startswith(".") or not (fname.lower().endswith(".md") or is_event):
                continue
            fpath = cur / fname
            if discover.is_broken_symlink(fpath):
                continue
            try:
                freal = fpath.resolve(strict=True) if discover.is_link_entry(fpath) else fpath
                if not discover.is_within(freal, root_real):
                    continue
                if freal in seen_real:
                    continue
                st = freal.stat()
                if st.st_size > MAX_FILE_BYTES:
                    continue
            except OSError:
                continue

            seen_real.add(freal)
            rel_posix = freal.relative_to(root_real).as_posix()
            proj, scope = classify_file(rel_posix)

            if proj_norm:
                p_low = discover.normalize(proj)
                if proj_norm != p_low and proj_norm not in p_low:
                    continue
            if scope_filter != "all":
                if scope_filter == "refs" and scope not in {"refs", "qa"}:
                    continue
                if scope_filter == "tracks" and scope not in {"tracks", "done"}:
                    continue
                if scope_filter not in {"refs", "tracks"} and scope != scope_filter:
                    continue
            collected.append((freal, rel_posix, proj, scope))
    return collected


def _trim_snippet(line: str, match_pos: int, max_len: int = 136) -> str:
    clean = re.sub(r"\s+", " ", line).strip()
    if len(clean) <= max_len:
        return clean
    half = max_len // 2
    start = max(0, match_pos - half)
    end = min(len(clean), start + max_len)
    if end - start < max_len:
        start = max(0, end - max_len)
    snippet = clean[start:end].strip()
    if snippet.count("`") % 2 == 1:
        if start > 0 and snippet.find("`") < len(snippet) // 2:
            snippet = snippet[snippet.find("`") + 1 :].lstrip()
        else:
            last_bt = snippet.rfind("`")
            if last_bt > 0:
                snippet = snippet[:last_bt].rstrip()
    if start > 0:
        snippet = "…" + snippet
    if end < len(clean):
        snippet = snippet + "…"
    return snippet


def _search_single_file(
    path: Path,
    rel_posix: str,
    project: str,
    scope: str,
    *,
    raw_query: str,
    terms: list[str],
    regex_obj: re.Pattern[str] | None,
) -> dict | None:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None

    lines = text.splitlines()
    norm_path = discover.normalize(rel_posix)
    norm_full_query = discover.normalize(raw_query)

    matched_terms_doc: set[str] = set()
    line_hits: list[tuple[float, int, str, str, set[str]]] = []
    h1_title = ""
    current_heading = ""

    if regex_obj is not None:
        path_match = bool(regex_obj.search(rel_posix))
        score = 12.0 if path_match else 0.0
        for idx, line in enumerate(lines, start=1):
            hm = HEADING_RE.match(line)
            if hm:
                ht = hm.group(2).strip()
                if len(hm.group(1)) == 1 and not h1_title:
                    h1_title = ht
                current_heading = ht
            m = regex_obj.search(line)
            if m:
                lscore = 6.0 if hm else 2.0
                snippet = _trim_snippet(line, m.start())
                line_hits.append((lscore, idx, current_heading, snippet, {raw_query}))
        if not path_match and not line_hits:
            return None
        score += min(len(line_hits), 10) * 2.0
        if scope == "shared":
            score += 3.0
        matched_all = True
    else:
        for t in terms:
            if t in norm_path:
                matched_terms_doc.add(t)

        # Quick whole-doc pre-check using normalized text only if needed
        norm_text = discover.normalize(text)
        doc_present = {t for t in terms if t in norm_text} | matched_terms_doc
        if not doc_present:
            return None

        matched_all = len(doc_present) == len(terms)
        score = 0.0
        if matched_all:
            score += 100.0
        score += len(doc_present) * 10.0
        if norm_full_query and norm_full_query in norm_path:
            score += 20.0
        elif norm_full_query and norm_full_query in norm_text:
            score += 15.0
        for t in terms:
            if t in norm_path:
                score += 12.0
        if scope == "shared":
            score += 3.0

        prev_hit_idx = -10
        prev_hit_terms: set[str] = set()
        for idx, line in enumerate(lines, start=1):
            hm = HEADING_RE.match(line)
            if hm:
                ht = hm.group(2).strip()
                if len(hm.group(1)) == 1 and not h1_title:
                    h1_title = ht
                current_heading = ht
            norm_line = discover.normalize(line)
            present_here = {t for t in terms if t in norm_line}
            if not present_here:
                continue
            lscore = len(present_here) * 3.0
            if len(present_here) > 1:
                lscore += 10.0 * (len(present_here) - 1)
            if norm_full_query and norm_full_query in norm_line:
                lscore += 12.0
            if hm:
                lscore += 6.0 if len(hm.group(1)) > 1 else 10.0
            if idx - prev_hit_idx <= 2 and (present_here - prev_hit_terms):
                lscore += 4.0
                score += 4.0
            first_pos = min((norm_line.find(t) for t in present_here if norm_line.find(t) >= 0), default=0)
            snippet = _trim_snippet(line, first_pos)
            line_hits.append((lscore, idx, current_heading, snippet, present_here))
            prev_hit_idx = idx
            prev_hit_terms = present_here

        score += min(len(line_hits), 10) * 1.5

    # Pick top 2 distinct representative snippets (prefer covering distinct terms / highest line score)
    line_hits.sort(key=lambda item: (-item[0], item[1]))
    snippets: list[dict[str, object]] = []
    used_lines: set[int] = set()
    for lscore, line_no, heading, snippet, _terms in line_hits:
        if any(abs(line_no - u) <= 1 for u in used_lines):
            continue
        used_lines.add(line_no)
        snippets.append(
            {
                "line": line_no,
                "heading": heading,
                "text": snippet,
                "uri": f"{path.as_uri()}#L{line_no}",
            }
        )
        if len(snippets) >= 2:
            break

    return {
        "project": project,
        "scope": scope,
        "scope_label": SCOPE_LABELS.get(scope, scope),
        "file": rel_posix,
        "abs_path": path.as_posix(),
        "uri": path.as_uri(),
        "title": h1_title or path.name,
        "matched_all": matched_all,
        "matched_lines": len(line_hits),
        "score": round(score, 2),
        "snippets": snippets,
    }


def search_hub(
    root_real: Path,
    query: str,
    *,
    project: str | None = None,
    scope: str = "all",
    use_regex: bool = False,
    limit: int = 10,
) -> dict:
    started = time.perf_counter()
    raw_query = query.strip()
    if not raw_query:
        raise ValueError("检索关键词不能为空")
    if scope not in VALID_SCOPES:
        raise ValueError(f"无效的 --scope: {scope}（允许：{', '.join(sorted(VALID_SCOPES))}）")

    regex_obj: re.Pattern[str] | None = None
    terms: list[str] = []
    if use_regex:
        try:
            regex_obj = re.compile(raw_query, re.IGNORECASE)
        except re.error as exc:
            raise ValueError(f"无效的正则表达式: {exc}") from exc
    else:
        terms = parse_query_terms(raw_query)
        if not terms:
            raise ValueError("检索关键词不能为空")

    files = iter_searchable_files(root_real, project_filter=project, scope_filter=scope)
    all_hits: list[dict] = []
    for fpath, rel_posix, proj, fscope in files:
        hit = _search_single_file(
            fpath,
            rel_posix,
            proj,
            fscope,
            raw_query=raw_query,
            terms=terms,
            regex_obj=regex_obj,
        )
        if hit is not None:
            all_hits.append(hit)

    full_hits = [h for h in all_hits if h["matched_all"]]
    if full_hits:
        chosen = full_hits
        match_mode = "all"
    else:
        chosen = all_hits
        match_mode = "partial" if all_hits else "none"

    chosen.sort(key=lambda h: (-h["score"], h["file"].lower()))
    total_hits = len(chosen)
    top_hits = chosen[: max(1, limit)]

    return {
        "mode": "search",
        "root": root_real.as_posix(),
        "query": raw_query,
        "terms": terms,
        "regex": use_regex,
        "project_filter": project,
        "scope_filter": scope,
        "match_mode": match_mode,
        "scanned_files": len(files),
        "total_hits": total_hits,
        "shown_hits": len(top_hits),
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 2),
        "hits": top_hits,
    }


def render_search_card(res: dict) -> str:
    q = res["query"]
    if res["total_hits"] == 0:
        return (
            f"在 `agent-hub` 共扫描 **{res['scanned_files']}** 篇文档（`{res['elapsed_ms']} ms`），"
            f"未找到与 `{q}` 匹配的历史记录。"
        )
    partial_note = "（未找到同时包含全部词的文档，以下为**部分词命中**）" if res["match_mode"] == "partial" else ""
    lines = [
        f"跨课题检索 `{q}`：命中 **{res['total_hits']}** 篇文档（展示前 {res['shown_hits']} 篇 · 扫描 {res['scanned_files']} 篇 · `{res['elapsed_ms']} ms`）{partial_note}：",
        "",
    ]
    for idx, hit in enumerate(res["hits"], start=1):
        first_uri = hit["snippets"][0]["uri"] if hit["snippets"] else hit["uri"]
        link = f"[{hit['file']}]({first_uri})"
        lines.append(f"{idx}. **[{hit['scope_label']}]** `{hit['project']}` —— {link}（{hit['matched_lines']} 处命中）")
        for sn in hit["snippets"]:
            sec = f"§ {sn['heading']} | " if sn["heading"] else ""
            lines.append(f"   * `L{sn['line']}` {sec}{sn['text']}")
    return "\n".join(lines)


def _parse_args(argv: list[str]) -> dict[str, object]:
    opts: dict[str, object] = {
        "query": None,
        "root": None,
        "project": None,
        "scope": "all",
        "regex": False,
        "limit": 10,
        "format": "card",
    }
    positional: list[str] = []
    i = 0
    n = len(argv)
    while i < n:
        arg = argv[i]
        if arg in {"-h", "--help"}:
            print(
                "Usage: search.py <query> [--root PATH] [--project NAME] "
                "[--scope all|shared|refs|tracks|done|qa|history|progress|skill] [--regex] [--limit N] [--format card|json]"
            )
            raise SystemExit(0)
        if arg == "--regex":
            opts["regex"] = True
            i += 1
        elif arg in {"--query", "--root", "--project", "--scope", "--limit", "--format"}:
            if i + 1 >= n:
                raise ValueError(f"缺少参数值: {arg}")
            val = argv[i + 1]
            if arg == "--root":
                opts["root"] = Path(val)
            elif arg == "--limit":
                opts["limit"] = max(1, int(val))
            elif arg == "--format":
                if val not in {"card", "json"}:
                    raise ValueError(f"无效的 --format: {val}")
                opts["format"] = val
            else:
                opts[arg[2:]] = val
            i += 2
        elif arg.startswith("-"):
            raise ValueError(f"未知参数: {arg}")
        else:
            positional.append(arg)
            i += 1
    if opts["query"] is None and positional:
        opts["query"] = " ".join(positional)
    if not opts["query"]:
        raise ValueError("请提供检索关键词，例如：search.py \"GeneA\" 或 search.py --query \"ScrubInternalFields\"")
    return opts


def main(argv: list[str] | None = None) -> int:
    discover.configure_stdio()
    try:
        opts = _parse_args(sys.argv[1:] if argv is None else argv)
        root_real = (opts["root"] if opts["root"] is not None else discover.resolve_root()).resolve(strict=True)
        if not discover.valid_root(root_real):
            raise RuntimeError(f"不是有效的 agent-hub 根目录: {root_real}")
        res = search_hub(
            root_real,
            str(opts["query"]),
            project=opts["project"],  # type: ignore[arg-type]
            scope=str(opts["scope"]),
            use_regex=bool(opts["regex"]),
            limit=int(opts["limit"]),
        )
        if opts["format"] == "json":
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            print(render_search_card(res))
        return 0
    except (OSError, RuntimeError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
