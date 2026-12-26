from __future__ import annotations

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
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


class GenerationFailureRecoveryRound7Tests(unittest.TestCase):
    def test_top5_generation_failure_marks_selected_article_needs_review(self):
        module = _load_script_module(
            "generate_top5_round7", SCRIPTS_DIR / "generate_top5_shorts.py"
        )
        articles = [
            {
                "id": f"article-{idx}",
                "title": f"고유한 IT 뉴스 제목 {idx}",
                "url": f"https://example.com/article-{idx}",
                "source_name": "Source",
                "shorts_score": 80,
            }
            for idx in range(1, 6)
        ]
        failing_youtube = SimpleNamespace(
            for_local_generation=Mock(side_effect=RuntimeError("media generation failed"))
        )
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            with patch.object(module, "OUT_DIR", tmp_path / "batch"), patch.object(
                module, "MANIFEST", tmp_path / "batch" / "manifest.json"
            ), patch.object(module, "collect_ranked_news", return_value=articles), patch.object(
                module, "_load_active_upload_history", return_value=[]
            ), patch.object(module, "select_candidates", return_value=articles), patch.object(
                module, "select_portfolio_articles", return_value=articles
            ), patch.object(module, "mark_shorts_status") as mark_status, patch.object(
                module, "YouTube", failing_youtube
            ):
                with self.assertRaisesRegex(RuntimeError, "media generation failed"):
                    module.main()

        calls = mark_status.call_args_list
        self.assertEqual(calls[0].args[1], "selected")
        self.assertEqual(calls[0].kwargs["rank"], 1)
        self.assertEqual(calls[1].args[1], "needs_review")
        self.assertEqual(calls[1].kwargs["rank"], 1)

    def test_daily2_generation_failure_marks_selected_article_needs_review(self):
        module = _load_script_module(
            "generate_daily2_round7", SCRIPTS_DIR / "generate_daily2_from_archive.py"
        )
        article = {
            "id": "daily-1",
            "title": "데일리 뉴스",
            "url": "https://example.com/daily-1",
            "archive_date": "2026-12-22",
            "daily_rank_ungenerated": 1,
            "source_name": "Source",
            "shorts_score": 70,
        }
        failing_youtube = SimpleNamespace(
            for_local_generation=Mock(side_effect=RuntimeError("render failed"))
        )
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(module, "OUT_DIR", Path(tmp)), patch.object(
                module, "select_daily_articles", return_value=[article]
            ), patch.object(module, "mark_shorts_status") as mark_status, patch.object(
                module, "YouTube", failing_youtube
            ):
                with self.assertRaisesRegex(RuntimeError, "render failed"):
                    module.main()

        self.assertEqual(mark_status.call_args_list[0].args[1], "selected")
        self.assertEqual(mark_status.call_args_list[1].args[1], "needs_review")
        self.assertEqual(mark_status.call_args_list[1].kwargs["rank"], 1)

    def test_yesterday_today_generation_failure_marks_selected_article_needs_review(self):
        module = _load_script_module(
            "generate_yesterday_round7",
            SCRIPTS_DIR / "generate_yesterday_today_top5_from_archive.py",
        )
        article = {
            "id": "yesterday-1",
            "title": "어제 오늘 뉴스",
            "url": "https://example.com/yesterday-1",
            "selection_label_date": "2026-12-22",
            "daily_rank_ungenerated": 2,
            "source_name": "Source",
            "shorts_score": 72,
        }
        failing_youtube = SimpleNamespace(
            for_local_generation=Mock(side_effect=RuntimeError("render failed"))
        )
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(module, "OUT_DIR", Path(tmp)), patch.object(
                module, "select_articles", return_value=[article]
            ), patch.object(module, "mark_shorts_status") as mark_status, patch.object(
                module, "YouTube", failing_youtube
            ):
                with self.assertRaisesRegex(RuntimeError, "render failed"):
                    module.main()

        self.assertEqual(mark_status.call_args_list[0].args[1], "selected")
        self.assertEqual(mark_status.call_args_list[1].args[1], "needs_review")
        self.assertEqual(mark_status.call_args_list[1].kwargs["rank"], 2)


class AtomicArtifactWritesRound7Tests(unittest.TestCase):
    def test_write_script_srt_retries_permission_error_and_preserves_original_on_failure(self):
        from classes import youtube_subtitles

        with tempfile.TemporaryDirectory() as tmp:
            srt_path = Path(tmp) / "subtitles.srt"
            srt_path.write_text("original", encoding="utf-8")
            real_replace = os.replace
            calls: list[int] = []

            def flaky_replace(src, dst):
                calls.append(1)
                if len(calls) == 1:
                    raise PermissionError("locked")
                return real_replace(src, dst)

            with patch.object(
                youtube_subtitles.os, "replace", side_effect=flaky_replace
            ), patch.object(youtube_subtitles.time, "sleep"):
                written = youtube_subtitles.write_script_srt(
                    "새 자막입니다.", str(srt_path), duration_seconds=3.0
                )
            self.assertEqual(written, str(srt_path))
            self.assertIn("새 자막입니다.", srt_path.read_text(encoding="utf-8"))
            self.assertEqual(len(calls), 2)
            self.assertEqual(list(Path(tmp).glob("*.tmp")), [])

            original = srt_path.read_text(encoding="utf-8")
            with patch.object(
                youtube_subtitles.os,
                "replace",
                side_effect=PermissionError("still locked"),
            ), patch.object(youtube_subtitles.time, "sleep"):
                with self.assertRaises(PermissionError):
                    youtube_subtitles.write_script_srt(
                        "실패할 자막입니다.", str(srt_path), duration_seconds=3.0
                    )
            self.assertEqual(srt_path.read_text(encoding="utf-8"), original)
            self.assertEqual(list(Path(tmp).glob("*.tmp")), [])

    def test_write_report_files_retries_permission_error_and_cleans_temp_files(self):
        from youtube_api import performance

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            real_replace = os.replace
            calls: list[int] = []

            def flaky_replace(src, dst):
                calls.append(1)
                if len(calls) == 2:
                    raise PermissionError("report file locked")
                return real_replace(src, dst)

            with patch.object(
                performance, "render_markdown_report", return_value="# report"
            ), patch.object(
                performance.os, "replace", side_effect=flaky_replace
            ), patch.object(performance.time, "sleep"):
                paths = performance.write_report_files({}, output_dir=tmp_path)

            self.assertTrue(Path(paths["json"]).exists())
            self.assertTrue(Path(paths["markdown"]).exists())
            self.assertEqual(calls, [1, 1, 1])
            self.assertEqual(list(tmp_path.glob("*.tmp")), [])

            with patch.object(
                performance, "render_markdown_report", return_value="# report"
            ), patch.object(
                performance.os, "replace", side_effect=PermissionError("locked")
            ), patch.object(performance.time, "sleep"):
                with self.assertRaises(PermissionError):
                    performance.write_report_files({}, output_dir=tmp_path)
            self.assertEqual(list(tmp_path.glob("*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
