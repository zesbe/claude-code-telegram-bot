"""Use deterministic Telegram receipts; never start the bot or a model."""
from pathlib import Path
import tempfile
import time
from unittest.mock import Mock, patch

from offline_bot import OfflineBotCase


class Delivery(OfflineBotCase):
    def setUp(self):
        self.original_tg = self.bot.tg_api
        self.tg = self.enter_patch(patch.object(self.bot, "tg_api"))
        self.enter_patch(patch.object(self.bot.time, "sleep"))
        self.enter_patch(patch.object(self.bot, "log"))
        self.enter_patch(patch.object(self.bot, "HERMES_MODE", True))
        self.stream = self.bot.LiveStream(-123, 8, "project", "claude", "opus",
                                          False, (-123, "project"), time.time())

    def enter_patch(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def test_finalize_retries_only_unconfirmed_chunk_then_sends_status(self):
        # Two paragraphs go into separate wire messages.
        first, second = "x" * 300, "y" * 300
        body = first + "\n\n" + second
        self.tg.side_effect = [{"ok": True}, {}, {}, {}, {"ok": True}, {"ok": True}]
        self.assertFalse(self.stream._queue_seal(None, body))
        self.assertIsNone(self.stream._last_seal)
        self.stream.finalize(body, {})
        texts = [c.kwargs["text"] for c in self.tg.call_args_list]
        self.assertEqual(texts, [first, second, second, second, second, texts[-1]])
        self.assertIn("selesai", texts[-1])
        self.assertTrue(all(c.kwargs["message_thread_id"] == 8 for c in self.tg.call_args_list))

    def test_failed_replacement_keeps_preview_no_success_status(self):
        self.tg.return_value = {}
        self.assertFalse(self.stream._queue_seal(11, "answer"))
        with self.assertRaisesRegex(RuntimeError, "Telegram"):
            self.stream.finalize("answer", {})
        self.assertFalse(any(c.args[0] == "deleteMessage" or "selesai" in c.kwargs.get("text", "")
                             for c in self.tg.call_args_list))

    def test_choice_fallback_is_visible(self):
        raw = "Pilih mode\n[[PICK]]\n1. Merah\n2. Biru\n[[/PICK]]"
        self.tg.side_effect = lambda method, **kw: {} if "reply_markup" in kw else {"ok": True}
        self.stream.finalize(raw, {})
        calls = self.tg.call_args_list
        self.assertTrue(any("Merah" in c.kwargs["text"] and "reply_markup" not in c.kwargs
                            for c in calls))
        self.assertIn("selesai", calls[-1].kwargs["text"])

    def test_oversize_code_keeps_language_indent_and_all_lines(self):
        lines = ["    proses('💧', %d)" % i for i in range(600)]
        chunks = self.bot._smart_chunks("```python\n" + "\n".join(lines) + "\n```")
        self.assertGreater(len(chunks), 1)
        recovered = []
        for chunk in chunks:
            self.assertLessEqual(self.bot._tg_length(chunk), 3500)
            rows = chunk.splitlines()
            self.assertEqual(rows[0], "```python")
            self.assertEqual(rows[-1], "```")
            recovered.extend(rows[1:-1])
        self.assertEqual(lines, recovered)

    def test_long_unicode_line_preserved(self):
        text = "💧" * 5000
        pieces = self.bot._split_chunks(text)
        self.assertEqual("".join(pieces), text)
        self.assertTrue(all(self.bot._tg_length(p) <= 4000 for p in pieces))

    def test_empty_tool_item_and_failed_tool_edit(self):
        self.tg.side_effect = [{"ok": True, "result": {"message_id": 55}}, {}, {"ok": True}]
        for tool in ("", "one", "two"):
            self.stream._outq.put(("tool", ("label", tool)))
        self.stream._outq.put(None)
        self.stream._sender_loop()
        self.assertEqual(self.stream._outq.unfinished_tasks, 0)
        self.assertEqual(self.tg.call_args.kwargs["text"], "two")

    def test_split_send_does_not_hide_failed_prefix(self):
        self.tg.side_effect = [{}, {}, {}, {"ok": True}]
        result = self.bot._send_raw(-123, "a" * 5000)
        self.assertFalse(result.get("ok"))
        self.assertEqual(self.tg.call_count, 3)

    def test_reset_starts_new_session(self):
        self.bot._store[12] = {"active": "x", "windows": {"x": {"session_id": "previous"}}}
        with patch.object(self.bot, "_save_store"), patch.object(self.bot, "_prewarm_async") as warm:
            self.bot.new_session(12)
        self.assertNotEqual(self.bot.load_sess(12)["session_id"], "previous")
        warm.assert_called_once_with(12)

    def test_empty_owner_list_denies_message_and_button(self):
        with patch.object(self.bot, "OWNER_IDS", set()), patch.object(self.bot, "cmd") as cmd:
            msg = {"chat": {"id": 1}, "from": {"id": 7}, "message_id": 42, "text": "/status"}
            self.bot.process({"message": msg})
            self.bot.handle_callback({"id": "cb", "message": msg, "from": msg["from"], "data": "menu"})
        cmd.assert_not_called()
        self.assertEqual([c.kwargs["text"] for c in self.tg.call_args_list], ["🚫 Unauthorized"] * 2)

    def test_attachment_names_unique_and_scoped(self):
        with tempfile.TemporaryDirectory() as wd, patch.object(self.bot.tg_http, "get") as get:
            self.tg.return_value = {"ok": True, "result": {"file_path": "docs/fixture"}}
            get.side_effect = [Mock(content=b"first"), Mock(content=b"second")]
            paths = [Path(self.bot._download_tg_file(wd, "id", "report.csv")) for _ in range(2)]
            self.assertNotEqual(*paths)
            self.assertTrue(all(p.parent == Path(wd) / "uploads" for p in paths))
            self.assertEqual([p.read_bytes() for p in paths], [b"first", b"second"])

    def test_cron_wizard_keeps_origin_topic(self):
        with patch.object(self.bot, "edit_md"):
            self.bot._cron_start_wizard(10, 20, 30)
        self.assertEqual(self.bot._pending_cron[10]["thread_id"], 30)

    def test_rate_penalty_matches_server_delay(self):
        limited = Mock(status_code=429)
        limited.json.return_value = {"parameters": {"retry_after": 300}}
        sent = Mock(status_code=200)
        sent.json.return_value = {"ok": True}
        with patch.object(self.bot.tg_http, "post", side_effect=[limited, sent]), \
                patch.object(self.bot, "_tg_gate_wait", return_value=True), \
                patch.object(self.bot, "_tg_gate_penalize") as penalize:
            # Run the real HTTP wrapper against mock responses only.
            self.assertTrue(self.original_tg("sendMessage", chat_id=10)["ok"])
        penalize.assert_called_once_with(10, 300.1)
