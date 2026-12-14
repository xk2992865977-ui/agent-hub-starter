"""Upgrade transaction tests use synthetic releases and never touch client settings."""
import http.server
import json
import os
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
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


class _ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


class WrapperTests(unittest.TestCase):
    REPO_ROOT = Path(__file__).resolve().parents[1]

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.hub = self._make_sandbox_hub(self.base / "hub")
        self.zip_path = self.base / "release.zip"
        self._make_release_zip(self.zip_path)
        self.server, self.port, self.requests_log = self._start_server(self.zip_path.read_bytes())
        self.addCleanup(self._stop_server)

    def _stop_server(self):
        self.server.shutdown()
        self.server.server_close()

    def _make_release_zip(self, zip_path: Path, prefix: str = "agent-hub-starter-main/", add_macosx: bool = True):
        manifest = json.dumps({"version": "1.2.1", "files": {"AGENTS.md": "dummy"}}, indent=2)
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(prefix + "AGENTS.md", "# Synthetic Agents\n")
            zf.writestr(prefix + "hub-release.json", manifest)
            if add_macosx:
                zf.writestr("__MACOSX/._AGENTS.md", "appledouble")

    def _make_sandbox_hub(self, hub_dir: Path) -> Path:
        hub_dir.mkdir(parents=True, exist_ok=True)
        for name in ("update_hub.ps1", "update_hub.sh"):
            shutil.copyfile(self.REPO_ROOT / name, hub_dir / name)
        (hub_dir / "AGENTS.md").write_text("# Hub\n", encoding="utf8")
        sync_dir = hub_dir / "hub-sync"
        sync_dir.mkdir()
        stub = (
            "import argparse, json\n"
            "from pathlib import Path\n"
            "p = argparse.ArgumentParser()\n"
            "p.add_argument('--root', type=Path, required=True)\n"
            "p.add_argument('--source', type=Path)\n"
            "p.add_argument('--rollback', action='store_true')\n"
            "p.add_argument('--dry-run', action='store_true')\n"
            "a = p.parse_args()\n"
            "info = {\n"
            "  'source': str(a.source) if a.source else None,\n"
            "  'has_agents': bool(a.source and (a.source / 'AGENTS.md').is_file()),\n"
            "  'has_manifest': bool(a.source and (a.source / 'hub-release.json').is_file()),\n"
            "}\n"
            "(a.root / 'receipt.json').write_text(json.dumps(info), encoding='utf8')\n"
        )
        (sync_dir / "upgrade.py").write_text(stub, encoding="utf8")
        return hub_dir

    def _start_server(self, zip_bytes: bytes):
        requests_log = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                requests_log.append(self.path)
                if self.path.endswith("/repo/archive/refs/heads/main.zip"):
                    self.send_response(200)
                    self.send_header("Content-Type", "application/zip")
                    self.send_header("Content-Length", str(len(zip_bytes)))
                    self.end_headers()
                    self.wfile.write(zip_bytes)
                else:
                    self.send_response(404)
                    self.end_headers()

            def log_message(self, format, *args):
                pass

        server = _ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        return server, port, requests_log

    def _clean_env(self, extra_bins=None) -> dict:
        env = {}
        drop = {"http_proxy", "https_proxy", "all_proxy", "no_proxy"}
        for k, v in os.environ.items():
            if k.lower() not in drop:
                env[k] = v
        parts = [str(p) for p in (extra_bins or [])]
        parts.append(str(Path(sys.executable).parent))
        if "PATH" in env and env["PATH"]:
            parts.append(env["PATH"])
        env["PATH"] = os.pathsep.join(parts)
        return env

    def _read_receipt(self) -> dict:
        receipt = self.hub / "receipt.json"
        self.assertTrue(receipt.is_file(), "upgrade stub did not produce receipt.json")
        return json.loads(receipt.read_text(encoding="utf8"))

    def _find_bash(self):
        if os.name != "nt":
            return shutil.which("bash")
        for candidate in (Path(r"C:\Program Files\Git\usr\bin\bash.exe"), Path(r"C:\Program Files\Git\bin\bash.exe")):
            if candidate.is_file():
                return str(candidate)
        return None

    def _run_ps1(self, args, env=None):
        cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
               "-File", str(self.hub / "update_hub.ps1"), *args]
        return subprocess.run(cmd, cwd=self.hub, env=env or self._clean_env(),
                              capture_output=True, encoding="utf-8", errors="replace", timeout=30)

    def _run_sh(self, args, env=None):
        bash = self._find_bash()
        extra = []
        if os.name == "nt":
            for candidate in (Path(r"C:\Program Files\Git\mingw64\bin"), Path(r"C:\Program Files\Git\usr\bin")):
                if candidate.is_dir():
                    extra.append(candidate)
        run_env = env if env is not None else self._clean_env()
        if extra:
            run_env = dict(run_env)
            run_env["PATH"] = run_env["PATH"] + os.pathsep + os.pathsep.join(str(p) for p in extra)
        cmd = [bash, str(self.hub / "update_hub.sh"), *args]
        return subprocess.run(cmd, cwd=self.hub, env=run_env,
                              capture_output=True, encoding="utf-8", errors="replace", timeout=30)

    @unittest.skipUnless(os.name == "nt", "PowerShell wrapper tests run on Windows")
    def test_ps1_local_zip_source(self):
        res = self._run_ps1(["-NoLink", "-LocalSource", str(self.zip_path)])
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        receipt = self._read_receipt()
        self.assertTrue(receipt["has_agents"])
        self.assertTrue(receipt["has_manifest"])

    @unittest.skipUnless(os.name == "nt", "PowerShell wrapper tests run on Windows")
    def test_ps1_git_failure_falls_back_to_zip(self):
        bin_dir = self.base / "bin_fail"
        bin_dir.mkdir()
        (bin_dir / "git.cmd").write_text("@echo off\r\nexit /b 128\r\n", encoding="ascii")
        res = self._run_ps1(
            ["-NoLink", "-RepoUrl", f"http://127.0.0.1:{self.port}/repo"],
            env=self._clean_env([bin_dir]),
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        receipt = self._read_receipt()
        self.assertTrue(receipt["has_agents"])
        self.assertTrue(receipt["has_manifest"])

    @unittest.skipUnless(os.name == "nt", "PowerShell wrapper tests run on Windows")
    def test_ps1_proxy_forwarded_to_git_and_zip(self):
        bin_dir = self.base / "bin_proxy"
        bin_dir.mkdir()
        log_file = self.base / "git_args.txt"
        (bin_dir / "git.cmd").write_text(
            "@echo off\r\n"
            "echo %*>> \"%FAKE_GIT_LOG%\"\r\n"
            "exit /b 128\r\n",
            encoding="ascii",
        )
        env = self._clean_env([bin_dir])
        env["FAKE_GIT_LOG"] = str(log_file)
        proxy_url = f"http://127.0.0.1:{self.port}"
        res = self._run_ps1(
            ["-NoLink", "-RepoUrl", "http://example.invalid/repo", "-Proxy", proxy_url],
            env=env,
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        git_args = log_file.read_text(encoding="utf8")
        self.assertIn(f"http.proxy={proxy_url}", git_args)
        self.assertIn(f"https.proxy={proxy_url}", git_args)
        self.assertIn("http://example.invalid/repo/archive/refs/heads/main.zip", self.requests_log)
        self.assertTrue(self._read_receipt()["has_manifest"])

    @unittest.skipUnless(os.name == "nt", "PowerShell wrapper tests run on Windows")
    def test_ps1_git_timeout_falls_back_to_zip(self):
        bin_dir = self.base / "bin_slow"
        bin_dir.mkdir()
        (bin_dir / "git.cmd").write_text(
            "@echo off\r\n"
            "\"%FAKE_PYTHON%\" -c \"import time; time.sleep(15)\"\r\n",
            encoding="ascii",
        )
        env = self._clean_env([bin_dir])
        env["FAKE_PYTHON"] = sys.executable
        t0 = time.monotonic()
        res = self._run_ps1(
            ["-NoLink", "-RepoUrl", f"http://127.0.0.1:{self.port}/repo", "-TimeoutSec", "2"],
            env=env,
        )
        elapsed = time.monotonic() - t0
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertLess(elapsed, 12.0)
        self.assertTrue(self._read_receipt()["has_manifest"])

    def test_sh_local_zip_source(self):
        if not self._find_bash():
            self.skipTest("bash not available")
        zip_arg = self.zip_path.as_posix()
        res = self._run_sh(["--no-link", "--local-source", zip_arg])
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        receipt = self._read_receipt()
        self.assertTrue(receipt["has_agents"])
        self.assertTrue(receipt["has_manifest"])

    def test_sh_git_failure_and_proxy_fallback(self):
        if not self._find_bash():
            self.skipTest("bash not available")
        bin_dir = self.base / "sh_bin"
        bin_dir.mkdir()
        log_file = self.base / "sh_git_args.txt"
        fake_git = bin_dir / "git"
        fake_git.write_bytes(
            b"#!/bin/sh\n"
            b"printf '%s\\n' \"$@\" >> \"$FAKE_GIT_LOG\"\n"
            b"exit 128\n"
        )
        fake_git.chmod(0o755)
        env = self._clean_env([bin_dir])
        env["FAKE_GIT_LOG"] = log_file.as_posix()
        proxy_url = f"http://127.0.0.1:{self.port}"
        res = self._run_sh(
            ["--no-link", "--repo", "http://example.invalid/repo", "--proxy", proxy_url],
            env=env,
        )
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        git_args = log_file.read_text(encoding="utf8")
        self.assertIn(f"http.proxy={proxy_url}", git_args)
        self.assertIn(f"https.proxy={proxy_url}", git_args)
        self.assertIn("http://example.invalid/repo/archive/refs/heads/main.zip", self.requests_log)
        self.assertTrue(self._read_receipt()["has_manifest"])
