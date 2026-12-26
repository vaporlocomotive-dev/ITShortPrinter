from __future__ import annotations

import importlib
import importlib.util
import json
import os
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"
SCRIPTS_DIR = ROOT / "scripts"
for _p in (str(SRC_DIR), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def _ensure_stub(module_name: str, attrs: dict | None = None) -> None:
    try:
        importlib.import_module(module_name)
    except ModuleNotFoundError:
        stub = types.ModuleType(module_name)
        for k, v in (attrs or {}).items():
            setattr(stub, k, v)
        sys.modules.setdefault(module_name, stub)


class _FakeBy:
    CSS_SELECTOR = "css selector"
    ID = "id"
    NAME = "name"
    TAG_NAME = "tag name"
    XPATH = "xpath"


_ensure_stub("selenium", {})
_ensure_stub("selenium.webdriver", {"Firefox": Mock})
_ensure_stub("selenium.webdriver.common", {})
_ensure_stub("selenium.webdriver.common.by", {"By": _FakeBy})
if not hasattr(sys.modules["selenium"], "webdriver"):
    sys.modules["selenium"].webdriver = sys.modules["selenium.webdriver"]


def _load_script_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class BatchUploadPublicQualityGateTests(unittest.TestCase):
    def test_public_requires_all_three_quality_keys_while_unlisted_keeps_legacy_compat(self) -> None:
        import youtube_api_batch_upload as batch

        incomplete_items = [
            {"overall_quality_pass": True},
            {"review_quality_pass": True, "overall_quality_pass": True},
            {"structure_quality_pass": True, "overall_quality_pass": True},
        ]

        with patch.dict(os.environ, {}, clear=True):
            for item in incomplete_items:
                with self.subTest(item=item):
                    self.assertTrue(batch._quality_failed(item, visibility="public"))
                    self.assertEqual(
                        batch._quality_failure_reason(item, visibility="public"),
                        "quality_fields_incomplete",
                    )

            full_pass = {
                "review_quality_pass": True,
                "structure_quality_pass": True,
                "overall_quality_pass": True,
            }
            self.assertFalse(batch._quality_failed(full_pass, visibility="public"))
            self.assertTrue(
                batch._quality_failed(
                    {**full_pass, "placeholder_visuals_used": True},
                    visibility="public",
                )
            )
            # Legacy unlisted compatibility preserved
            self.assertFalse(
                batch._quality_failed({"overall_quality_pass": True}, visibility="unlisted")
            )

    def test_public_upload_manifest_records_incomplete_skip_reason(self) -> None:
        import youtube_api_batch_upload as batch

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            video = tmp / "clip.mp4"
            video.write_bytes(b"mp4")
            manifest = tmp / "manifest.json"
            output = tmp / "out.json"
            history = tmp / "history.json"
            lock = tmp / "history.lock"
            manifest.write_text(
                json.dumps(
                    [
                        {
                            "rank": 1,
                            "video_path": str(video),
                            "article_title": "Incomplete quality item",
                            "article_url": "https://example.com/incomplete",
                            "metadata": {"title": "불완전 검수 쇼츠"},
                            "overall_quality_pass": True,
                        }
                    ],
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            with patch.dict(
                os.environ,
                {"ALLOW_PUBLIC_UPLOAD": "1", "EXPECTED_YOUTUBE_CHANNEL_ID": "UC_TEST"},
                clear=True,
            ), patch.object(batch, "UPLOAD_HISTORY", history), patch.object(
                batch, "UPLOAD_HISTORY_LOCK", lock
            ), patch.object(
                batch, "get_youtube_channel_config", return_value={"id": "UC_TEST", "name": "Ch", "slug": "ch"}
            ), patch.object(batch, "upload_video") as upload_mock:
                results = batch.upload_manifest_with_api(
                    source_manifest=manifest,
                    output_manifest=output,
                    visibility="public",
                    update_history=False,
                    update_archive=False,
                    start_label="START",
                    done_label="DONE",
                )

            upload_mock.assert_not_called()
            self.assertEqual(len(results), 1)
            self.assertTrue(results[0]["skipped"])
            self.assertEqual(results[0]["skip_reason"], "quality_fields_incomplete")


class PublishDraftPublicQualityGateTests(unittest.TestCase):
    def test_is_reviewed_manifest_item_requires_all_three_true_and_no_placeholders(self) -> None:
        pub = _load_script_module(
            "publish_draft_public_round4_test",
            SCRIPTS_DIR / "publish_draft_public_shorts.py",
        )

        rejected = [
            None,
            "not-a-dict",
            {},
            {"overall_quality_pass": True},
            {"review_quality_pass": True, "overall_quality_pass": True},
            {"structure_quality_pass": True, "overall_quality_pass": True},
            {"review_quality_pass": True, "structure_quality_pass": True},
            {
                "review_quality_pass": True,
                "structure_quality_pass": True,
                "overall_quality_pass": True,
                "placeholder_visuals_used": True,
            },
            {
                "review_quality_pass": "true",
                "structure_quality_pass": True,
                "overall_quality_pass": True,
            },
        ]
        for item in rejected:
            with self.subTest(item=item):
                self.assertFalse(pub._is_reviewed_manifest_item(item))  # type: ignore[arg-type]

        accepted = {
            "review_quality_pass": True,
            "structure_quality_pass": True,
            "overall_quality_pass": True,
            "placeholder_visuals_used": False,
        }
        self.assertTrue(pub._is_reviewed_manifest_item(accepted))


class TwoHourJobProductLaunchSourceMatchTests(unittest.TestCase):
    def test_every_product_launch_source_matches_by_id_and_by_name(self) -> None:
        from news.sources import PRODUCT_LAUNCH_SOURCES

        job = _load_script_module(
            "run_two_hour_short_job_round4_test",
            SCRIPTS_DIR / "run_two_hour_short_job.py",
        )

        self.assertTrue(
            any(s.get("id") == "google_news_device_availability_ko" for s in PRODUCT_LAUNCH_SOURCES)
        )
        for src in PRODUCT_LAUNCH_SOURCES:
            with self.subTest(source_id=src["id"]):
                self.assertTrue(
                    job._is_dedicated_product_launch_archive_source(
                        {"source_id": src["id"], "source_name": ""}
                    )
                )
            with self.subTest(source_name=src["name"]):
                self.assertTrue(
                    job._is_dedicated_product_launch_archive_source(
                        {"source_id": "", "source_name": src["name"]}
                    )
                )

        self.assertFalse(
            job._is_dedicated_product_launch_archive_source(
                {"source_id": "the_verge", "source_name": "The Verge"}
            )
        )

    def test_archive_fallback_preserves_source_id_and_filters_device_availability_feed(self) -> None:
        job = _load_script_module(
            "run_two_hour_short_job_round4_archive_test",
            SCRIPTS_DIR / "run_two_hour_short_job.py",
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "archive.sqlite3"
            con = sqlite3.connect(db_path)
            con.execute(
                """
                CREATE TABLE articles (
                    id TEXT PRIMARY KEY,
                    payload_json TEXT,
                    title TEXT,
                    url TEXT,
                    canonical_url TEXT,
                    source_id TEXT,
                    source_name TEXT,
                    shorts_score INTEGER,
                    event_type TEXT,
                    topic_bucket TEXT,
                    published_at TEXT,
                    fetched_at TEXT,
                    archived_at TEXT,
                    shorts_video_status TEXT
                )
                """
            )
            con.execute(
                "INSERT INTO articles VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    "avail-1",
                    "{}",
                    "갤럭시 S26 국내 판매 시작",
                    "https://example.com/s26-avail",
                    "https://example.com/s26-avail",
                    "google_news_device_availability_ko",
                    "Unrelated Display Name",
                    99,
                    "price_availability",
                    "mobile",
                    "2026-06-09T00:00:00Z",
                    "2026-06-09T00:00:00Z",
                    "2026-06-09T00:00:00Z",
                    "not_generated",
                ),
            )
            con.execute(
                "INSERT INTO articles VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    "general-1",
                    "{}",
                    "NVIDIA updates server GPU roadmap",
                    "https://example.com/gpu-roadmap",
                    "https://example.com/gpu-roadmap",
                    "the_verge",
                    "The Verge",
                    80,
                    "market_context",
                    "ai_infra",
                    "2026-06-09T00:00:00Z",
                    "2026-06-09T00:00:00Z",
                    "2026-06-09T00:00:00Z",
                    "not_generated",
                ),
            )
            con.commit()
            con.close()

            with patch.object(job, "ARCHIVE_DB", db_path):
                candidates = job._archive_fallback_candidates(10, "", set(), set(), [])

        self.assertEqual([c["id"] for c in candidates], ["general-1"])
        self.assertEqual(candidates[0]["source_id"], "the_verge")


class VerifyRecentPublicShortsSafetyTests(unittest.TestCase):
    def test_import_has_no_side_effects_and_main_guards_channel_and_writes_atomically(self) -> None:
        with patch("classes.YouTube.YouTube") as yt_cls:
            mod = _load_script_module(
                "verify_recent_public_shorts_round4_test",
                SCRIPTS_DIR / "verify_recent_public_shorts.py",
            )
            yt_cls.assert_not_called()

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            out_dir = tmp / "missing_out"
            verify_path = out_dir / "verify_public_manifest.json"
            screen_path = out_dir / "verify_public_list.png"

            # 1. Refuses missing channel ID before launching YouTube(...) and creates OUT dir
            with patch.dict(os.environ, {}, clear=True), patch.object(
                mod, "OUT", out_dir
            ), patch.object(mod, "VERIFY", verify_path), patch.object(
                mod, "SCREEN", screen_path
            ), patch.object(
                mod, "get_youtube_channel_config", return_value={"id": "", "name": "", "slug": "ch"}
            ), patch.object(mod, "YouTube") as mock_yt:
                with self.assertRaises(RuntimeError) as ctx:
                    mod.main()
                mock_yt.assert_not_called()
            self.assertTrue(out_dir.exists())
            self.assertIn("YOUTUBE_CHANNEL_ID", str(ctx.exception))

            # 2. Aborts before screenshot/write if verify_expected_studio_channel raises
            failing_driver = Mock()
            failing_yt = SimpleNamespace(browser=failing_driver)
            with patch.dict(
                os.environ, {"EXPECTED_YOUTUBE_CHANNEL_ID": "UC_EXPECTED"}, clear=True
            ), patch.object(mod, "OUT", out_dir), patch.object(
                mod, "VERIFY", verify_path
            ), patch.object(mod, "SCREEN", screen_path), patch.object(
                mod, "get_youtube_channel_config", return_value={"id": "UC_EXPECTED", "name": "MyCh", "slug": "ch"}
            ), patch.object(mod, "YouTube", return_value=failing_yt), patch.object(
                mod, "verify_expected_studio_channel", side_effect=RuntimeError("wrong channel")
            ), patch.object(mod.time, "sleep"):
                with self.assertRaises(RuntimeError):
                    mod.main()

            failing_driver.save_screenshot.assert_not_called()
            failing_driver.quit.assert_called_once()
            self.assertFalse(verify_path.exists())

            # 3. Succeeds with fake driver, ignores corrupt manifest, and writes VERIFY atomically
            (out_dir / "publish_manifest_public.json").write_text("{corrupt", encoding="utf-8")
            (out_dir / "upload_manifest_public.json").write_text(
                json.dumps([{"uploaded_url": "https://youtu.be/abc123"}, "bad-item"]),
                encoding="utf-8",
            )
            fake_link = Mock()
            fake_link.get_attribute.return_value = "https://studio.youtube.com/video/abc123/edit"
            fake_row = Mock(text="Public Short Row")
            fake_row.find_elements.return_value = [fake_link]
            ok_driver = Mock()
            ok_driver.find_element.return_value = SimpleNamespace(text="MyCh 공개 Public")
            ok_driver.find_elements.return_value = [fake_row]
            ok_yt = SimpleNamespace(browser=ok_driver)

            with patch.dict(
                os.environ, {"EXPECTED_YOUTUBE_CHANNEL_ID": "UC_EXPECTED"}, clear=True
            ), patch.object(mod, "OUT", out_dir), patch.object(
                mod, "VERIFY", verify_path
            ), patch.object(mod, "SCREEN", screen_path), patch.object(
                mod, "get_youtube_channel_config", return_value={"id": "UC_EXPECTED", "name": "MyCh", "slug": "ch"}
            ), patch.object(mod, "YouTube", return_value=ok_yt), patch.object(
                mod, "verify_expected_studio_channel"
            ) as verify_mock, patch.object(mod.time, "sleep"):
                result = mod.main()

            verify_mock.assert_called_once_with(ok_driver, "UC_EXPECTED", "MyCh")
            ok_driver.save_screenshot.assert_called_once_with(str(screen_path))
            ok_driver.quit.assert_called_once()
            self.assertTrue(verify_path.exists())
            saved = json.loads(verify_path.read_text(encoding="utf-8"))
            self.assertEqual(saved, result)
            self.assertEqual(saved["expected_urls"], ["https://youtu.be/abc123"])
            self.assertTrue(saved["active_expected_channel"])
            self.assertTrue(saved["body_has_public"])
            self.assertEqual(len(saved["rows"]), 1)


class GenerateCuratedTop5SafetyTests(unittest.TestCase):
    def test_import_has_no_side_effects_and_main_skips_excluded_duplicates_and_recovers_status(self) -> None:
        with patch("classes.YouTube.YouTube.for_local_generation") as gen_mock, patch(
            "pathlib.Path.mkdir"
        ) as mkdir_mock:
            mod = _load_script_module(
                "generate_curated_top5_round4_test",
                SCRIPTS_DIR / "generate_curated_top5_from_report.py",
            )
            gen_mock.assert_not_called()
            mkdir_mock.assert_not_called()

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            out_dir = tmp / "out"
            manifest_path = out_dir / "manifest.json"
            report_path = tmp / "report.json"
            history_path = tmp / "upload_history.json"
            lock_path = tmp / "upload_history.lock"
            video1 = tmp / "item1.mp4"
            video1.write_bytes(b"fake-mp4-data")

            articles = [
                {
                    "id": "excluded-1",
                    "title": "서울 아파트 부동산 분양 특집",
                    "url": "https://example.com/real-estate",
                    "source_name": "News",
                    "shorts_score": 90,
                },
                {
                    "id": "dup-1",
                    "title": "NVIDIA launches RTX 5090 GPU",
                    "url": "https://example.com/rtx-5090",
                    "source_name": "News",
                    "shorts_score": 88,
                },
                {
                    "id": "ok-1",
                    "title": "AMD launches Ryzen 9900X3D processor",
                    "url": "https://example.com/ryzen-9900x3d",
                    "source_name": "News",
                    "shorts_score": 85,
                },
                {
                    "id": "fail-2",
                    "title": "Intel announces Core Ultra laptop chip",
                    "url": "https://example.com/core-ultra",
                    "source_name": "News",
                    "shorts_score": 82,
                },
            ]
            report_path.write_text(json.dumps(articles, ensure_ascii=False), encoding="utf-8")
            history_path.write_text(
                json.dumps(
                    [
                        {
                            "article_title": "NVIDIA launches RTX 5090 GPU",
                            "article_url": "https://example.com/rtx-5090",
                        }
                    ]
                ),
                encoding="utf-8",
            )

            fake_yt_ok = SimpleNamespace(
                metadata={"title": "AMD 라이젠 9900X3D 출시"},
                script="AMD launches Ryzen 9900X3D processor.",
                images=["img1.png"],
                image_prompts=["prompt1"],
                subtitles_path="",
                has_placeholder_visuals=False,
                placeholder_visual_reasons=[],
                generate_video_from_news=Mock(return_value=str(video1)),
            )
            fake_yt_boom = SimpleNamespace(
                generate_video_from_news=Mock(side_effect=RuntimeError("render boom")),
            )

            fake_review = {
                "duration": 30.0,
                "size": [1080, 1920],
                "fps": 30.0,
                "review_file_size_bytes": 1234,
                "frame_path": str(out_dir / "frame_rank3.png"),
                "review_frame_timestamp": 3.0,
                "review_frame_paths": [],
                "review_frame_timestamps": [],
                "review_sheet_path": "",
                "review_sheet_frame_count": 0,
                "review_frame_brightness": 50.0,
                "review_frame_contrast": 20.0,
                "review_frame_brightness_values": [],
                "review_frame_contrast_values": [],
                "review_frame_center_brightness": 50.0,
                "review_frame_center_contrast": 20.0,
                "review_frame_center_brightness_values": [],
                "review_frame_center_contrast_values": [],
                "review_title_frame_count": 1,
                "review_frame_title_contrast": 30.0,
                "review_frame_title_dark_ratio": 0.2,
                "review_frame_title_bright_ratio": 0.02,
                "review_frame_title_contrast_values": [],
                "review_frame_title_dark_ratio_values": [],
                "review_frame_title_bright_ratio_values": [],
                "review_subtitle_frame_count": 1,
                "review_frame_caption_contrast": 35.0,
                "review_frame_caption_dark_ratio": 0.2,
                "review_frame_caption_bright_ratio": 0.02,
                "review_frame_caption_contrast_values": [],
                "review_frame_caption_dark_ratio_values": [],
                "review_frame_caption_bright_ratio_values": [],
                "review_frame_motion_scores": [],
                "review_frame_average_motion_score": 10.0,
                "review_audio_peak": 0.7,
                "review_audio_rms": 0.2,
                "review_warnings": [],
                "review_quality_pass": True,
                "used_temp_copy": False,
            }
            fake_structure = {
                "structure_warnings": [],
                "structure_quality_pass": True,
            }

            status_calls: list[tuple[str, str, int | None]] = []

            def record_status(article, status, rank=None, **_kwargs):
                status_calls.append((article["id"], status, rank))

            with patch.object(mod, "OUT_DIR", out_dir), patch.object(
                mod, "MANIFEST", manifest_path
            ), patch.object(mod, "REPORT", report_path), patch.object(
                mod, "UPLOAD_HISTORY", history_path
            ), patch.object(mod, "UPLOAD_HISTORY_LOCK", lock_path), patch.object(
                mod, "TARGET_TITLES", [a["title"] for a in articles]
            ), patch.object(
                mod, "mark_shorts_status", side_effect=record_status
            ), patch.object(
                mod.YouTube, "for_local_generation", side_effect=[fake_yt_ok, fake_yt_boom]
            ), patch.object(mod, "TTS", return_value=object()), patch.object(
                mod, "extract_video_review_frame", return_value=fake_review
            ), patch.object(
                mod, "build_structure_quality_fields", return_value=fake_structure
            ), patch.object(mod, "review_archive_status", return_value="generated"):
                with self.assertRaises(RuntimeError) as ctx:
                    mod.main()

            self.assertIn("render boom", str(ctx.exception))
            # excluded-1 and dup-1 were skipped; ok-1 completed; fail-2 marked needs_review
            self.assertEqual(
                status_calls,
                [
                    ("ok-1", "selected", 3),
                    ("ok-1", "generated", 3),
                    ("fail-2", "selected", 4),
                    ("fail-2", "needs_review", 4),
                ],
            )
            # Item 1's atomically written manifest remains intact
            saved_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(len(saved_manifest), 1)
            self.assertEqual(saved_manifest[0]["article_id"], "ok-1")
            self.assertTrue(saved_manifest[0]["overall_quality_pass"])


if __name__ == "__main__":
    unittest.main()
