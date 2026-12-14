#!/usr/bin/env python3
"""Comprehensive regression tests for the read-only agent-hub discovery helper."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import discover


def make_minimal_hub(base: Path) -> Path:
    """Create a valid minimal agent-hub layout inside a temp directory."""
    base.mkdir(parents=True, exist_ok=True)
    (base / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
    (base / "_shared").mkdir(parents=True, exist_ok=True)
    (base / "_shared" / "README.md").write_text("# Shared\n", encoding="utf-8")
    (base / "hub-sync").mkdir(parents=True, exist_ok=True)
    (base / "hub-sync" / "SKILL.md").write_text("# hub-sync\n", encoding="utf-8")
    return base


def create_dir_link(link_path: Path, target_path: Path) -> bool:
    """Create a directory symlink (or NTFS junction on Windows without symlink privileges)."""
    try:
        os.symlink(target_path, link_path, target_is_directory=True)
        return True
    except OSError:
        if os.name == "nt":
            proc = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(link_path), str(target_path)],
                capture_output=True,
                text=True,
                check=False,
            )
            return proc.returncode == 0
        return False


def make_example_hub(root: Path) -> Path:
    """Known input dates, no dependency on anyone's project history or directory names."""
    root = make_minimal_hub(root).resolve()

    def card(rel, title, date, aliases="", workspace="", status="active"):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        is_track = path.parent.name == "tracks"
        # Make a tail read observable when the fast path regresses.
        body = "x" * 9000 if is_track else ""
        path.write_text(
            f"---\nid: {path.stem if is_track else path.parent.name}\nstatus: {status}\n"
            f"updated_at: 2025-01-{date}\naliases: [{aliases}]\nworkspace: {workspace}\n"
            f"summary: 测试进度\n---\n# {title}\n{body}", encoding="utf-8",
        )

    card("demo-ops/PROGRESS.md", "任务管理", "03 11:00", "ops, starter")
    card("shared-lab/PROGRESS.md", "单支线项目", "01 08:00")
    card("shared-lab/tracks/field-notes.md", "记录", "02 11:16", "field, notes", "lab-ws")
    card("demo-team/PROGRESS.md", "多支线项目", "01 08:00")
    card("demo-team/tracks/slides.md", "Shared 项目汇报", "02 11:12", "ppt, talk", "slides-ws")
    card("demo-team/tracks/analysis.md", "分析", "02 10:00", "sim, data", "data-ws")
    card("demo-team/tracks/previous.md", "旧结果", "01 09:00", "prev", "data-ws", "done")
    for project in ("demo-ops", "shared-lab", "demo-team"):
        (root / project / "SKILL.md").write_text("# Demo\n", encoding="utf-8")
    notes = root / "demo-team/references/qa_notes"
    notes.mkdir(parents=True)
    (notes / "README.md").write_text(
        "".join(f"| {n:02} | notes.md | 主题 | {'已封箱' if n < 4 else '待续'} | 内容 |\n"
                for n in range(5)), encoding="utf-8",
    )
    return root


class ExampleHubDiscoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = make_example_hub(Path(tmp.name))
        self.data = discover.discover(self.root, 4096)

    def test_canonical_root_and_full_tree(self) -> None:
        self.assertTrue((self.root / "AGENTS.md").is_file())
        self.assertTrue((self.root / "_shared" / "README.md").is_file())
        self.assertEqual(
            [p["name"] for p in self.data["projects"]],
            ["demo-ops", "shared-lab", "demo-team"],
        )
        tracks = [
            c["id"]
            for p in self.data["projects"]
            for c in p["cards"]
            if c["kind"] == "track"
        ]
        self.assertEqual(
            set(tracks),
            {"previous", "slides", "analysis", "field-notes"},
        )
        self.assertEqual(self.data["project_count"], 3)
        self.assertEqual(self.data["track_count"], 4)
        self.assertEqual(self.data["active_track_count"], 3)
        self.assertIsNone(self.data["auto_select"])
        self.assertEqual(self.data["warnings"], [])

        # Active tracks appear before completed tracks inside demo-team, ordered by exact HH:MM
        at_proj = next(p for p in self.data["projects"] if p["name"] == "demo-team")
        at_tracks = [c for c in at_proj["cards"] if c["kind"] == "track"]
        self.assertEqual([c["id"] for c in at_tracks], ["slides", "analysis", "previous"])
        self.assertEqual([c["state"] for c in at_tracks], ["active", "active", "completed"])
        self.assertEqual([c["code"] for c in at_tracks], ["3a", "3b", "3c"])

        # Fast-path head-only read: tracks with status + summary in frontmatter skip tail read
        for proj in self.data["projects"]:
            for card in proj["cards"]:
                if card["kind"] == "track":
                    self.assertLessEqual(card["bytes_read"], 4096)

        # Check the layout, clickable links, emoji, timestamps and codes.
        tree = discover.render_tree(self.data)
        for token in (
            "扫描到 `agent-hub` 下有 **3 个课题**（按最近修改时间从新到旧排序）：",
            "1. `demo-ops`（任务管理 | 最近更新：`",
            "单线（无子课题卡）：🟢 进行中：",
            "2. `shared-lab`（单支线项目 | 最近更新：`2025-01-02 11:16`）—— [PROGRESS.md](file:///",
            "活跃支线：[field-notes.md](file:///",
            "3. `demo-team`（多支线项目 | 最近更新：`2025-01-02 11:12`）—— [PROGRESS.md](file:///",
            "`3a` [slides.md](file:///",
            "`3b` [analysis.md](file:///",
            "`3c` [previous.md](file:///",
            "🟢 进行中",
            "✅ 已完成",
            "请回复数字或支线代号（如 `1`、`2`、`3a`、`3b` 或关键词）选择要接力的课题与支线。",
        ):
            self.assertIn(token, tree)

    def test_workspace_annotation_and_shorthand_code_queries(self) -> None:
        # Workspace tagging targets the matching active track accurately
        ppt_data = discover.discover(self.root, 4096, cwd=r"/work/slides-ws")
        ppt_tree = discover.render_tree(ppt_data)
        self.assertIn("与当前工作区 *`/work/slides-ws`* 对应", ppt_tree)

        wl_data = discover.discover(self.root, 4096, cwd=r"/work/lab-ws")
        wl_tree = discover.render_tree(wl_data)
        self.assertIn("与当前工作区 *`/work/lab-ws`* 对应", wl_tree)

        # Shared workspace (data-ws) tags active analysis, NOT completed previous
        md_data = discover.discover(self.root, 4096, cwd=r"/work/data-ws")
        at_proj = next(p for p in md_data["projects"] if p["name"] == "demo-team")
        by_id = {c["id"]: c for c in at_proj["cards"] if c["kind"] == "track"}
        self.assertEqual(by_id["analysis"].get("workspace_match"), r"/work/data-ws")
        self.assertIsNone(by_id["previous"].get("workspace_match"))

        # Shorthand codes (1, 2, 3a, 3b, 3c, 3.1, 3.2) resolve deterministically at rank 0
        p1_hits = discover.match_cards(self.data, "1")
        self.assertEqual(len(p1_hits), 1)
        self.assertEqual((p1_hits[0]["project"], p1_hits[0]["track"], p1_hits[0]["source"]), ("demo-ops", None, "code"))

        # Single-track project frontmatter aliases resolve at rank 0
        for alias_q in ("ops", "starter"):
            a_hits = discover.match_cards(self.data, alias_q)
            self.assertEqual(len(a_hits), 1, alias_q)
            self.assertEqual((a_hits[0]["project"], a_hits[0]["track"], a_hits[0]["rank"]), ("demo-ops", None, 0), alias_q)

        code_expectations = {
            "2": "field-notes",
            "2a": "field-notes",
            "2.1": "field-notes",
            "3a": "slides",
            "3.1": "slides",
            "3b": "analysis",
            "3.2": "analysis",
            "3c": "previous",
            "3.3": "previous",
        }
        for code_q, expected_id in code_expectations.items():
            hits = discover.match_cards(self.data, code_q)
            self.assertEqual(len(hits), 1, code_q)
            self.assertEqual(hits[0]["rank"], 0, code_q)
            self.assertEqual(hits[0]["source"], "code", code_q)
            self.assertEqual(hits[0]["track"], expected_id, code_q)

        # Selecting multi-track project '3' returns its active tracks for disambiguation
        p3_hits = discover.match_cards(self.data, "3")
        self.assertEqual([h["track"] for h in p3_hits], ["slides", "analysis"])

    def test_alias_and_keyword_selection(self) -> None:
        track_expectations = {
            "sim": "analysis",
            "data": "analysis",
            "ＤＡＴＡ": "analysis",  # NFKC + casefold
            "PREV": "previous",
            "field": "field-notes",
            "notes": "field-notes",
            "ppt": "slides",
            "talk": "slides",
        }
        for query, expected in track_expectations.items():
            hits = discover.match_cards(self.data, query)
            self.assertTrue(hits, query)
            best = min(item["rank"] for item in hits)
            selected = [item for item in hits if item["rank"] == best]
            self.assertEqual([item["track"] for item in selected], [expected], query)

        # Both project name and track title match; require disambiguation.
        mt_hits = discover.match_cards(self.data, "shared")
        self.assertTrue(mt_hits)
        mt_best = min(item["rank"] for item in mt_hits)
        mt_selected = [item for item in mt_hits if item["rank"] == mt_best]
        self.assertEqual(
            {(item["project"], item["track"]) for item in mt_selected},
            {("shared-lab", None), ("demo-team", "slides")},
        )

        # Exact project name selects the project uniquely at rank 1
        wl_hits = discover.match_cards(self.data, "shared-lab")
        wl_best = min(item["rank"] for item in wl_hits)
        wl_selected = [item for item in wl_hits if item["rank"] == wl_best]
        self.assertEqual([(item["project"], item["track"], item["source"]) for item in wl_selected], [("shared-lab", None, "project_exact")])

        # Empty, whitespace, and unknown queries must return zero hits
        for empty_or_unknown in ("", "   ", "not-a-track"):
            self.assertEqual(discover.match_cards(self.data, empty_or_unknown), [])

    def test_example_qa_discovery_reads_only_readme(self) -> None:
        qa = discover.discover_qa(self.root, 4096)
        self.assertEqual(qa["mode"], "qa")
        self.assertEqual(qa["index_count"], 1)
        idx = qa["indexes"][0]
        self.assertEqual(idx["project"], "demo-team")
        self.assertEqual(idx["file"], "demo-team/references/qa_notes/README.md")
        self.assertEqual(idx["sealed_count"], 4)
        self.assertTrue(idx["open_items"])
        tree = discover.render_tree(qa)
        self.assertIn("已封箱 00", tree)
        self.assertIn("待续 04", tree)

    def test_reorder_and_insert_preserve_selection(self) -> None:
        def check(snapshot, code, target):
            hits = discover.match_cards(snapshot, code)
            self.assertEqual([h["file"] for h in hits], [f"demo-team/tracks/{target}.md"])
            self.assertIn(f"`{code}` [{target}.md]", discover.render_tree(snapshot))

        check(self.data, "3a", "slides")
        path = self.root / "demo-team/tracks/analysis.md"
        text = path.read_text(encoding="utf-8").replace("02 10:00", "02 11:30")
        path.write_text(text, encoding="utf-8")
        reordered = discover.discover(self.root, 4096)
        check(reordered, "2a", "analysis")
        check(reordered, "2b", "slides")
        new = self.root / "fresh-project"
        new.mkdir()
        (new / "PROGRESS.md").write_text(
            "---\nstatus: active\nupdated_at: 2025-01-04 09:00\n---\n# New\n", encoding="utf-8")
        expanded = discover.discover(self.root, 4096)
        check(expanded, "3a", "analysis")
        check(expanded, "3b", "slides")
        check(self.data, "3a", "slides")  # Previous menu still refers to the original file.
        for snapshot in (self.data, reordered, expanded):
            self.assertEqual(discover.match_cards(snapshot, "ppt")[0]["track"], "slides")

    def test_discovery_reads_only_progress_and_track_cards(self) -> None:
        with mock.patch.object(discover, "read_bounded", wraps=discover.read_bounded) as read:
            result = discover.discover(self.root, 4096)
            discover.render_tree(result)
        paths = [call.args[0].relative_to(self.root).as_posix() for call in read.call_args_list]
        expected = [p.relative_to(self.root).as_posix() for pattern in ("*/PROGRESS.md", "*/tracks/*.md")
                    for p in self.root.glob(pattern)]
        self.assertCountEqual(paths, expected)


class RealHubDiscoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.root = discover.resolve_root()

    def test_live_menu_codes_resolve_to_displayed_files(self) -> None:
        data = discover.discover(self.root, 4096)
        menu = discover.render_tree(data)
        self.assertEqual(data["warnings"], [])
        self.assertEqual(data["project_count"], len(data["projects"]))
        for number, project in enumerate(data["projects"], 1):
            self.assertIn(f"{number}. `{project['name']}`", menu)
            tracks = project["cards"][1:]
            for index, card in enumerate(tracks or project["cards"], 1):
                code = card.get("code", str(number))
                self.assertIn(f"({card['uri']})", menu)
                if len(tracks) > 1:
                    self.assertIn(f"`{code}` [{Path(card['file']).name}]({card['uri']})", menu)
                for query in ([code, f"{number}.{index}"] if tracks else [code]):
                    hits = discover.match_cards(data, query)
                    self.assertEqual([h["file"] for h in hits], [card["file"]], query)

    def test_symlink_entrypoint_resolves_canonical_root(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            link = Path(directory) / "hub-sync"
            if not create_dir_link(link, self.root / "hub-sync"):
                self.skipTest("Directory links unavailable")
            with mock.patch.object(discover, "_read_root_pointer", return_value=[]):
                self.assertEqual(discover.resolve_root(link / "discover.py"), self.root)

    def test_markdown_relative_links_zero_missing(self) -> None:
        link_re = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
        missing: list[tuple[str, str]] = []
        checked_files = set()
        for md in self.root.rglob("*.md"):
            rel_parts = md.relative_to(self.root).parts
            if any(part.startswith(".") or part == "_template" for part in rel_parts):
                continue
            checked_files.add(md)
            text = md.read_text(encoding="utf-8")
            for match in link_re.finditer(text):
                target = match.group(1).strip().strip("<>")
                if re.match(r"^(?:https?:|mailto:|file:|#)", target, re.IGNORECASE):
                    continue
                target = target.split("#", 1)[0]
                if not target:
                    continue
                resolved = (md.parent / target).resolve()
                if not resolved.exists():
                    missing.append((md.relative_to(self.root).as_posix(), target))
        required = {self.root / "AGENTS.md", self.root / "_shared/README.md"}
        for project in discover.discover(self.root, 4096)["projects"]:
            required.update(self.root / c["file"] for c in project["cards"])
        self.assertFalse(required - checked_files)
        self.assertEqual(missing, [])


class SyntheticBoundaryTests(unittest.TestCase):
    def test_bad_and_missing_root_fail_loudly_utf8(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory)
            with self.assertRaises(RuntimeError):
                discover.discover(tmp, 1024)
            # Missing _shared/README.md must also fail
            (tmp / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
            (tmp / "proj").mkdir()
            (tmp / "proj" / "PROGRESS.md").write_text("# P\n", encoding="utf-8")
            with self.assertRaises(RuntimeError):
                discover.discover(tmp, 1024)

            # CLI exit code 2 with valid UTF-8 JSON error even without PYTHONIOENCODING
            env = {k: v for k, v in os.environ.items() if k != "PYTHONIOENCODING"}
            proc = subprocess.run(
                [sys.executable, "-B", str(Path(discover.__file__).resolve()), "--root", str(tmp)],
                capture_output=True,
                env=env,
                check=False,
            )
            self.assertEqual(proc.returncode, 2)
            payload = json.loads(proc.stderr.decode("utf-8"))
            self.assertIn("不是有效的 agent-hub 根目录", payload["error"])

    def test_sorting_timezone_tiebreak_and_completed_not_autoselected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = make_minimal_hub(Path(directory))
            proj = root / "alpha"
            (proj / "tracks").mkdir(parents=True)
            (proj / "PROGRESS.md").write_text(
                "# Alpha\n- [a](./tracks/a.md)\n- [b](./tracks/b.md)\n- [c](./tracks/c.md)\n- [z](./tracks/z.md)\n",
                encoding="utf-8",
            )
            # b and a have the exact same UTC instant (2026-12-09T00:00:00Z) -> path tiebreak a before b
            (proj / "tracks" / "b.md").write_text(
                "---\nid: b\nstatus: active\nupdated_at: 2026-12-09T08:00:00+08:00\n---\n# B\n",
                encoding="utf-8",
            )
            (proj / "tracks" / "a.md").write_text(
                "---\nid: a\nstatus: active\nupdated_at: 2026-12-09T00:00:00Z\n---\n# A\n",
                encoding="utf-8",
            )
            # c is 2 hours newer in UTC -> must sort first among active
            (proj / "tracks" / "c.md").write_text(
                "---\nid: c\nstatus: active\nupdated_at: 2026-12-09T02:00:00Z\n---\n# C\n",
                encoding="utf-8",
            )
            # z is done even with a future date -> must sort after active
            (proj / "tracks" / "z.md").write_text(
                "---\nid: z\nstatus: done\nupdated_at: 2026-12-10\n---\n# Z\n",
                encoding="utf-8",
            )
            res = discover.discover(root, 2048)
            track_ids = [c["id"] for c in res["projects"][0]["cards"] if c["kind"] == "track"]
            self.assertEqual(track_ids, ["c", "a", "b", "z"])

            # Single completed track must NOT be auto-selected
            for name in ("a.md", "b.md", "c.md"):
                (proj / "tracks" / name).unlink()
            res_done_only = discover.discover(root, 2048)
            self.assertIsNone(res_done_only["auto_select"])

    def test_legacy_fallback_unknown_state_underscore_done_and_single_track(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = make_minimal_hub(Path(directory))
            # Project 1: multi-track with legacy cards + _done + _draft
            p1 = root / "multi-proj"
            (p1 / "tracks" / "_done").mkdir(parents=True)
            (p1 / "PROGRESS.md").write_text(
                "# Multi\n- [legacy-act](./tracks/legacy-act.md)\n- [no-status](./tracks/no-status.md)\n",
                encoding="utf-8",
            )
            (p1 / "tracks" / "legacy-act.md").write_text(
                "# Legacy\n* **支线状态**：🟢 进行中\n", encoding="utf-8"
            )
            (p1 / "tracks" / "no-status.md").write_text(
                "# Unmarked\nJust notes without any status.\n", encoding="utf-8"
            )
            (p1 / "tracks" / "_draft.md").write_text("# Draft\n", encoding="utf-8")
            (p1 / "tracks" / "_done" / "archived.md").write_text("# Archived\n", encoding="utf-8")

            # Project 2: single-track (no tracks/)
            p2 = root / "single-proj"
            p2.mkdir()
            (p2 / "PROGRESS.md").write_text(
                "# Single\n* **课题状态**：🟢 进行中\n## 下次接着做什么\n完成第一步\n",
                encoding="utf-8",
            )

            res = discover.discover(root, 2048)
            by_name = {p["name"]: p for p in res["projects"]}
            m_tracks = {c["id"]: c for c in by_name["multi-proj"]["cards"] if c["kind"] == "track"}
            self.assertEqual(set(m_tracks.keys()), {"legacy-act", "no-status"})
            self.assertEqual(m_tracks["legacy-act"]["state"], "active")
            self.assertEqual(m_tracks["legacy-act"]["state_source"], "fallback")
            self.assertEqual(m_tracks["no-status"]["state"], "unknown")
            self.assertEqual(m_tracks["no-status"]["state_source"], "unknown")

            self.assertTrue(by_name["single-proj"]["is_single_track"])
            tree = discover.render_tree(res)
            self.assertIn("单线（无子课题卡）", tree)
            self.assertIn("进行中[低置信度]", tree)
            self.assertIn("状态未标注", tree)

    def test_index_drift_orphan_and_stale_warnings(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = make_minimal_hub(Path(directory))
            proj = root / "drift-proj"
            (proj / "tracks").mkdir(parents=True)
            (proj / "PROGRESS.md").write_text(
                "# Drift\n| [keep](./tracks/keep.md) | [ghost](./tracks/ghost.md) |\n",
                encoding="utf-8",
            )
            (proj / "tracks" / "keep.md").write_text(
                "---\nid: keep\nstatus: active\nupdated_at: 2026-12-09\n---\n# Keep\n",
                encoding="utf-8",
            )
            (proj / "tracks" / "orphan.md").write_text(
                "---\nid: orphan\nstatus: active\nupdated_at: 2026-12-09\n---\n# Orphan\n",
                encoding="utf-8",
            )
            res = discover.discover(root, 2048)
            codes = {w["code"] for w in res["warnings"]}
            self.assertIn("index_drift_stale", codes)
            self.assertIn("index_drift_orphan", codes)

    def test_duplicate_escape_unreadable_and_broken_link_warnings(self) -> None:
        with tempfile.TemporaryDirectory() as outer_dir:
            outer = Path(outer_dir)
            root = make_minimal_hub(outer / "hub")
            outside = outer / "outside-proj"
            outside.mkdir()
            (outside / "PROGRESS.md").write_text("# Outside\n", encoding="utf-8")

            proj = root / "real-proj"
            (proj / "tracks").mkdir(parents=True)
            (proj / "PROGRESS.md").write_text(
                "# Real\n- [ok](./tracks/ok.md)\n- [bad](./tracks/bad.md)\n",
                encoding="utf-8",
            )
            (proj / "tracks" / "ok.md").write_text(
                "---\nid: ok\nstatus: active\nupdated_at: 2026-12-09\n---\n# OK\n",
                encoding="utf-8",
            )
            bad_card = proj / "tracks" / "bad.md"
            bad_card.write_text(
                "---\nid: bad\nstatus: active\nupdated_at: 2026-12-09\n---\n# Bad\n",
                encoding="utf-8",
            )

            dup_created = create_dir_link(root / "dup-proj", proj)
            esc_created = create_dir_link(root / "esc-proj", outside)
            self.assertTrue(dup_created, "Expected symlink or NTFS junction support for duplicate link test")
            self.assertTrue(esc_created, "Expected symlink or NTFS junction support for escape link test")

            # Simulate broken link for a third directory entry + unreadable error on bad.md
            orig_read_bounded = discover.read_bounded

            def flaky_read(path: Path, limit: int):
                if path.name == "bad.md":
                    return path, None, 0, 0, False, "PermissionError: simulated denied"
                return orig_read_bounded(path, limit)

            broken_placeholder = root / "broken-proj"
            broken_placeholder.mkdir()
            orig_is_broken = discover.is_broken_symlink

            def fake_broken(path: Path) -> bool:
                if path.name == "broken-proj":
                    return True
                return orig_is_broken(path)

            with mock.patch.object(discover, "read_bounded", side_effect=flaky_read), mock.patch.object(
                discover, "is_broken_symlink", side_effect=fake_broken
            ):
                res = discover.discover(root, 2048)

            self.assertEqual([p["name"] for p in res["projects"]], ["real-proj"])
            track_ids = [c["id"] for c in res["projects"][0]["cards"] if c["kind"] == "track"]
            self.assertEqual(track_ids, ["ok"])
            warning_codes = {w["code"] for w in res["warnings"]}
            self.assertTrue(
                {"duplicate_link", "escape_link", "broken_link", "unreadable_card"}.issubset(warning_codes),
                warning_codes,
            )

    def test_qa_zero_index_does_not_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = make_minimal_hub(Path(directory))
            proj = root / "no-qa-proj"
            proj.mkdir()
            (proj / "PROGRESS.md").write_text("# No QA\n", encoding="utf-8")
            qa = discover.discover_qa(root, 2048)
            self.assertEqual(qa["index_count"], 0)
            self.assertEqual(qa["message"], "没有答疑索引")
            tree = discover.render_tree(qa)
            self.assertIn("没有答疑索引", tree)
            self.assertNotIn("no-qa-proj", tree)

    def test_ambiguous_multi_hit_selection(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = make_minimal_hub(Path(directory))
            proj = root / "ambig-proj"
            (proj / "tracks").mkdir(parents=True)
            (proj / "PROGRESS.md").write_text(
                "# Ambig\n- [t1](./tracks/t1.md)\n- [t2](./tracks/t2.md)\n",
                encoding="utf-8",
            )
            for name in ("t1", "t2"):
                (proj / "tracks" / f"{name}.md").write_text(
                    f"---\nid: {name}\nstatus: active\nupdated_at: 2026-12-09\naliases: [shared-kw]\n---\n# {name}\n",
                    encoding="utf-8",
                )
            res = discover.discover(root, 2048)
            hits = discover.match_cards(res, "shared-kw")
            best = min(h["rank"] for h in hits)
            selected = [h for h in hits if h["rank"] == best]
            self.assertEqual(len(selected), 2)
            res["query"] = "shared-kw"
            res["best_rank"] = best
            res["selected"] = selected
            tree = discover.render_tree(res)
            self.assertIn("存在多命中", tree)

    def test_empty_starter_hub_cold_start(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = make_minimal_hub(Path(directory))
            res = discover.discover(root, 2048)
            self.assertEqual(res["project_count"], 0)
            self.assertEqual(res["track_count"], 0)
            self.assertIsNone(res["auto_select"])
            self.assertEqual(res["warnings"], [])
            tree = discover.render_tree(res)
            self.assertIn("0 个课题", tree)
            self.assertIn("_template/", tree)
            self.assertIn("../<工作区目录>/", tree)
            self.assertIn("平级", tree)

    def test_progress_escape_link_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as outer_dir:
            outer = Path(outer_dir)
            root = make_minimal_hub(outer / "hub")
            secret = outer / "outside_secret.md"
            secret.write_text("# TOP SECRET\n", encoding="utf-8")
            proj = root / "sneaky-proj"
            proj.mkdir()
            prog = proj / "PROGRESS.md"
            prog.write_text("# placeholder\n", encoding="utf-8")

            orig_is_link = discover.is_link_entry
            orig_resolve = Path.resolve

            def fake_is_link(path: Path) -> bool:
                if path == prog:
                    return True
                return orig_is_link(path)

            def fake_resolve(self_path: Path, strict: bool = False) -> Path:
                if self_path == prog:
                    return secret.resolve()
                return orig_resolve(self_path, strict=strict)

            with mock.patch.object(discover, "is_link_entry", side_effect=fake_is_link), mock.patch.object(
                Path, "resolve", fake_resolve
            ):
                res = discover.discover(root, 2048)

            self.assertEqual(res["projects"], [])
            self.assertTrue(any(w["code"] == "escape_link" and "PROGRESS.md" in w["path"] for w in res["warnings"]))

    def test_legacy_single_track_inline_fallback_and_single_track_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = make_minimal_hub(Path(directory))
            # 1. Old-template single-track topic without frontmatter or 课题状态
            legacy = root / "legacy-topic"
            legacy.mkdir()
            (legacy / "PROGRESS.md").write_text(
                "# 课题进度\n"
                "## 基本信息\n"
                "* **课题名称**：细胞自噬与蛋白降解\n"
                "## 最近一次会话记录\n"
                "* **日期**：2026-12-09\n"
                "* **做了什么**：完成了质粒构建和测序验证\n"
                "* **下次接着做什么**：下周二做烟草瞬转\n",
                encoding="utf-8",
            )
            # 2. Old-template topic where 做了什么 is placeholder '...' (must not bleed sibling line)
            placeholder_topic = root / "placeholder-topic"
            placeholder_topic.mkdir()
            (placeholder_topic / "PROGRESS.md").write_text(
                "# 占位测试\n"
                "* **做了什么**：...\n"
                "* **下次接着做什么**：跑通第一批预实验\n",
                encoding="utf-8",
            )
            # 3. New single-track topic with explicit frontmatter workspace differing from topic folder name
            modern = root / "modern-single"
            modern.mkdir()
            (modern / "PROGRESS.md").write_text(
                "---\n"
                "id: modern-single\n"
                "status: active\n"
                "updated_at: 2026-12-10 13:55\n"
                "aliases: [ms]\n"
                "workspace: custom-ws-dir\n"
                "summary: \"已完成基线测试\"\n"
                "---\n"
                "# 现代单线课题\n",
                encoding="utf-8",
            )

            res = discover.discover(root, 4096, cwd="/tmp/work/custom-ws-dir")
            by_name = {p["name"]: p for p in res["projects"]}

            leg_card = by_name["legacy-topic"]["cards"][0]
            self.assertEqual(leg_card["summary"], "完成了质粒构建和测序验证；下一步：下周二做烟草瞬转")
            self.assertEqual(leg_card["next"], "下周二做烟草瞬转")

            ph_card = by_name["placeholder-topic"]["cards"][0]
            self.assertEqual(ph_card["summary"], "跑通第一批预实验")

            mod_card = by_name["modern-single"]["cards"][0]
            self.assertEqual(mod_card.get("workspace_match"), "/tmp/work/custom-ws-dir")
            tree = discover.render_tree(res)
            self.assertIn("完成了质粒构建和测序验证；下一步：下周二做烟草瞬转", tree)
            self.assertIn("与当前工作区 *`/tmp/work/custom-ws-dir`* 对应", tree)


class InstantPreInvocationHookTests(unittest.TestCase):
    def setUp(self) -> None:
        import hook as hook_mod

        self.hook = hook_mod
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = make_example_hub(Path(tmp.name))
        for name in ("hook.py", "discover.py"):
            shutil.copyfile(Path(discover.__file__).with_name(name), root / "hub-sync" / name)
        self.hook_script = root / "hub-sync/hook.py"
        route = mock.patch.object(hook_mod, "_resolve_root_safe", return_value=(root, discover))
        route.start()
        self.addCleanup(route.stop)

    def _run_hook_cli(self, payload: dict) -> dict:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        proc = subprocess.run(
            [sys.executable, "-B", "-S", str(self.hook_script)],
            input=raw,
            capture_output=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", errors="replace"))
        return json.loads(proc.stdout.decode("utf-8"))

    def test_non_handoff_and_followup_invocations_noop(self) -> None:
        for payload in (
            {"invocationNum": 0, "lastUserInput": "帮我检查一下代码"},
            {"invocationNum": 0, "lastUserInput": "解释一下接力赛跑的物理原理"},
            {"invocationNum": 0, "lastUserInput": "接力一下我刚才写的这个很长的脚本为什么总是报错呢？"},
            {"invocationNum": 1, "lastUserInput": "接力"},
        ):
            self.assertEqual(self.hook.handle_payload(payload), {}, payload)
        # CLI fast-path check with non-matching input
        self.assertEqual(self._run_hook_cli({"invocationNum": 0, "lastUserInput": "你好"}), {})

    def test_instant_terminate_card_and_protojson_schema(self) -> None:
        # Default safe mode: omits `metadata` completely to avoid Antigravity v2.35-v2.38 ScrubInternalFields panic
        out = self._run_hook_cli({"lastUserInput": "接力", "cwd": r"/work/lab-ws"})
        self.assertEqual(set(out.keys()), {"injectSteps"})
        self.assertEqual(len(out["injectSteps"]), 1)
        step = out["injectSteps"][0]
        self.assertEqual(set(step.keys()), {"systemMessage"})
        sm = step["systemMessage"]
        self.assertEqual(set(sm.keys()), {"systemMessage"})
        msg = sm["systemMessage"]
        self.assertIn("<CARD>", msg)
        self.assertIn("扫描到 `agent-hub` 下有 **3 个课题**", msg)
        self.assertIn("与当前工作区 *`/work/lab-ws`* 对应", msg)
        self.assertIn("`3a` [slides.md](file:///", msg)
        # Persisted note carries code->path mapping for next turn
        self.assertIn("demo-ops/PROGRESS.md", msg)
        self.assertIn("field-notes.md", msg)
        self.assertIn("slides.md", msg)

        # Also test \uXXXX-escaped JSON input and XML-wrapped <USER_REQUEST> input
        escaped_raw = b'{"lastUserInput":"\\u63a5\\u529b","cwd":"/work/slides-ws"}'
        proc = subprocess.run(
            [sys.executable, "-B", "-S", str(self.hook_script)],
            input=escaped_raw,
            capture_output=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0)
        escaped_out = json.loads(proc.stdout.decode("utf-8"))
        self.assertIn("slides", escaped_out["injectSteps"][0]["systemMessage"]["systemMessage"])

        xml_out = self.hook.handle_payload({"lastUserInput": "<USER_REQUEST>\n接力\n</USER_REQUEST>"})
        self.assertIn("扫描到 `agent-hub` 下有 **3 个课题**", xml_out["injectSteps"][0]["systemMessage"]["systemMessage"])

        # Opt-in HUB_SYNC_INSTANT_TERMINATE=1 mode emits metadata.user_markdown + terminate
        with mock.patch.dict(os.environ, {"HUB_SYNC_INSTANT_TERMINATE": "1"}):
            term_out = self.hook.handle_payload({"lastUserInput": "接力", "cwd": r"/work/lab-ws"})
        self.assertEqual(term_out.get("terminationBehavior"), "terminate")
        self.assertIn("user_markdown", term_out["injectSteps"][0]["systemMessage"]["metadata"])

    def test_keyword_lock_disambiguation_and_qa_instant(self) -> None:
        # Unambiguous keyword / shorthand code -> injects locked files without <CARD>
        for q, expected_file in (
            ("接力 ops", "demo-ops/PROGRESS.md"),
            ("接力 sim", "analysis.md"),
            ("接力 3a", "slides.md"),
            ("接力 shared-lab", "field-notes.md"),
        ):
            out = self.hook.handle_payload({"invocationNum": 0, "lastUserInput": q})
            self.assertNotIn("terminationBehavior", out, q)
            sm_text = out["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn(expected_file, sm_text, q)
            self.assertIn("AGENTS.md", sm_text, q)
            self.assertNotIn("<CARD>", sm_text, q)

        # Ambiguous keyword & multi-track project name -> direct disambiguation card
        for q in ("接力 shared", "接力 demo-team", "接力 not-exists"):
            out = self.hook.handle_payload({"invocationNum": 0, "lastUserInput": q})
            sm = out["injectSteps"][0]["systemMessage"]
            self.assertEqual(set(sm.keys()), {"systemMessage"}, q)
            self.assertIn("<CARD>", sm["systemMessage"], q)

        # QA mode -> direct QA index card, no sealed volumes opened, no metadata map
        qa_out = self.hook.handle_payload({"invocationNum": 0, "lastUserInput": "接力提问"})
        qa_sm = qa_out["injectSteps"][0]["systemMessage"]
        self.assertEqual(set(qa_sm.keys()), {"systemMessage"})
        self.assertIn("已封箱 00", qa_sm["systemMessage"])
        self.assertIn("待续 04", qa_sm["systemMessage"])

    def test_hook_follows_displayed_codes_after_reorder(self) -> None:
        path = self.hook_script.parent.parent / "demo-team/tracks/analysis.md"
        for code, stamp in (("3b", "02 10:00"), ("2a", "02 11:30")):
            path.write_text(path.read_text(encoding="utf-8").replace("02 10:00", stamp), encoding="utf-8")
            menu = self._run_hook_cli({"lastUserInput": "接力"})
            message = menu["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn(f"`{code}` [analysis.md]({path.as_uri()})", message)
            locked = self._run_hook_cli({"lastUserInput": f"接力 {code}"})
            context = locked["injectSteps"][0]["systemMessage"]["systemMessage"]
            self.assertIn(path.as_posix(), context)
            self.assertNotIn("<CARD>", context)


if __name__ == "__main__":
    unittest.main()
