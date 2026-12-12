"""Versioned framework updates. External client relinking runs after commit."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

from check import FileLock, atomic_write_bytes

MANIFEST = "hub-release.json"
TOP = {"AGENTS.md", "README.md", "LICENSE", "NOTICE", ".gitignore", ".gitattributes",
       "link_skills.sh", "link_skills.ps1", "update_hub.sh", "update_hub.ps1", MANIFEST}
PREFIXES = ("hub-sync/", "_template/", "_tools/core/", "mcp/", ".claude-plugin/")
INITIAL = {"_shared/README.md", "_tools/pro/README.md", "_tools/custom/README.md"}
REQUIRED = {"AGENTS.md", "hub-sync/SKILL.md", "hub-sync/check.py", "hub-sync/discover.py",
            "hub-sync/upgrade.py", "hub-sync/test_transactions.py", "hub-sync/test_check_search.py"}


def safe(root, name):
    if not name or any(c in name for c in "\\:") or any(
            part in ("", ".", "..", ".git", "__pycache__") or part.endswith((" ", "."))
            for part in name.split("/")):
        raise ValueError("Invalid path " + name)
    path = root / name
    if path.resolve() != path or path.is_symlink():
        raise ValueError("Linked path " + name)
    return path


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def managed(name):
    return name in TOP or name in INITIAL or name == "_tools/README.md" or name.startswith(PREFIXES)


def stage_release(source, stage):
    manifest = safe(source, MANIFEST)
    raw = manifest.read_bytes()
    info = json.loads(raw)
    files = info["files"]
    if not info["version"] or not REQUIRED.issubset(files) or MANIFEST in files:
        raise ValueError("Incomplete release")
    if len({n.casefold() for n in files}) != len(files):
        raise ValueError("Duplicate release paths")
    for name, expected in files.items():
        src = safe(source, name)
        dst = safe(stage, name)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        if digest(dst) != expected:
            raise ValueError("Release hash mismatch " + name)
    (stage / MANIFEST).write_bytes(raw)
    return info


def smoke(root):
    subprocess.run([sys.executable, "-B", "-X", "utf8", "-m", "unittest", "discover",
                    "-s", "hub-sync"], cwd=root, check=True, timeout=180)


def install(path, data, mode):
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_bytes(path, data)
    if os.name != "nt":
        path.chmod(mode)


def journal(folder, info, state):
    info["state"] = state
    atomic_write_bytes(folder / "transaction.json", json.dumps(info, indent=2).encode())


def restore(root, folder, info):
    entries = list(reversed(info["changes"]))
    for item in entries:
        path = safe(root, item["name"])
        if digest(path) not in (item["old"], item["new"]):
            raise RuntimeError("Local edit prevents rollback " + item["name"])
        if item["old"] and digest(safe(folder, "files/" + item["name"])) != item["old"]:
            raise RuntimeError("Damaged backup " + item["name"])
    journal(folder, info, "restoring")
    for item in entries:
        path = safe(root, item["name"])
        if digest(path) == item["old"]:
            continue
        if item["old"] is None:
            path.unlink()
        else:
            install(path, safe(folder, "files/" + item["name"]).read_bytes(), item["mode"])
    journal(folder, info, "rolled_back")
    print("Rolled back", folder.name)


def update(root, source=None, dry=False, rollback=False):
    root = root.resolve(strict=True)
    backups = safe(root, ".hub-backups")
    with FileLock(root / MANIFEST):
        records = []
        for file in sorted(backups.glob("*/transaction.json"), reverse=True):
            info = json.loads(safe(backups, file.relative_to(backups).as_posix()).read_bytes())
            if info["state"] in ("applying", "restoring"):
                if dry:
                    raise RuntimeError("Interrupted upgrade requires recovery")
                restore(root, file.parent, info)
                print("Interrupted transaction recovered. Run again to update.")
                return
            if info["state"] == "committed":
                records.append((file.parent, info))
        if rollback:
            if not records:
                raise ValueError("No backup available")
            if dry:
                print("Rollback preview", records[0][0])
            else:
                restore(root, *records[0])
            return

        with tempfile.TemporaryDirectory() as tmp:
            stage = Path(tmp).resolve()
            release = stage_release(source.resolve(strict=True), stage)
            changes = []
            for name in sorted(release["files"]) + [MANIFEST]:
                if not managed(name):
                    continue
                dst = safe(root, name)
                top = name.split("/")[0]
                if name in INITIAL and dst.exists():
                    continue
                if "/" in name and top != "_template" and (root / top / "PROGRESS.md").exists():
                    continue
                old, new = digest(dst), digest(stage / name)
                if old != new:
                    print("Update" if old else "Add", name)
                    changes.append(dict(name=name, old=old, new=new,
                                        mode=dst.stat().st_mode & 0o777 if old else None))
            print("Version", release["version"], "changes", len(changes))
            if dry or not changes:
                return
            smoke(stage)
            import time
            folder = backups / (str(time.time_ns()) + "-" + uuid.uuid4().hex[:8])
            folder.mkdir(parents=True)
            info = dict(version=release["version"], changes=changes)
            for item in changes:
                if item["old"]:
                    name = item["name"]
                    dest = safe(folder, "files/" + name)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(safe(root, name), dest)
                    if digest(dest) != item["old"]:
                        raise RuntimeError("Backup mismatch " + name)
            journal(folder, info, "applying")
            try:
                for item in changes:
                    name = item["name"]
                    dst = safe(root, name)
                    if digest(dst) != item["old"]:
                        raise RuntimeError("File changed during update " + name)
                    install(dst, (stage / name).read_bytes(), 0o755 if name.endswith(".sh") else 0o644)
                    if digest(dst) != item["new"]:
                        raise RuntimeError("Verification failed " + name)
                # Test the installed code in isolation from private projects and local tests.
                for name in release["files"]:
                    if name.startswith("hub-sync/"):
                        shutil.copyfile(safe(root, name), stage / name)
                smoke(stage)
                journal(folder, info, "committed")
                print("Backup", folder)
            except BaseException:
                restore(root, folder, info)
                raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--source", type=Path)
    action.add_argument("--rollback", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    update(args.root, args.source, args.dry_run, args.rollback)
