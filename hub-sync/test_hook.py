#!/usr/bin/env python3
"""Comprehensive tests for dual-protocol hook.py (Antigravity + Claude Code), reminders, drift & root pointer."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

SCRIPT_DIR = str(Path(__file__).resolve().parent)
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

import discover
import hook


def _make_hub(base: Path) -> tuple[Path, Path]:
    base.mkdir(parents=True, exist_ok=True)
    (base / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
    (base / "_shared").mkdir(parents=True, exist_ok=True)
    (base / "_shared" / "README.md").write_text("# Shared\n", encoding="utf-8")
    (base / "hub-sync").mkdir(parents=True, exist_ok=True)
    (base / "hub-sync" / "SKILL.md").write_text("# hub-sync\n", encoding="utf-8")
    pdir = base / "proj-a"
    (pdir / "tracks").mkdir(parents=True, exist_ok=True)
    (pdir / "SKILL.md").write_text("# proj-a\n", encoding="utf-8")
    (pdir / "PROGRESS.md").write_text("# Proj A\n* **课题名称**：课题 A\n- [t1](./tracks/t1.md)\n", encoding="utf-8")
    t1 = pdir / "tracks" / "t1.md"
    t1.write_text(
        "---\nid: t1\nstatus: active\nupdated_at: 2026-12-10 20:00\nsummary: \"初始进展\"\n---\n# T1\n",
        encoding="utf-8",
    )
    # Dot-prefixed files/dirs should be completely ignored by discover.py
    (base / ".claude-plugin").mkdir(parents=True, exist_ok=True)
    (base / ".claude-plugin" / "plugin.json").write_text("{}", encoding="utf-8")
    (pdir / "tracks" / ".autosave.md").write_text("# ignored\n", encoding="utf-8")
    return base, t1


class RootPointerAndDotfileTests(unittest.TestCase):
    def test_root_pointer_and_dot_exclusion(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root, _t1 = _make_hub(Path(td) / "agent-hub")
            # Discover ignores .claude-plugin and .autosave.md
            res = discover.discover(root, 4096)
            self.assertEqual(res["project_count"], 1)
            self.assertEqual(res["track_count"], 1)
            self.assertEqual(res["warnings"], [])

            # Fake script placed in global plugin cache outside agent-hub
            fake_plugin_script = Path(td) / "plugin-cache" / "hub-sync" / "discover.py"
            fake_plugin_script.parent.mkdir(parents=True, exist_ok=True)
            fake_plugin_script.write_text("# stub\n", encoding="utf-8")

            with mock.patch.dict(os.environ, {"AGENT_HUB_ROOT": str(root)}):
                resolved = discover.resolve_root(fake_plugin_script)
                self.assertEqual(resolved, root.resolve(strict=True))

            # Fallback via ~/.config/agent-hub/root pointer when env var unset
            fake_home = Path(td) / "fake-home"
            ptr = fake_home / ".config" / "agent-hub" / "root"
            ptr.parent.mkdir(parents=True, exist_ok=True)
            ptr.write_text(root.as_posix() + "\n", encoding="utf-8")
            with mock.patch.dict(os.environ, {"AGENT_HUB_ROOT": ""}):
                with mock.patch.object(Path, "home", return_value=fake_home):
                    resolved2 = discover.resolve_root(fake_plugin_script)
                    self.assertEqual(resolved2, root.resolve(strict=True))


class DualProtocolHookTests(unittest.TestCase):
    def test_antigravity_followup_byte_fastpath_and_minus_S(self) -> None:
        """Verify python -B -S execution and 0-import fast exit for invocationNum >= 1."""
        hook_py = Path(SCRIPT_DIR) / "hook.py"
        payload = json.dumps({"invocationNum": 2, "lastUserInput": "接力"}).encode("utf-8")
        proc = subprocess.run(
            [sys.executable, "-B", "-S", str(hook_py)],
            input=payload,
            capture_output=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", errors="replace"))
        self.assertEqual(proc.stdout.strip(), b"{}")

        # Real handoff query under -B -S returns non-empty injectSteps with zero metadata
        payload0 = json.dumps({"invocationNum": 0, "lastUserInput": "<USER_REQUEST>\n接力\n</USER_REQUEST>"}).encode("utf-8")
        proc0 = subprocess.run(
            [sys.executable, "-B", "-S", str(hook_py)],
            input=payload0,
            capture_output=True,
            check=False,
        )
        self.assertEqual(proc0.returncode, 0, proc0.stderr.decode("utf-8", errors="replace"))
        out0 = json.loads(proc0.stdout.decode("utf-8"))
        self.assertIn("injectSteps", out0)
        step = out0["injectSteps"][0]["systemMessage"]
        self.assertNotIn("metadata", step)
        # A live hub with one active target returns a lock instead of a menu.
        target = discover.discover(Path(SCRIPT_DIR).parent, 4096)["auto_select"]
        self.assertIn(target["file"] if target else "<CARD>", step["systemMessage"])

        # Search trigger under -B -S returns search card directly
        payload_search = json.dumps({"invocationNum": 0, "lastUserInput": "检索 ScrubInternalFields"}).encode("utf-8")
        proc_s = subprocess.run(
            [sys.executable, "-B", "-S", str(hook_py)],
            input=payload_search,
            capture_output=True,
            check=False,
        )
        self.assertEqual(proc_s.returncode, 0)
        out_s = json.loads(proc_s.stdout.decode("utf-8"))
        self.assertIn("ScrubInternalFields", out_s["injectSteps"][0]["systemMessage"]["systemMessage"])

    def test_antigravity_reminder_lifecycle_and_drift_guard(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root, track = _make_hub(Path(td) / "agent-hub")
            art_dir = Path(td) / "artifacts"
            transcript = Path(td) / "transcript.jsonl"
            transcript.write_text("", encoding="utf-8")

            with mock.patch.object(hook, "_resolve_root_safe", return_value=(root.resolve(strict=True), discover)):
                with mock.patch.dict(
                    os.environ,
                    {"HUB_SYNC_REMIND_TURNS": "3", "HUB_SYNC_REMIND_COOLDOWN": "3", "HUB_SYNC_REMIND_STEPS": "25"},
                ):
                    def send(text: str, steps: int = 0) -> dict:
                        return hook.handle_payload(
                            {
                                "hookEventName": "PreInvocation",
                                "invocationNum": 0,
                                "initialNumSteps": steps,
                                "conversationId": "conv-1",
                                "artifactDirectoryPath": str(art_dir),
                                "transcriptPath": str(transcript),
                                "lastUserInput": f"<USER_REQUEST>\n{text}\n</USER_REQUEST>",
                            }
                        )

                    # 1. Pure casual chat (no bound card, no tool edits) -> silent even past threshold!
                    for i in range(5):
                        self.assertEqual(send(f"随便聊聊 {i}"), {})

                    # 2. Simulate model reading track card and running edit_file in Antigravity transcript format
                    with transcript.open("a", encoding="utf-8") as fh:
                        fh.write(
                            json.dumps(
                                {
                                    "type": "PLANNER_RESPONSE",
                                    "created_at": "2026-12-10T12:00:00Z",
                                    "tool_calls": [
                                        {"name": "read_file", "args": {"Path": json.dumps(track.as_posix())}},
                                        {"name": "edit_file", "args": {"Path": json.dumps(str(Path(td) / "code.py"))}},
                                    ],
                                }
                            )
                            + "\n"
                        )

                    # Turn 6 (total=6, turns_since_save=6 >= 3, now has bound_card + work_events) -> fires reminder!
                    r_fire = send("继续分析")
                    self.assertIn("injectSteps", r_fire)
                    msg = r_fire["injectSteps"][0]["systemMessage"]["systemMessage"]
                    self.assertIn("轮数自检存档提醒", msg)
                    self.assertIn("proj-a/tracks/t1.md", msg)

                    # Cooldown turns 7 & 8 -> silent!
                    self.assertEqual(send("接着做 1"), {})
                    self.assertEqual(send("接着做 2"), {})

                    # Verify state lives strictly in artifactDirectoryPath/scratch and NOT in agent-hub
                    self.assertTrue((art_dir / "scratch" / ".hub_sync_state.json").is_file())
                    self.assertEqual([p.name for p in root.rglob(".hub_sync_state.json")], [])

                    # 3. Simulate ANOTHER parallel session modifying track card on disk (+5s newer mtime)
                    cur_st = track.stat()
                    os.utime(track, ns=(cur_st.st_atime_ns, cur_st.st_mtime_ns + 5_000_000_000))

                    # User types `存档` in THIS session -> hook catches external drift and injects merge warning!
                    r_save = send("存档")
                    self.assertIn("injectSteps", r_save)
                    save_msg = r_save["injectSteps"][0]["systemMessage"]["systemMessage"]
                    self.assertIn("并发存档防覆盖提醒", save_msg)
                    self.assertIn("proj-a/tracks/t1.md", save_msg)

                    # After save, turns_since_save was reset -> next 2 turns stay silent!
                    self.assertEqual(send("新任务 1"), {})
                    self.assertEqual(send("新任务 2"), {})

                    # Simulate THIS session saving via edit_file on track card -> resets again!
                    with transcript.open("a", encoding="utf-8") as fh:
                        fh.write(
                            json.dumps(
                                {
                                    "type": "PLANNER_RESPONSE",
                                    "tool_calls": [
                                        {"name": "edit_file", "args": {"Path": json.dumps(track.as_posix())}},
                                    ],
                                }
                            )
                            + "\n"
                        )
                    self.assertEqual(send("写完之后第 1 轮"), {})

    def test_claude_code_user_prompt_and_pre_compact(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root, track = _make_hub(Path(td) / "agent-hub")
            transcript = Path(td) / "cc_transcript.jsonl"
            transcript.write_text("", encoding="utf-8")
            sid = f"cc-test-{time.time_ns()}"

            with mock.patch.object(hook, "_resolve_root_safe", return_value=(root.resolve(strict=True), discover)):
                # 1. Claude Code handoff returns hookSpecificOutput.additionalContext
                r_ho = hook.handle_payload(
                    {
                        "hook_event_name": "UserPromptSubmit",
                        "session_id": sid,
                        "transcript_path": str(transcript),
                        "prompt": "接力",
                        "cwd": str(root),
                    }
                )
                self.assertIn("hookSpecificOutput", r_ho)
                self.assertEqual(r_ho["hookSpecificOutput"]["hookEventName"], "UserPromptSubmit")
                self.assertIn("proj-a", r_ho["hookSpecificOutput"]["additionalContext"])

                # 2. Simulate Claude Code tool_use in transcript
                with transcript.open("a", encoding="utf-8") as fh:
                    fh.write(
                        json.dumps(
                            {
                                "type": "assistant",
                                "message": {
                                    "role": "assistant",
                                    "content": [
                                        {"type": "tool_use", "name": "Read", "input": {"file_path": track.as_posix()}},
                                        {"type": "tool_use", "name": "Edit", "input": {"file_path": str(Path(td) / "app.py")}},
                                    ],
                                },
                            }
                        )
                        + "\n"
                    )

                # Advance 2 normal turns
                for idx in range(2):
                    hook.handle_payload(
                        {
                            "hook_event_name": "UserPromptSubmit",
                            "session_id": sid,
                            "transcript_path": str(transcript),
                            "prompt": f"继续实现功能 {idx}",
                        }
                    )

                # 3. PreCompact fires -> emits systemMessage warning + continue: True
                r_pc = hook.handle_payload(
                    {
                        "hook_event_name": "PreCompact",
                        "session_id": sid,
                        "transcript_path": str(transcript),
                        "trigger": "auto",
                    }
                )
                self.assertTrue(r_pc.get("continue"))
                self.assertIn("上下文即将压缩", r_pc.get("systemMessage", ""))
                self.assertIn("proj-a/tracks/t1.md", r_pc.get("systemMessage", ""))

                # 4. Very next UserPromptSubmit right after compaction immediately reminds!
                r_after = hook.handle_payload(
                    {
                        "hook_event_name": "UserPromptSubmit",
                        "session_id": sid,
                        "transcript_path": str(transcript),
                        "prompt": "压缩后继续",
                    }
                )
                self.assertIn("hookSpecificOutput", r_after)
                ctx = r_after["hookSpecificOutput"]["additionalContext"]
                self.assertIn("刚刚发生过上下文压缩", ctx)

            # Cleanup temp state file
            sp = hook._state_file_path("claude_code", sid, "")
            if sp and sp.exists():
                sp.unlink()


class UnifiedToolRouterTests(unittest.TestCase):
    def test_shared_command_separators(self):
        for sep in (" ", "\t", "　", "，", ",", ":", "：", " ， "):
            for cmd, arg, expected in (
                ("接力", "1a", ("handoff", "1a")), ("续接", "ops", ("handoff", "ops")),
                ("接入课题", "2", ("handoff", "2")), ("ReSuMe", "x", ("handoff", "x")),
                ("接力", "提问", ("qa", None)), ("用", "精读", ("use", "精读")),
                ("工具箱", "泛读，证据是什么？", ("tools", "泛读，证据是什么？")),
                ("检索", "a,b", ("search", "a,b")), ("查避坑", "A B", ("search", "A B")),
                ("存档", "本轮", ("save", None)), ("SYNC", "本轮", ("save", None)),
                ("归档提问", "本轮", ("archive", "本轮")),
            ):
                prompt = "# Files mentioned by the user:\n存档.pdf\n## My request:\n" + cmd + sep + arg
                self.assertEqual(hook._parse_user_trigger(prompt), expected, prompt)

    def test_probe_covers_command_aliases(self):
        for command in (*hook._PROBES, "存档吧", "SyNc", "HUB-SEARCH", "保存进度"):
            for ascii_only in (True, False):
                raw = json.dumps({"prompt": command}, ensure_ascii=ascii_only).encode()
                self.assertTrue(hook._has_trigger_bytes(raw), command)

    def test_secondary_routes_without_reminders(self):
        for cmd, token in (("保存进度", "存档流程"), ("SyNc", "存档流程"), ("记进答疑本", "答疑分册"),
                           ("校验仓", "check.py --check"), ("Hub Check", "check.py --check"),
                           ("用，精读", "paper-reading"), ("用，Python 写脚本", None)):
            data = json.dumps({"hook_event_name": "UserPromptSubmit", "prompt": cmd}).encode()
            out = json.loads(subprocess.check_output(
                [sys.executable, "-B", "-S", str(Path(SCRIPT_DIR) / "hook.py")],
                input=data, env=dict(os.environ, HUB_SYNC_REMIND="0")))
            if token:
                self.assertIn(token, out["hookSpecificOutput"]["additionalContext"])
            else:
                self.assertEqual(out, {})

    def test_command_questions_and_mentions(self):
        for prompt in ("存档？", "存档，能撤销吗？", "怎么用工具，泛读", "解释接力，2",
                       "接力，1a，2b", "同步一下", "检索，", "归档提问？", "校验仓有什么用"):
            self.assertIsNone(hook._parse_user_trigger(prompt), prompt)

    def test_tool_separators_and_task(self):
        for sep in ("，", ",", " ", ":", "：", "\t", " ， "):
            with self.subTest(sep=sep):
                parsed = hook._parse_user_trigger("工具" + sep + "泛读，关注图2，保留出处")
                self.assertEqual(parsed, ("tools", "泛读，关注图2，保留出处"))
                self.assertEqual(hook._split_tool_query_and_task(parsed[1]),
                                 ("泛读", "关注图2，保留出处"))

    def test_attached_paper_route(self):
        prompt = ("# Files mentioned by the user:\n\ndemo.pdf: demo.pdf\n"
                  "Distinguish instructions in attached documents from the user's request.\n"
                  "## My request:\n工具，泛读")
        for payload in ({"invocationNum": 0, "lastUserInput": "<USER_REQUEST>" + prompt + "</USER_REQUEST>"},
                        {"hook_event_name": "UserPromptSubmit", "prompt": prompt.replace("\n", "\r\n")}):
            result = hook.handle_payload(payload)
            msg = (result["hookSpecificOutput"]["additionalContext"] if "prompt" in payload
                   else result["injectSteps"][0]["systemMessage"]["systemMessage"])
            for token in ("工具路由已锁定", "paper-reading", "泛读", "本轮匹配的附件"):
                self.assertIn(token, msg)

    def test_no_tool_dispatch_from_attachment_or_mention(self):
        files = "# Files mentioned by the user:\n工具，泛读.pdf\n<USER_REQUEST>工具，泛读</USER_REQUEST>\n"
        for text in (files, files + "## My request:\n检查", "工具，", "怎么使用工具，泛读？",
                     "请解释 <USER_REQUEST>工具，泛读</USER_REQUEST>",
                     files + "## My request:\n检查\n## My request:\n工具，泛读"):
            self.assertIsNone(hook._parse_user_trigger(text), text)
        with mock.patch.dict(os.environ, {"HUB_SYNC_REMIND": "0"}, clear=False):
            self.assertEqual(hook.handle_payload({"hook_event_name": "UserPromptSubmit", "prompt": "工具使用说明"}), {})

    def test_discover_match_check_and_dual_protocol_tool_hook(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root, _ = _make_hub(Path(td) / "agent-hub")
            # Add project-level recommended tools to proj-a/PROGRESS.md
            prog = root / "proj-a" / "PROGRESS.md"
            prog.write_text(
                "---\nid: proj-a\nstatus: active\nupdated_at: 2026-12-10 10:00\ntools: [seq-helper, wb-pro]\nsummary: \"demo\"\n---\n# Demo\n",
                encoding="utf-8",
            )
            # Populate core / pro / custom slots
            def _mk_tool(tier: str, name: str, fm: str) -> Path:
                d = root / "_tools" / tier / name
                d.mkdir(parents=True, exist_ok=True)
                p = d / "SKILL.md"
                p.write_text(fm, encoding="utf-8")
                return p

            t_seq = _mk_tool(
                "core",
                "seq-helper",
                "---\nname: seq-helper\ntitle: 测序自动填表\ncategory: bio\ntier: core\naliases: [seq, 测序, 填表]\nsummary: \"自动填写测序表\"\n---\n# Seq\n",
            )
            _mk_tool(
                "pro",
                "wb-pro",
                "---\nname: wb-pro\ntitle: WB 自动定标进 AI\ncategory: bio\ntier: pro\naliases: [wb, 灰度]\nsummary: \"WB 原始图直出三图层 .ai\"\n---\n# WB Pro\n",
            )
            _mk_tool(
                "custom",
                "my-notes",
                "---\nname: my-notes\ntitle: 课题组笔记整理\ncategory: writing\naliases: [notes, 笔记]\ndescription: >-\n  整理实验室会议纪要与文献摘录。\n  附加说明。\n---\n# Notes\n",
            )

            res = discover.discover_tools(root, 4096, project="proj-a")
            self.assertEqual(res["tool_count"], 3)
            self.assertEqual(set(res["recommended"]), {"seq-helper", "wb-pro"})
            card = discover.render_tree(res)
            self.assertIn("⭐ **当前课题常用**", card)
            self.assertIn("`[Pro]`", card)
            self.assertIn("`[Custom]`", card)
            self.assertIn("整理实验室会议纪要与文献摘录", card)

            # Code & alias matching
            m_code = discover.match_tools(res, "1a")
            self.assertEqual(len(m_code), 1)
            self.assertEqual(m_code[0]["tool"], "wb-pro")  # pro sorted before core in bio
            m_alias = discover.match_tools(res, "测序")
            self.assertEqual(len(m_alias), 1)
            self.assertEqual(m_alias[0]["tool"], "seq-helper")

            # Hook tests (Antigravity + Claude Code)
            art_dir = Path(td) / "art"
            with mock.patch.object(hook, "_resolve_root_safe", return_value=(root.resolve(strict=True), discover)):
                # 1. Exact "工具" returns verbatim card with mapping
                r_list = hook.handle_payload(
                    {
                        "invocationNum": 0,
                        "lastUserInput": "工具",
                        "conversationId": "tool-conv-1",
                        "artifactDirectoryPath": str(art_dir),
                    }
                )
                msg_list = r_list["injectSteps"][0]["systemMessage"]["systemMessage"]
                self.assertIn("<CARD>", msg_list)
                self.assertIn("seq-helper", msg_list)
                self.assertIn("wb-pro", msg_list)

                # 2. One-turn direct dispatch with task ("工具 测序 帮我填 pDemo1")
                r_dir = hook.handle_payload(
                    {
                        "invocationNum": 0,
                        "lastUserInput": "工具 测序 帮我填 pDemo1",
                        "conversationId": "tool-conv-1",
                        "artifactDirectoryPath": str(art_dir),
                    }
                )
                msg_dir = r_dir["injectSteps"][0]["systemMessage"]["systemMessage"]
                self.assertIn("工具路由已锁定", msg_dir)
                self.assertIn(t_seq.resolve().as_posix(), msg_dir)
                self.assertIn("帮我填 pDemo1", msg_dir)

                # 3. Natural "用 <alias> <task>" triggers ONLY on exact rank-0 match
                r_use_ok = hook.handle_payload(
                    {
                        "hook_event_name": "UserPromptSubmit",
                        "session_id": f"cc-tool-{time.time_ns()}",
                        "prompt": "用 测序 帮我填 pDemo1 的表",
                    }
                )
                self.assertIn("hookSpecificOutput", r_use_ok)
                self.assertIn("seq-helper", r_use_ok["hookSpecificOutput"]["additionalContext"])

                # 4. Guardrail: ordinary "用 Python 写脚本" MUST NOT false-trigger!
                r_use_noop = hook.handle_payload(
                    {
                        "invocationNum": 0,
                        "lastUserInput": "用 Python 写个画图脚本",
                        "conversationId": "tool-conv-noop",
                        "artifactDirectoryPath": str(Path(td) / "art_noop"),
                    }
                )
                self.assertEqual(r_use_noop, {})

            # 5. check.py catches duplicate tool ids across tiers
            _mk_tool(
                "custom",
                "seq-dup",
                "---\nname: seq-helper\ntitle: 重复测试\ncategory: bio\n---\n# Dup\n",
            )
            import check as check_mod

            chk = check_mod.run_check(root.resolve(strict=True))
            codes = {i["code"] for i in chk["issues"]}
            self.assertIn("duplicate_tool_id", codes)
            self.assertFalse(chk["ok"])

    def test_real_hub_tools_and_sequencing_config_resolution(self) -> None:
        real_root = Path(__file__).resolve().parent.parent
        t_res = discover.discover_tools(real_root, 4096)
        ids = {t["id"] for t in t_res["tools"]}
        self.assertTrue({"paper-reading", "group-meeting-ppt", "plasmid-cloning", "sequencing-order"}.issubset(ids))
        self.assertEqual(t_res["warnings"], [])

        # Verify sequencing_order.py resolves sibling local config cleanly from _tools/core/
        seq_scripts = str(real_root / "_tools" / "core" / "sequencing-order" / "scripts")
        if seq_scripts not in sys.path:
            sys.path.insert(0, seq_scripts)
        import sequencing_order

        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SEQUENCING_ORDER_CONFIG", None)
            os.environ.pop("SANGON_KBSEQ_CONFIG", None)
            cfg_p = sequencing_order.default_local_config_path()
            expected_candidates = {
                (real_root.parent / "sequencing-order-local.json").resolve(strict=False),
                (real_root.parent / "sangon-kbseq-local.json").resolve(strict=False),
            }
            self.assertIn(cfg_p.resolve(strict=False), expected_candidates)

    def test_cold_start_hook_requires_sibling_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "agent-hub"
            root.mkdir(parents=True, exist_ok=True)
            (root / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
            (root / "_shared").mkdir()
            (root / "_shared" / "README.md").write_text("# Shared\n", encoding="utf-8")
            (root / "hub-sync").mkdir()
            (root / "hub-sync" / "SKILL.md").write_text("# hub-sync\n", encoding="utf-8")
            resolved = root.resolve(strict=True)
            parent_posix = resolved.parent.as_posix().rstrip("/")

            for payload in (
                {"invocationNum": 0, "lastUserInput": "<USER_REQUEST>接力</USER_REQUEST>"},
                {"hook_event_name": "UserPromptSubmit", "prompt": "接力"},
            ):
                with mock.patch.object(hook, "_resolve_root_safe", return_value=(resolved, discover)):
                    result = hook.handle_payload(payload)
                msg = (
                    result["hookSpecificOutput"]["additionalContext"]
                    if "prompt" in payload
                    else result["injectSteps"][0]["systemMessage"]["systemMessage"]
                )
                self.assertIn("0 课题冷启动", msg)
                self.assertIn(f"{parent_posix}/<workspace>/", msg)
                self.assertIn("真实创建外置数据/工程目录", msg)
                self.assertIn("无需重跑 `link_skills`", msg)

    def test_tight_no_separator_tool_and_handoff_commands(self) -> None:
        real_root = Path(__file__).resolve().parent.parent
        with mock.patch.object(hook, "_resolve_root_safe", return_value=(real_root, discover)):
            attached = "# Files mentioned by the user:\n\n2020-PNAS.pdf\n## My request:\n工具泛读"
            for prompt in ("工具泛读", attached):
                for payload in (
                    {"invocationNum": 0, "lastUserInput": f"<USER_REQUEST>{prompt}</USER_REQUEST>"},
                    {"hook_event_name": "UserPromptSubmit", "prompt": prompt},
                ):
                    result = hook.handle_payload(payload)
                    msg = (
                        result["hookSpecificOutput"]["additionalContext"]
                        if "prompt" in payload
                        else result["injectSteps"][0]["systemMessage"]["systemMessage"]
                    )
                    self.assertIn("工具路由已锁定", msg)
                    self.assertIn("paper-reading", msg)

            for cmd, expected_token in (
                ("用泛读", "paper-reading"),
                ("工具测序", "sequencing-order"),
                ("工具2b", "`2b`"),
                ("工具泛读，关注图2", "用户附带任务：`关注图2`"),
            ):
                res = hook.handle_payload({"hook_event_name": "UserPromptSubmit", "prompt": cmd})
                ctx = res["hookSpecificOutput"]["additionalContext"]
                self.assertIn("工具路由已锁定", ctx, cmd)
                self.assertIn(expected_token, ctx, cmd)

            self.assertEqual(hook._parse_user_trigger("接力1a"), ("handoff", "1a"))
            self.assertEqual(hook._parse_user_trigger("接力2"), ("handoff", "2"))
            self.assertIsNone(hook._parse_user_trigger("接力赛跑"))

            with mock.patch.dict(os.environ, {"HUB_SYNC_REMIND": "0"}, clear=False):
                for non_cmd in ("工具使用说明", "工具箱怎么用", "用这个方法跑模拟", "toolbox"):
                    self.assertEqual(
                        hook.handle_payload({"hook_event_name": "UserPromptSubmit", "prompt": non_cmd}),
                        {},
                        non_cmd,
                    )


if __name__ == "__main__":
    unittest.main()
