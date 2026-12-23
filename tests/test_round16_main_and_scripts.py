import os
import subprocess
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
SRC_DIR = PROJECT_ROOT / "src"
for path in (str(SCRIPTS_DIR), str(SRC_DIR)):
    if path not in sys.path:
        sys.path.insert(0, path)

import project_paths  # noqa: E402


class Round16MainAndScriptsTests(unittest.TestCase):
    def test_project_root_ignores_empty_or_whitespace_moneyprinter_root_env(self):
        expected = PROJECT_ROOT.resolve()
        for blank in ("", "   "):
            with patch.dict(os.environ, {"MONEYPRINTER_ROOT": blank}, clear=False):
                self.assertEqual(project_paths.project_root(), expected)

    def test_prompt_upload_and_crosspost_handles_non_dict_metadata(self):
        fake_sf = types.ModuleType("selenium_firefox")
        fake_kittentts = types.ModuleType("kittentts")
        fake_kittentts.KittenTTS = MagicMock()
        sys.modules.pop("main", None)
        with patch.dict(
            sys.modules,
            {"selenium_firefox": fake_sf, "kittentts": fake_kittentts},
        ):
            import main as main_mod

            yt = MagicMock()
            yt.upload_video.return_value = True
            yt.video_path = "/tmp/short.mp4"
            yt.metadata = None

            with patch.object(main_mod, "question", return_value=" yes "), patch.object(
                main_mod, "maybe_crosspost_youtube_short"
            ) as crosspost_mock:
                main_mod.prompt_upload_and_crosspost(yt)

            crosspost_mock.assert_called_once_with(
                video_path="/tmp/short.mp4",
                title="",
                interactive=True,
            )
        sys.modules.pop("main", None)

    def test_main_cron_job_passes_devnull_stdin(self):
        main_source = (SRC_DIR / "main.py").read_text(encoding="utf-8")
        self.assertIn("subprocess.run(command, stdin=subprocess.DEVNULL)", main_source)

    def test_upload_video_sh_checks_missing_accounts_file_and_prefers_venv(self):
        script_text = (SCRIPTS_DIR / "upload_video.sh").read_text(encoding="utf-8")
        self.assertIn('if [[ ! -f ".mp/youtube.json" ]]; then', script_text)
        self.assertIn("$ROOT_DIR/venv/bin/python", script_text)
        self.assertIn("isinstance(a, dict) and a.get('id')", script_text)


if __name__ == "__main__":
    unittest.main()
