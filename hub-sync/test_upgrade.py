"""Upgrade transaction tests use synthetic releases and never touch client settings."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import upgrade


class UpgradeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "installed"
        self.src = self.root.parent / "upstream"
        self.root.mkdir()
        self.protected = {"_shared/README.md", "_tools/pro/a", "_tools/custom/b",
                          "demo/PROGRESS.md", "check_env.sh", "demo/scripts/data.txt"}
        for name in self.protected | {"AGENTS.md"}:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"keep")
        files = {}
        for name in self.protected | upgrade.REQUIRED | {"_tools/core/demo/a.sh"}:
            path = self.src / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"new")
            files[name] = upgrade.digest(path)
        (self.src / upgrade.MANIFEST).write_text(json.dumps({"version": "test", "files": files}))
        mock = patch.object(upgrade, "smoke")
        self.smoke = mock.start()
        self.addCleanup(mock.stop)
        quiet = patch("builtins.print")
        quiet.start()
        self.addCleanup(quiet.stop)

    def assert_restored(self):
        self.assertEqual((self.root / "AGENTS.md").read_bytes(), b"keep")
        self.assertFalse((self.root / "_tools/core/demo/a.sh").exists())
        self.assertFalse((self.root / upgrade.MANIFEST).exists())

    def test_dry_run_and_bad_hash(self):
        upgrade.update(self.root, self.src, dry=True)
        self.assertFalse((self.root / ".hub-backups").exists())
        (self.src / "AGENTS.md").write_bytes(b"damaged")
        with self.assertRaises(ValueError):
            upgrade.update(self.root, self.src)
        self.assert_restored()

    def test_smoke_failure_rolls_back(self):
        self.smoke.side_effect = [None, RuntimeError("post-install failure")]
        with self.assertRaisesRegex(RuntimeError, "post-install"):
            upgrade.update(self.root, self.src)
        self.assert_restored()

    def test_mid_copy_failure(self):
        original = upgrade.install

        def fail_once(path, data, mode):
            if path.name == "check.py":
                raise OSError("copy stopped")
            original(path, data, mode)

        with patch.object(upgrade, "install", fail_once), self.assertRaises(OSError):
            upgrade.update(self.root, self.src)
        self.assert_restored()

    def test_protection_and_manual_rollback(self):
        upgrade.update(self.root, self.src)
        for name in self.protected:
            self.assertEqual((self.root / name).read_bytes(), b"keep")
        self.assertEqual((self.root / "AGENTS.md").read_bytes(), b"new")
        upgrade.update(self.root, rollback=True)
        self.assert_restored()

    def test_rollback_preserves_later_edits(self):
        upgrade.update(self.root, self.src)
        (self.root / "AGENTS.md").write_bytes(b"edited")
        with self.assertRaisesRegex(RuntimeError, "Local edit"):
            upgrade.update(self.root, rollback=True)
        self.assertEqual((self.root / "AGENTS.md").read_bytes(), b"edited")

    def test_interrupted_transaction_recovery(self):
        upgrade.update(self.root, self.src)
        journal = next((self.root / ".hub-backups").glob("*/transaction.json"))
        data = json.loads(journal.read_bytes())
        upgrade.journal(journal.parent, data, "applying")
        upgrade.update(self.root, self.src)
        self.assert_restored()
