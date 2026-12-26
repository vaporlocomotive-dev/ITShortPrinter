import json
import os
import ssl
import sys
import tempfile
import unittest
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
SRC_DIR = PROJECT_ROOT / "src"
for path in (str(SCRIPTS_DIR), str(SRC_DIR)):
    if path not in sys.path:
        sys.path.insert(0, path)

import gemini_image  # noqa: E402
import llm_provider  # noqa: E402
import utils  # noqa: E402
from classes import youtube_subtitles  # noqa: E402
from youtube_api import feedback, performance  # noqa: E402


class Round13ApiCoreAndSecurityTests(unittest.TestCase):
    def test_feedback_merge_preserves_camel_case_fallback_when_snake_case_is_none(self):
        now = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
        published = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)
        videos = [
            {
                "video_id": "vid12345",
                "title": "Test Video",
                "published_at": published.isoformat(),
                "views": None,
                "viewCount": 512,
                "likes": None,
                "likeCount": 42,
                "comments": None,
                "commentCount": 7,
            }
        ]
        analytics = {
            "vid12345": {
                "average_view_percentage": None,
                "averageViewPercentage": 72.5,
                "average_view_duration_seconds": None,
                "averageViewDuration": 21.4,
            }
        }
        rows = feedback.merge_48h_snapshots([], videos, analytics, now=now)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["views"], 512)
        self.assertEqual(rows[0]["likes"], 42)
        self.assertEqual(rows[0]["comments"], 7)
        self.assertAlmostEqual(rows[0]["average_view_percentage"], 72.5)
        self.assertAlmostEqual(rows[0]["average_view_duration_seconds"], 21.4)

    def test_feedback_load_json_strict_raises_on_corrupt_and_invalid_utf8(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            corrupt = Path(tmpdir) / "corrupt.json"
            corrupt.write_text("{broken", encoding="utf-8")
            bad_utf8 = Path(tmpdir) / "bad_utf8.json"
            bad_utf8.write_bytes(b"\xff\xfe\x00")
            missing = Path(tmpdir) / "missing.json"

            self.assertEqual(feedback.load_json(missing, [], strict=True), [])
            self.assertEqual(feedback.load_json(bad_utf8, []), [])
            with self.assertRaises(json.JSONDecodeError):
                feedback.load_json(corrupt, [], strict=True)
            with self.assertRaises(UnicodeDecodeError):
                feedback.load_json(bad_utf8, [], strict=True)

    def test_collect_48h_and_weekly_feedback_fail_loudly_without_wiping_corrupt_state(self):
        import build_weekly_youtube_feedback
        import collect_youtube_48h_performance

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            corrupt_state = tmp / "48h.json"
            corrupt_state.write_text("{broken", encoding="utf-8")
            fixture = tmp / "fixture.json"
            fixture.write_text(json.dumps({"videos": [], "analytics": {}}), encoding="utf-8")
            out_weekly = tmp / "weekly.json"
            out_weekly.write_text(json.dumps({"runtime_weights": {"chip": 1.1}}), encoding="utf-8")

            with self.assertRaises(SystemExit) as cm1:
                collect_youtube_48h_performance.main(
                    ["--fixture", str(fixture), "--output", str(corrupt_state)]
                )
            self.assertNotEqual(cm1.exception.code, 0)
            self.assertEqual(corrupt_state.read_text(encoding="utf-8"), "{broken")

            with self.assertRaises(SystemExit) as cm2:
                collect_youtube_48h_performance.main(
                    ["--fixture", str(tmp / "nonexistent.json"), "--output", str(tmp / "new.json")]
                )
            self.assertNotEqual(cm2.exception.code, 0)
            self.assertFalse((tmp / "new.json").exists())

            with self.assertRaises(SystemExit) as cm3:
                build_weekly_youtube_feedback.main(
                    ["--input", str(corrupt_state), "--output", str(out_weekly)]
                )
            self.assertNotEqual(cm3.exception.code, 0)
            self.assertEqual(
                json.loads(out_weekly.read_text(encoding="utf-8")),
                {"runtime_weights": {"chip": 1.1}},
            )

    def test_setup_youtube_oauth_verifies_expected_channel_before_persisting(self):
        import setup_youtube_oauth

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            client_secret = tmp / "client_secret.json"
            client_secret.write_text("{}", encoding="utf-8")
            token_path = tmp / "token.json"
            fake_creds = MagicMock()
            fake_service = MagicMock()
            fake_service.channels.return_value.list.return_value.execute.return_value = {
                "items": [{"id": "UC_WRONG", "snippet": {"title": "Wrong Channel"}}]
            }

            with patch.dict(os.environ, {"EXPECTED_YOUTUBE_CHANNEL_ID": "UC_RIGHT"}, clear=False), patch.object(
                setup_youtube_oauth, "CLIENT_SECRET_PATH", client_secret
            ), patch.object(
                setup_youtube_oauth, "TOKEN_PATH", token_path
            ), patch.object(
                setup_youtube_oauth, "get_credentials", return_value=fake_creds
            ) as get_creds_mock, patch.object(
                setup_youtube_oauth, "youtube_data_service", return_value=fake_service
            ), patch.object(
                setup_youtube_oauth, "get_youtube_channel_config", return_value={"id": "", "name": ""}
            ), patch.object(
                setup_youtube_oauth, "save_credentials"
            ) as save_mock:
                rc = setup_youtube_oauth.main()

            self.assertEqual(rc, 3)
            get_creds_mock.assert_called_once_with(interactive=True, persist=False)
            save_mock.assert_not_called()

    def test_performance_guards_non_finite_bool_non_string_and_intel_word_boundary(self):
        self.assertIsNone(performance.parse_video_id(123))  # type: ignore[arg-type]
        self.assertIsNone(performance.parse_video_id([]))  # type: ignore[arg-type]
        self.assertEqual(performance.to_int(True), 0)
        self.assertEqual(performance.to_int(float("inf")), 0)
        self.assertEqual(performance.to_int(float("nan")), 0)
        self.assertEqual(performance.to_float(True), 0.0)
        self.assertEqual(performance.to_float("nan"), 0.0)
        self.assertEqual(performance.to_float(float("inf")), 0.0)

        topic = performance.classify_topic("Artificial intelligence AI SDK coding guide")
        self.assertNotIn("chip/pc/semiconductor", topic["topic_categories"])
        self.assertFalse(topic["fits_current_channel_scope"])

        hw_topic = performance.classify_topic("Intel Core Ultra chip benchmark")
        self.assertIn("chip/pc/semiconductor", hw_topic["topic_categories"])
        self.assertTrue(hw_topic["fits_current_channel_scope"])

    def test_youtube_generate_metadata_caps_recursion_and_reserved_name_and_upload_cache_isolation(self):
        from classes.YouTube import YouTube

        yt = YouTube.for_api_upload("acc-1", "Channel", "IT", "Korean")
        yt.subject = "Galaxy S26"
        with patch.object(yt, "generate_response", return_value="가" * 120), patch.object(
            yt, "_clean_metadata_title", side_effect=lambda s: s
        ):
            with self.assertRaisesRegex(RuntimeError, "exceeded 110 characters"):
                yt.generate_metadata()

        yt.metadata = {"title": "CON .news"}
        safe_name = yt._safe_video_filename()
        self.assertFalse(safe_name.upper().startswith("CON ."))
        self.assertTrue(safe_name.upper().startswith("CON_"))

        with self.assertRaisesRegex(RuntimeError, "browser is not initialized"):
            yt.get_channel_id()

        yt.video_path = str(PROJECT_ROOT / "README.md")
        yt.metadata = {"title": "Valid Title", "description": "Valid Desc"}
        with patch(
            "youtube_api.uploader.upload_video",
            return_value={
                "title": "Valid Title",
                "description": "Valid Desc",
                "uploaded_url": "https://youtu.be/live123",
            },
        ), patch.object(yt, "add_video", side_effect=OSError("disk full")):
            ok = yt.upload_video(skip_quality_gate=True)
        self.assertTrue(ok)
        self.assertEqual(yt.uploaded_video_url, "https://youtu.be/live123")

    def test_subtitles_reject_invalid_timestamps_and_close_intermediate_faded_clip(self):
        for bad in ("00:00:1_0,500", "00:99:10,000", "00:10:60,000"):
            with self.assertRaises(ValueError):
                youtube_subtitles.parse_srt_timestamp(bad)

        closed: list[str] = []

        class _FakeClip:
            def __init__(self, name: str):
                self.name = name

            def set_start(self, _):
                return self

            def set_duration(self, _):
                return self

            def set_position(self, _):
                return self

            def crossfadein(self, _):
                return _FakeClip("faded_in")

            def crossfadeout(self, _):
                raise RuntimeError("fadeout boom")

            def close(self):
                closed.append(self.name)

        with tempfile.TemporaryDirectory() as tmpdir:
            srt = Path(tmpdir) / "sub.srt"
            srt.write_text("1\n00:00:00,000 --> 00:00:02,000\n테스트 자막\n", encoding="utf-8")
            with patch("moviepy.editor.ImageClip", side_effect=lambda _arr: _FakeClip("base")):
                with self.assertRaisesRegex(RuntimeError, "fadeout boom"):
                    youtube_subtitles.create_subtitle_clips(str(srt), font_path="")

        self.assertIn("base", closed)
        self.assertIn("faded_in", closed)

    def test_hermes_cli_rejects_option_injection_and_gemini_rejects_empty_key_and_bad_json(self):
        with self.assertRaisesRegex(ValueError, "Invalid Hermes model name"):
            llm_provider._run_hermes_chat("hello", model_name="hermes:--provider=evil")

        with patch.object(llm_provider, "get_hermes_provider", return_value="--evil"):
            with self.assertRaisesRegex(ValueError, "Invalid Hermes provider name"):
                llm_provider._run_hermes_chat("hello", model_name="gpt-5.6-sol")

        with patch.object(gemini_image, "safe_http_request") as req_mock:
            with self.assertRaisesRegex(ValueError, "API key is required"):
                gemini_image.generate_gemini_image_bytes(
                    "prompt",
                    "   ",
                    "https://generativelanguage.googleapis.com/v1beta",
                    "gemini-2.5-flash",
                )
            req_mock.assert_not_called()

        bad_resp = MagicMock()
        bad_resp.status_code = 200
        bad_resp.raise_for_status.return_value = None
        bad_resp.json.side_effect = ValueError("not json")
        with patch.object(gemini_image, "safe_http_request", return_value=bad_resp):
            with self.assertRaisesRegex(RuntimeError, "invalid JSON payload"):
                gemini_image.generate_gemini_image_bytes(
                    "prompt",
                    "fake-key",
                    "https://generativelanguage.googleapis.com/v1beta",
                    "gemini-2.5-flash",
                )

    def test_pinned_https_handler_closes_socket_on_tls_wrap_failure(self):
        fake_sock = MagicMock()
        handler = utils._PinnedUrllibHTTPSHandler("example.com", ("93.184.216.34",))
        handler._context = MagicMock()
        handler._context.wrap_socket.side_effect = ssl.SSLError("tls handshake failed")

        opener = urllib.request.build_opener(handler)
        req = urllib.request.Request("https://example.com/")

        with patch.object(utils, "_connect_pinned_ips", return_value=fake_sock):
            with self.assertRaises(Exception):
                opener.open(req)

        fake_sock.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
