import importlib.util
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch


class OfflineBotCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        base = Path(tmp.name)
        source = base / "cc_tg.py"
        shutil.copy(Path(__file__).resolve().parents[1] / "cc_tg.py", source)
        (base / "config.json").write_text(json.dumps({"telegram_token": "dummy-token", "owner_ids": [8]}))
        spec = importlib.util.spec_from_file_location("bot_under_test", source)
        cls.bot = importlib.util.module_from_spec(spec)
        with patch.dict(os.environ, {"HOME": str(base), "CLAUDE_CONFIG_DIR": str(base / "claude")}):
            spec.loader.exec_module(cls.bot)
        cls.addClassCleanup(cls.bot.tg_http.close)
