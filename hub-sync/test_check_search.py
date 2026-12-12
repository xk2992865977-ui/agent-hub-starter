#!/usr/bin/env python3
"""Regression & concurrency stress tests for hub-sync/check.py and hub-sync/search.py."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

SCRIPT_DIR = str(Path(__file__).resolve().parent)
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import check
import discover
import search


def _make_hub(base: Path) -> Path:
    base.mkdir(parents=True, exist_ok=True)
    (base / "AGENTS.md").write_text("# Agents\n\nSee [shared](./_shared/README.md).\n", encoding="utf-8")
    (base / "_shared").mkdir(parents=True, exist_ok=True)
    (base / "_shared" / "README.md").write_text("# Shared Index\n", encoding="utf-8")
    (base / "_shared" / "rules.md").write_text(
        "# Shared Rules\n\n## Core\n示例组件Δ passes baseline QA.\n",
        encoding="utf-8",
    )
    (base / "hub-sync").mkdir(parents=True, exist_ok=True)
    (base / "hub-sync" / "SKILL.md").write_text("# hub-sync\n", encoding="utf-8")
    return base


def _write_track_project(root: Path, proj: str = "demo-proj") -> tuple[Path, Path]:
    pdir = root / proj
    (pdir / "tracks").mkdir(parents=True, exist_ok=True)
    (pdir / "tracks" / "_done").mkdir(parents=True, exist_ok=True)
    (pdir / "references" / "qa_notes").mkdir(parents=True, exist_ok=True)
    (pdir / "SKILL.md").write_text(f"# {proj}\n", encoding="utf-8")
    progress = pdir / "PROGRESS.md"
    progress.write_text(
        "# Demo Console\n\n* **课题名称**：测试课题\n\n- [alpha](./tracks/alpha.md)\n",
        encoding="utf-8",
    )
    track = pdir / "tracks" / "alpha.md"
    track.write_text(
        "---\n"
        "id: alpha\n"
        "status: active\n"
        "updated_at: 2026-12-10 10:00\n"
        "aliases: [a1, demo]\n"
        "workspace: demo-ws\n"
        'summary: "初始状态"\n'
        "---\n\n"
        "# Alpha Track\n\n"
        "See [console](../PROGRESS.md) and external [data](../../../external-ws/data.csv).\n\n"
        "## 最近一次会话记录\n"
        "* **日期**：2026-12-10 10:00\n"
        "* **做了什么**：初始化支线\n"
        "* **下次接着做什么**：跑验证\n",
        encoding="utf-8",
    )
    return progress, track


class CheckValidatorTests(unittest.TestCase):
    def test_clean_hub_and_violation_detection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = _make_hub(Path(td) / "agent-hub")
            _progress, track = _write_track_project(root)

            # Clean repo passes with 0 errors and 0 warnings
            res = check.run_check(root)
            self.assertTrue(res["ok"], res)
            self.assertEqual(res["error_count"], 0)
            self.assertEqual(res["warning_count"], 0)

            # Introduce broken internal link, hardcoded absolute link, and code-block false positive trap
            track.write_text(
                track.read_text(encoding="utf-8")
                + "\nBroken [missing](./missing.md) and bad [abs](E:/secret/foo.md).\n"
                + "Inline code `[ignored](C:/fake/path.md)` and `<placeholder>` [tmpl](./<name>.md).\n"
                + "```markdown\n[ignored_fence](C:/fake/in_fence.md)\n```\n",
                encoding="utf-8",
            )
            # Introduce .sh with BOM + CRLF
            bad_sh = root / "bad.sh"
            bad_sh.write_bytes(b"\xef\xbb\xbf#!/usr/bin/env bash\r\necho hi\r\n")

            res2 = check.run_check(root)
            self.assertFalse(res2["ok"])
            codes = {i["code"] for i in res2["issues"]}
            self.assertIn("broken_relative_link", codes)
            self.assertIn("absolute_link_path", codes)
            self.assertIn("sh_bom", codes)
            self.assertIn("sh_crlf", codes)
            # Inline code and fenced code examples must NOT trigger false positives
            abs_issues = [i for i in res2["issues"] if i["code"] == "absolute_link_path"]
            self.assertEqual(len(abs_issues), 1)
            self.assertIn("E:/secret/foo.md", str(abs_issues[0]["message"]))

    def test_invalid_frontmatter_and_duplicate_id(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = _make_hub(Path(td) / "agent-hub")
            progress, _track = _write_track_project(root)
            dup = root / "demo-proj" / "tracks" / "beta.md"
            dup.write_text(
                "---\n"
                "id: alpha\n"
                "status: bogus_state\n"
                "updated_at: not-a-date\n"
                "---\n# Beta\n",
                encoding="utf-8",
            )
            progress.write_text(
                progress.read_text(encoding="utf-8") + "- [beta](./tracks/beta.md)\n",
                encoding="utf-8",
            )
            res = check.run_check(root)
            codes = {i["code"] for i in res["issues"]}
            self.assertIn("invalid_status", codes)
            self.assertIn("invalid_updated_at", codes)
            self.assertIn("missing_summary", codes)
            self.assertIn("duplicate_track_id", codes)


class ConcurrencySafeTouchTests(unittest.TestCase):
    def test_cas_conflict_and_sequential_parallel_merge(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = _make_hub(Path(td) / "agent-hub")
            _progress, track = _write_track_project(root)

            # Both Session A and Session B inspect the card at R0
            rev0 = check.inspect_card(track, root)["rev"]

            # Session A saves first at 20:10
            code_a, res_a = check.touch_card(
                track,
                root,
                expect_rev=rev0,
                updated_at="2026-12-10 20:10",
                summary="完成窗口 A 的参数调优",
                done="窗口 A 完成了参数调优与单测",
                next_step="窗口 A 下一步验证",
            )
            self.assertEqual(code_a, 0)
            self.assertTrue(res_a["ok"])
            rev_a = res_a["rev"]
            self.assertNotEqual(rev_a, rev0)

            # Session B tries to save with stale rev0 (default fail mode) -> blocked with exit code 3!
            code_b_fail, res_b_fail = check.touch_card(
                track,
                root,
                expect_rev=rev0,
                on_conflict="fail",
                updated_at="2026-12-10 20:12",
                summary="完成窗口 B 的文档修订",
                done="窗口 B 修订了文档",
                next_step="合并推进",
            )
            self.assertEqual(code_b_fail, 3)
            self.assertTrue(res_b_fail["conflict"])
            self.assertEqual(res_b_fail["current_rev"], rev_a)
            self.assertIn("窗口 A", res_b_fail["current_summary"])

            # Verify Session A's content was completely untouched after conflict rejection
            self.assertEqual(check.inspect_card(track, root)["rev"], rev_a)

            # Session B now saves with --on-conflict merge (or after re-reading with rev_a)
            code_b_merge, res_b_merge = check.touch_card(
                track,
                root,
                expect_rev=rev0,
                on_conflict="merge",
                updated_at="2026-12-10 20:12",
                summary="完成窗口 B 的文档修订",
                done="窗口 B 修订了文档",
                next_step="统一步入验收",
            )
            self.assertEqual(code_b_merge, 0)
            self.assertTrue(res_b_merge["merged_concurrent"])
            self.assertTrue(res_b_merge["merged_parallel_log"])

            final_text = track.read_text(encoding="utf-8")
            self.assertIn("完成窗口 A 的参数调优；完成窗口 B 的文档修订", final_text)
            self.assertIn("并行会话（2026-12-10 20:10）", final_text)
            self.assertIn("窗口 A 完成了参数调优与单测", final_text)
            self.assertIn("窗口 B 修订了文档", final_text)
            # Untouched frontmatter fields preserved
            self.assertIn("aliases: [a1, demo]", final_text)
            self.assertIn("workspace: demo-ws", final_text)

            # Sequential save on a much later day (> 6 hours) rolls over parallel log cleanly
            code_later, res_later = check.touch_card(
                track,
                root,
                updated_at="2026-12-12 09:00",
                summary="新一天进展",
                done="新一天工作",
                next_step="继续推进",
            )
            self.assertEqual(code_later, 0)
            self.assertFalse(res_later["merged_parallel_log"])
            later_text = track.read_text(encoding="utf-8")
            self.assertNotIn("并行会话（2026-12-10 20:10）", later_text)
            self.assertIn("新一天工作", later_text)

    def test_multithread_simultaneous_save_stress(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = _make_hub(Path(td) / "agent-hub")
            _progress, track = _write_track_project(root)
            rev0 = check.inspect_card(track, root)["rev"]

            n_threads = 8
            barrier = threading.Barrier(n_threads)
            results: list[tuple[int, dict]] = []
            errors: list[Exception] = []
            lock = threading.Lock()

            def worker(idx: int) -> None:
                try:
                    barrier.wait(timeout=5.0)
                    code, res = check.touch_card(
                        track,
                        root,
                        expect_rev=rev0,
                        on_conflict="merge",
                        updated_at=f"2026-12-10 20:{10 + idx:02d}",
                        summary=f"W{idx}",
                        done=f"Worker-{idx} done",
                        next_step="All merged",
                    )
                    with lock:
                        results.append((code, res))
                except Exception as exc:
                    with lock:
                        errors.append(exc)

            threads = [threading.Thread(target=worker, args=(i,)) for i in range(n_threads)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=15.0)

            self.assertEqual(errors, [])
            self.assertEqual(len(results), n_threads)
            self.assertTrue(all(code == 0 for code, _ in results))
            # Exactly 1 worker saw original rev0 cleanly; the remaining 7 detected concurrency & merged
            merged_count = sum(1 for _, r in results if r["merged_concurrent"])
            self.assertEqual(merged_count, n_threads - 1)

            # File must remain valid UTF-8 Markdown with valid frontmatter and 0 leftover temp files
            final_text = track.read_text(encoding="utf-8")
            fm = discover.frontmatter(final_text)
            self.assertEqual(fm.get("id"), "alpha")
            self.assertEqual(fm.get("status"), "active")
            for i in range(n_threads):
                self.assertIn(f"W{i}", str(fm.get("summary", "")))
            leftovers = [p.name for p in track.parent.iterdir() if p.name.startswith(".")]
            self.assertEqual(leftovers, [])

    def test_stale_lock_recovery_and_outside_root_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = _make_hub(Path(td) / "agent-hub")
            _progress, track = _write_track_project(root)

            # Plant a stale lock with bogus dead PID and backdated mtime (> 2s)
            fl = check.FileLock(track.resolve(strict=True), stale_sec=2.0)
            fl.lock_path.write_text(json.dumps({"pid": 999999, "ts": time.time() - 60}), encoding="utf-8")
            old_t = time.time() - 10
            os.utime(fl.lock_path, (old_t, old_t))
            code, res = check.touch_card(track, root, updated_at="2026-12-10 21:00", summary="reclaimed")
            self.assertEqual(code, 0)
            self.assertEqual(res["summary"], "reclaimed")
            self.assertTrue(fl.lock_path.exists())  # stable inode, kernel releases the lock
            with check.FileLock(track, timeout=.25):
                pass

            outside = Path(td) / "outside.md"
            outside.write_text("# outside\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                check.resolve_target(str(outside), root.resolve(strict=True))


class CrossTopicSearchTests(unittest.TestCase):
    def test_multi_term_cjk_scope_regex_and_partial(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = _make_hub(Path(td) / "agent-hub")
            _write_track_project(root, "bio-exp")
            (root / "bio-exp" / "references" / "pitfalls.md").write_text(
                "# Pitfalls\n\n## Demo\nRun RIPA for 示例组件Δ.\n"
                "Keep a backup.\n",
                encoding="utf-8",
            )
            (root / "bio-exp" / "tracks" / "_done" / "old-run.md").write_text(
                "# Old Run\n\nCompleted `demo23` validation.\n",
                encoding="utf-8",
            )
            (root / "bio-exp" / "references" / "qa_notes" / "01_membrane.md").write_text(
                "# QA Membrane\n\nCAS2 test follows batch22.\n",
                encoding="utf-8",
            )

            # Multi-term CJK + English AND match across _shared and references
            res = search.search_hub(root, "示例组件Δ QA")
            self.assertEqual(res["match_mode"], "all")
            self.assertEqual(res["total_hits"], 1)
            self.assertEqual(res["hits"][0]["scope"], "shared")
            card = search.render_search_card(res)
            self.assertIn("[共享红线]", card)
            self.assertIn("#L", card)

            # Full-width normalization (ＣＡＳ２ -> CAS2)
            res_fw = search.search_hub(root, "ＣＡＳ２ batch22", scope="qa")
            self.assertEqual(res_fw["total_hits"], 1)
            self.assertEqual(res_fw["hits"][0]["scope"], "qa")

            # Archived _done/ search with --regex
            res_rx = search.search_hub(root, r"demo2[0-4]", scope="done", use_regex=True)
            self.assertEqual(res_rx["total_hits"], 1)
            self.assertEqual(res_rx["hits"][0]["scope"], "done")

            # Partial fallback when no single doc contains both terms
            res_part = search.search_hub(root, "demo23 RIPA")
            self.assertEqual(res_part["match_mode"], "partial")
            self.assertGreaterEqual(res_part["total_hits"], 2)


if __name__ == "__main__":
    unittest.main()
