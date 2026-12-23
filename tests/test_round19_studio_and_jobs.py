import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
SRC_DIR = PROJECT_ROOT / "src"
for p in (str(SCRIPTS_DIR), str(SRC_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import generate_curated_top5_from_report  # noqa: E402
import run_two_hour_short_job  # noqa: E402
import youtube_studio  # noqa: E402


class Round19StudioAndJobsTests(unittest.TestCase):
    def test_xpath_literal_handles_quotes_and_mixed_quotes(self):
        self.assertEqual(youtube_studio._xpath_literal("Publish"), '"Publish"')
        self.assertEqual(youtube_studio._xpath_literal('Say "Hi"'), "'Say \"Hi\"'")
        mixed = youtube_studio._xpath_literal('It\'s "OK"')
        self.assertTrue(mixed.startswith("concat("))
        self.assertIn("It's ", mixed)

    def test_fill_upload_metadata_normalizes_title_whitespace(self):
        title_box = MagicMock()
        title_box.text = "AI 반도체 소식"
        desc_box = MagicMock()
        driver = MagicMock()
        with patch.object(youtube_studio, "wait_for_upload_textboxes", return_value=[title_box, desc_box]), patch.object(
            youtube_studio, "set_textbox"
        ) as mock_set:
            youtube_studio.fill_upload_metadata(driver, "  AI   반도체\n소식  ", "설명")
        mock_set.assert_any_call(title_box, "AI 반도체 소식")

    def test_click_publish_or_done_skips_stale_button_and_clicks_valid_one(self):
        stale_btn = MagicMock()
        stale_btn.text = "게시"
        stale_btn.is_displayed.return_value = True
        stale_btn.get_attribute.side_effect = RuntimeError("stale element reference")

        good_btn = MagicMock()
        good_btn.text = "게시"
        good_btn.is_displayed.return_value = True
        good_btn.get_attribute.side_effect = lambda name: None

        driver = MagicMock()
        driver.find_elements.side_effect = [[stale_btn], [good_btn]]
        with patch.object(youtube_studio, "click_js") as mock_click:
            ok = youtube_studio.click_publish_or_done(driver, "TEST")
        self.assertTrue(ok)
        mock_click.assert_called_once_with(driver, good_btn)

    def test_upload_manifest_passes_devnull_stdin_and_unique_manifest_names(self):
        with patch.object(run_two_hour_short_job.subprocess, "call", return_value=0) as mock_call:
            rc = run_two_hour_short_job.upload_manifest(Path("dummy.json"), "unlisted")
        self.assertEqual(rc, 0)
        self.assertEqual(mock_call.call_args.kwargs.get("stdin"), subprocess.DEVNULL)

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            video = tmp / "v.mp4"
            video.write_bytes(b"mp4")
            yt = MagicMock(
                script="테스트 대본",
                images=[],
                image_prompts=[],
                subtitles_path="",
                metadata={"title": "테스트 제목"},
                has_placeholder_visuals=False,
                placeholder_visual_reasons=[],
            )
            fake_review = {
                "duration": 20.0,
                "review_quality_pass": True,
                "review_archive_status": "generated",
            }
            fake_struct = {"structure_quality_pass": True}
            with patch.object(run_two_hour_short_job, "JOB_DIR", tmp), patch.object(
                run_two_hour_short_job, "RUN_MANIFEST_DIR", tmp / "manifests"
            ), patch.object(
                run_two_hour_short_job, "LATEST_MANIFEST", tmp / "latest.json"
            ), patch.object(
                run_two_hour_short_job, "_video_review_fields", return_value=dict(fake_review)
            ), patch.object(
                run_two_hour_short_job, "build_structure_quality_fields", return_value=dict(fake_struct)
            ), patch.object(
                run_two_hour_short_job, "review_archive_status", return_value="generated"
            ), patch.object(
                run_two_hour_short_job.time, "time_ns", side_effect=[1001, 1002]
            ):
                p1 = run_two_hour_short_job.write_single_item_manifest({"title": "A"}, str(video), yt)
                p2 = run_two_hour_short_job.write_single_item_manifest({"title": "B"}, str(video), yt)
            self.assertNotEqual(p1, p2)
            self.assertTrue(p1.exists())
            self.assertTrue(p2.exists())

    def test_curated_top5_handles_missing_and_utf8_bom_report(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            missing = tmp / "missing.json"
            with patch.object(generate_curated_top5_from_report, "REPORT", missing), patch.object(
                generate_curated_top5_from_report, "OUT_DIR", tmp / "out"
            ):
                with self.assertRaises(SystemExit) as ctx:
                    generate_curated_top5_from_report.main()
            self.assertIn("not found", str(ctx.exception))

            bom_report = tmp / "bom_report.json"
            bom_report.write_text("[]", encoding="utf-8-sig")
            with patch.object(generate_curated_top5_from_report, "REPORT", bom_report), patch.object(
                generate_curated_top5_from_report, "OUT_DIR", tmp / "out"
            ):
                with self.assertRaises(SystemExit) as ctx2:
                    generate_curated_top5_from_report.main()
            self.assertIn("Missing target article", str(ctx2.exception))


if __name__ == "__main__":
    unittest.main()
