"""Exercise local Git and topic routing with isolated state and no live services."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch


class ProjectCommands(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        base = Path(tmp.name)
        source = base / "cc_tg.py"
        shutil.copy(Path(__file__).resolve().parents[1] / "cc_tg.py", source)
        (base / "config.json").write_text(json.dumps({"telegram_token": "dummy-token"}))
        spec = importlib.util.spec_from_file_location("bot_under_test", source)
        cls.bot = importlib.util.module_from_spec(spec)
        with patch.dict(os.environ, {"HOME": str(base), "CLAUDE_CONFIG_DIR": str(base / "claude")}):
            spec.loader.exec_module(cls.bot)
        cls.addClassCleanup(cls.bot.tg_http.close)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.git("init", "-q")
        self.window = {"workdir": str(self.root), "session_id": "example", "last_prompt": "fix parser"}
        self.bot._store[12] = {"active": "other", "windows": {
            "other": {**self.window, "last_prompt": "different task"}, "pump": self.window}}
        self.bot._topic_map[12] = {7: "pump"}
        self.msg = {"chat": {"id": 12, "type": "supergroup"}, "from": {"id": 8},
                    "message_thread_id": 7, "message_id": 10}

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True)

    def test_literal_diff_from_subfolder_with_staged_and_unstaged_changes(self):
        filename = "docs @work[2]"
        (self.root / "src").mkdir()
        f = self.root / filename
        f.write_text("one\n")
        self.git("add", "--", filename)
        f.write_text("two\n")
        report = self.bot._project_git(str(self.root / "src"), filename)
        self.assertIn("Staged\n", report)
        self.assertIn("+one", report)
        self.assertIn("Belum di-stage\n", report)
        self.assertIn("+two", report)

    def test_untracked_and_non_repo(self):
        (self.root / "new").write_text("private contents")
        self.assertIn("?? new", self.bot._project_git(str(self.root)))
        report = self.bot._project_git(str(self.root), "new")
        self.assertIn("untracked", report)
        self.assertNotIn("private contents", report)
        self.assertIn("tidak tersedia", self.bot._project_git(str(self.root / "missing")))

    def test_handoff_uses_local_history_and_redacts(self):
        fake = "ghp_" + "x" * 32
        record = {"type": "assistant", "message": {"content": "Tes unit selesai. " + fake}}
        (self.root / "example.jsonl").write_text(json.dumps(record) + "\n")
        with patch.object(self.bot, "_cc_project_dir", return_value=self.root):
            report = self.bot._project_report("/handoff", "", self.window)
        self.assertIn("Tes unit selesai.", report)
        self.assertIn("fix parser", report)
        self.assertNotIn(fake, report)

    def test_retry_uses_original_topic_with_another_window_active(self):
        with patch.object(self.bot.threading, "Thread") as thread:
            self.bot.cmd(12, "/retry", self.msg)
            msg = thread.call_args.kwargs["args"][0]["message"]
        self.assertEqual(msg["message_thread_id"], 7)
        self.assertEqual(msg["text"], "fix parser")

    def test_topic_report_skips_prewarm_and_preserves_at_sign(self):
        (self.root / "foo@bar").touch()
        with patch.object(self.bot, "_prewarm_async") as prewarm, patch.object(self.bot, "tg_api") as api:
            self.bot.process({"message": {**self.msg, "text": "/diff@MyBot foo@bar"}})
        prewarm.assert_not_called()
        self.assertEqual(api.call_args.kwargs["message_thread_id"], 7)
        self.assertIn("untracked", api.call_args.kwargs["text"])
        self.assertIn("foo@bar", api.call_args.kwargs["text"])
