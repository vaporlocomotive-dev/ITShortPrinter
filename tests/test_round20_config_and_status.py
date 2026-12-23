import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import config  # noqa: E402
import status  # noqa: E402


class Round20ConfigAndStatusTests(unittest.TestCase):
    def test_load_env_file_handles_utf8_bom_export_prefix_and_invalid_bytes(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            env_path.write_text(
                "ROUND20_BOM_KEY='hello'\nexport ROUND20_EXPORT_KEY=\"world\"\n",
                encoding="utf-8-sig",
            )
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("ROUND20_BOM_KEY", None)
                os.environ.pop("ROUND20_EXPORT_KEY", None)
                config.load_env_file(str(env_path), override=True)
                self.assertEqual(os.environ.get("ROUND20_BOM_KEY"), "hello")
                self.assertEqual(os.environ.get("ROUND20_EXPORT_KEY"), "world")

            bad_env = Path(tmpdir) / ".env.bad"
            bad_env.write_bytes(b"\xff\xfeINVALID=1\n")
            # Must not raise on corrupt encoding
            config.load_env_file(str(bad_env), override=True)

    def test_config_getters_handle_overflow_none_and_non_dict_email(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg = Path(tmpdir) / "config.json"
            cfg.write_text(
                json.dumps(
                    {
                        "threads": 1e309,
                        "script_sentence_length": 1e309,
                        "tts_provider": None,
                        "stt_provider": "  LOCAL_WHISPER  ",
                        "email": ["not", "a", "dict"],
                    }
                ),
                encoding="utf-8",
            )
            with patch.object(config, "ROOT_DIR", tmpdir):
                config._config_cache = None
                self.assertEqual(config.get_threads(), 2)
                self.assertEqual(config.get_script_sentence_length(), 6)
                self.assertEqual(config.get_tts_provider(), "edge")
                self.assertEqual(config.get_stt_provider(), "local_whisper")
                self.assertEqual(config.get_email_credentials(), {})

    def test_assert_folder_structure_is_idempotent_under_concurrent_creation(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            mp_dir = Path(tmpdir) / ".mp"
            with patch.object(config, "ROOT_DIR", tmpdir):
                config._config_cache = None
                # Simulate race where directory appears between exists() and makedirs()
                mp_dir.mkdir()
                with patch.object(config.os.path, "exists", return_value=False):
                    config.assert_folder_structure()
            self.assertTrue(mp_dir.is_dir())

    def test_status_safe_print_and_input_handle_broken_pipe_and_eof(self):
        with patch("builtins.print", side_effect=BrokenPipeError("pipe closed")):
            status._safe_print("테스트 메시지")
        with patch("builtins.input", side_effect=EOFError()):
            self.assertEqual(status.question("계속할까요?"), "")
        with patch("builtins.input", side_effect=[UnicodeEncodeError("cp949", "❓", 0, 1, "bad"), EOFError()]):
            self.assertEqual(status._safe_input("❓ 질문"), "")


if __name__ == "__main__":
    unittest.main()
