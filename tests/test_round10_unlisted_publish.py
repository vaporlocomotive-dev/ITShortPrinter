from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
for _path in (str(SRC_DIR), str(SCRIPTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)


def _load_script_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class UnlistedDraftPublishRound10Tests(unittest.TestCase):
    def setUp(self):
        self.pub = _load_script_module(
            "publish_draft_unlisted_round10",
            SCRIPTS_DIR / "publish_draft_shorts.py",
        )
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.screen_dir = Path(self._tmp.name) / "screens"

    def test_unlisted_publish_rejects_opened_title_mismatch_before_visibility(self):
        driver = Mock()
        with patch.object(
            self.pub, "read_opened_draft_title", return_value="다른 초안 제목"
        ), patch.object(self.pub, "go_to_visibility_step") as visibility_mock, patch.object(
            self.pub.time, "sleep"
        ):
            with self.assertRaisesRegex(RuntimeError, "mismatch"):
                self.pub.publish_opened_draft(driver, 1, "정상 초안 제목")

        visibility_mock.assert_not_called()
        driver.save_screenshot.assert_not_called()

    def test_unlisted_publish_records_final_verified_url(self):
        driver = Mock()
        with patch.object(
            self.pub, "SCREEN_DIR", self.screen_dir
        ), patch.object(
            self.pub, "read_opened_draft_title", return_value="정상 제목"
        ), patch.object(self.pub, "go_to_visibility_step", return_value=True), patch.object(
            self.pub,
            "capture_video_url",
            side_effect=[
                "https://youtube.com/shorts/initial",
                "https://youtube.com/shorts/final",
            ],
        ), patch.object(self.pub, "select_visibility_radio", return_value=True), patch.object(
            self.pub, "click_publish_or_done", return_value=True
        ), patch.object(self.pub.time, "sleep"):
            result = self.pub.publish_opened_draft(driver, 2, "정상 제목")

        self.assertEqual(result["url"], "https://youtube.com/shorts/final")
        self.assertEqual(result["visibility"], "unlisted")
        self.assertEqual(result["sequence"], 2)
        self.assertTrue(Path(result["screenshot"]).parent == self.screen_dir)
        driver.save_screenshot.assert_called_once_with(result["screenshot"])

    def test_unlisted_publish_rejects_missing_url_after_save(self):
        driver = Mock()
        with patch.object(
            self.pub, "SCREEN_DIR", self.screen_dir
        ), patch.object(
            self.pub, "read_opened_draft_title", return_value="정상 제목"
        ), patch.object(self.pub, "go_to_visibility_step", return_value=True), patch.object(
            self.pub, "capture_video_url", return_value=None
        ), patch.object(self.pub, "select_visibility_radio", return_value=True), patch.object(
            self.pub, "click_publish_or_done", return_value=True
        ), patch.object(self.pub.time, "sleep"):
            with self.assertRaisesRegex(RuntimeError, "URL"):
                self.pub.publish_opened_draft(driver, 1, "정상 제목")

        driver.save_screenshot.assert_called_once()

    def test_public_and_unlisted_share_opened_title_reader(self):
        pub_public = _load_script_module(
            "publish_draft_public_round10",
            SCRIPTS_DIR / "publish_draft_public_shorts.py",
        )
        self.assertIs(pub_public.read_opened_draft_title, self.pub.read_opened_draft_title)


if __name__ == "__main__":
    unittest.main()
