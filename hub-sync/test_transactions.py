"""Portable integration checks against disposable hubs."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import check
import discover
import search
from test_check_search import _make_hub, _write_track_project
from test_discover import make_example_hub


class Transactions(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = _make_hub(Path(tmp.name).resolve())
        self.progress, self.card = _write_track_project(self.root)
        self.rev = check.compute_rev(self.card.read_bytes())

    def save(self, **kw):
        return check.touch_card(self.card, self.root, expect_rev=self.rev, **kw)

    def test_conflict_preserves_both_todos(self):
        self.save(done="first", next_step="todo-alpha", session="a")
        code, result = self.save(done="second", next_step="todo-beta", on_conflict="merge")
        self.assertEqual(code, 0)
        current = self.card.read_text(encoding="utf8").split("**下次接着做什么**")[-1]
        self.assertIn("todo-alpha", current)
        self.assertIn("todo-beta", current)
        self.assertEqual(self.save(on_conflict="merge", status="done")[0], 3)
        self.assertEqual(check.compute_rev(self.card.read_bytes()), result["rev"])

    def test_history_rollover_and_search(self):
        for i in range(9):
            code, res = self.save(done="record%d" % i, session="s%d" % i,
                                  updated_at="2026-01-%02d 10:00" % (i + 1))
            self.assertEqual(code, 0)
            self.rev = res["rev"]
        self.assertEqual(len(list((self.progress.parent / "history").glob("*.json"))), 9)
        self.assertGreater(search.search_hub(self.root, "record0", scope="history")["total_hits"], 0)
        self.assertNotIn("record0", self.card.read_text(encoding="utf8"))

    def test_recover_after_interrupted_history_commit(self):
        with patch.object(Path, "rename", side_effect=PermissionError()):
            _, res = self.save(done="committed")
        self.assertTrue(res["history_pending"])
        self.rev = res["rev"]
        self.save(done="next")
        folder = self.progress.parent / "history"
        self.assertEqual(len(list(folder.glob("*.json"))), 2)
        self.assertFalse(list(folder.glob("*.pending")))

    def test_body_patch_and_stale_rejection(self):
        edits = [{"old": "Alpha Track", "new": "New Track"}]
        code, res = self.save(patch=edits, summary="changed", done="edited")
        self.assertEqual(code, 0)
        self.assertIn("New Track", self.card.read_text(encoding="utf8"))
        self.assertEqual(self.save(patch=edits, on_conflict="merge")[0], 3)
        self.rev = res["rev"]
        for old in ("status: active", "edited", "missing", "a"):
            with self.assertRaises(ValueError):
                self.save(patch=[{"old": old, "new": "x"}], summary="invalid")
        self.assertEqual(check.compute_rev(self.card.read_bytes()), self.rev)

    def test_live_lock_cannot_expire(self):
        with check.FileLock(self.card) as owner:
            old = time.time() - 90
            os.utime(owner.lock_path, (old, old))
            with self.assertRaises(TimeoutError):
                with check.FileLock(self.card, timeout=.05):
                    self.fail("entered live lock")

    def test_process_exit_releases_lock(self):
        code = ("from check import FileLock; import os,sys; from pathlib import Path; "
                "lock=FileLock(Path(sys.argv[1])); lock.acquire(); os._exit(0)")
        subprocess.run([sys.executable, "-B", "-c", code, str(self.card)],
                       cwd=Path(check.__file__).parent, check=True, timeout=10)
        with check.FileLock(self.card, timeout=.25):
            pass

    def test_nonactive_single(self):
        self.card.unlink()
        for state in ("done", "blocked", "paused"):
            self.progress.write_text("---\nid: demo\nstatus: %s\n---\n# Demo\n" % state, encoding="utf8")
            info = discover.discover(self.root, 4096)
            self.assertIsNone(info["auto_select"])
            self.assertEqual(discover.route_handoff(info)["action"], "SELECT_PROJECT")
            self.assertEqual(discover.route_handoff(info, "1")["action"], "LOCKED")

    def test_cli_project_routes(self):
        demo = make_example_hub(self.root / "sample")
        for query, action in (("demo-team", "SELECT_TRACK"), ("shared-lab", "LOCKED"),
                              ("absent-word", "NO_MATCH"), ("prev", "LOCKED")):
            output = subprocess.check_output([sys.executable, "-B", discover.__file__, "--root",
                str(demo), "--query", query, "--format", "json"])
            self.assertEqual(json.loads(output)["decision"]["action"], action)


    def test_cli_snapshot_and_commit(self):
        cmd = [sys.executable, "-B", check.__file__, "--root", str(self.root)]
        target = str(self.card)
        before = json.loads(subprocess.check_output(cmd + ["--rev", target, "--include-body"]))
        self.assertIn("Alpha Track", before["body"])
        self.assertEqual(self.rev, before["rev"])
        edits = self.root / "pending.json"
        edits.write_text('[{"old":"Alpha Track","new":"New Title"}]')
        touch = cmd + ["--touch", target, "--patch", str(edits), "--summary", "touched"]
        self.assertEqual(subprocess.run(touch, capture_output=True).returncode, 2)
        touch += ["--expect-rev", before["rev"]]
        result = json.loads(subprocess.check_output(touch))
        self.assertTrue(result["ok"])
        self.assertEqual(subprocess.run(touch, capture_output=True).returncode, 3)
        self.assertIn("New Title", self.card.read_text(encoding="utf8"))

    def test_multiline_summary_bom_crlf(self):
        raw = self.card.read_text(encoding="utf8").replace('summary: "初始状态"', "summary: >\n  old line\n  obsolete")
        self.card.write_bytes(raw.replace("\n", "\r\n").encode("utf-8-sig"))
        self.rev = check.compute_rev(self.card.read_bytes())
        self.assertEqual(self.save(summary="new")[0], 0)
        data = self.card.read_bytes()
        self.assertTrue(data.startswith(b"\xef\xbb\xbf"))
        self.assertNotIn(b"obsolete", data)
        self.assertIn(b"\r\n", data)
        self.assertEqual(check.inspect_card(self.card, self.root)["summary"], "new")
