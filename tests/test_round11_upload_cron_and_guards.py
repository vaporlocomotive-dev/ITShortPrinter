import json
import os
import sys
import tempfile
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

import youtube_api_batch_upload  # noqa: E402
from news import duplicate_guard  # noqa: E402
from youtube_api import uploader  # noqa: E402


class Round11UploadCronAndGuardsTests(unittest.TestCase):
    def test_uploader_authorized_channel_ids_handles_malformed_responses(self):
        for payload in (None, [], {"items": None}, {"items": ["bad", {"id": "  UC123  "}]}):
            svc = MagicMock()
            svc.channels.return_value.list.return_value.execute.return_value = payload
            result = uploader._authorized_channel_ids(svc)
            if payload == {"items": ["bad", {"id": "  UC123  "}]}:
                self.assertEqual(result, {"UC123"})
            else:
                self.assertEqual(result, set())

    def test_uploader_whitespace_channel_id_uses_upload_scopes_and_handles_non_dict_response(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            video = Path(tmpdir) / "clip.mp4"
            video.write_bytes(b"fake-mp4")

            fake_http = types.ModuleType("googleapiclient.http")

            class _FakeMedia:
                def __init__(self, path, mimetype=None, resumable=False):
                    self.path = path

            fake_http.MediaFileUpload = _FakeMedia
            fake_pkg = types.ModuleType("googleapiclient")
            fake_pkg.http = fake_http

            fake_service = MagicMock()
            fake_service.videos.return_value.insert.return_value.execute.return_value = None

            with patch.dict(
                sys.modules,
                {"googleapiclient": fake_pkg, "googleapiclient.http": fake_http},
            ), patch.object(uploader, "get_credentials", return_value="creds") as creds_mock, patch.object(
                uploader, "youtube_data_service", return_value=fake_service
            ):
                with self.assertRaisesRegex(RuntimeError, "did not return a video id"):
                    uploader.upload_video(
                        video_path=str(video),
                        title="Valid Shorts Title",
                        visibility="unlisted",
                        expected_channel_id="   ",
                    )

            creds_mock.assert_called_once_with(scopes=uploader.UPLOAD_SCOPES, interactive=False)

    def test_duplicate_guard_stale_pending_rejects_nan_inf_and_bool(self):
        now = 1_700_000_000.0
        for bad_ts in (float("nan"), float("inf"), float("-inf"), True, False, "nan"):
            self.assertTrue(
                duplicate_guard.is_stale_pending_upload(
                    {"upload_status": "pending_upload", "reserved_at_unix": bad_ts},
                    now=now,
                )
            )
            self.assertTrue(
                duplicate_guard._is_recent_topic_item(
                    {"uploaded_at_unix": bad_ts},
                    now=now,
                )
            )

    def test_duplicate_guard_file_lock_release_permission_error_does_not_mask_result(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            lock_path_1 = Path(tmpdir) / "history1.lock"
            lock_path_2 = Path(tmpdir) / "history2.lock"
            real_unlink = Path.unlink

            def failing_unlink(self, *args, **kwargs):
                if self in (lock_path_1, lock_path_2):
                    raise PermissionError("locked by antivirus")
                return real_unlink(self, *args, **kwargs)

            with patch.object(Path, "unlink", failing_unlink), patch.object(
                duplicate_guard.time, "sleep"
            ):
                with duplicate_guard.file_lock(lock_path_1):
                    outcome = "completed"
                self.assertEqual(outcome, "completed")

                with self.assertRaisesRegex(ValueError, "original failure"):
                    with duplicate_guard.file_lock(lock_path_2):
                        raise ValueError("original failure")

    def test_batch_upload_item_rank_rejects_bool_and_notify_strips_whitespace(self):
        self.assertEqual(youtube_api_batch_upload._item_rank({"rank": True}, 9), 9)
        self.assertEqual(youtube_api_batch_upload._item_rank({"rank": False}, 9), 9)
        self.assertEqual(youtube_api_batch_upload._item_rank({"rank": "3"}, 9), 3)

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
                            "metadata": {"title": "Whitespace Notify Test"},
                            "overall_quality_pass": True,
                        }
                    ]
                ),
                encoding="utf-8",
            )

            with patch.dict(os.environ, {"YOUTUBE_NOTIFY_SUBSCRIBERS": " 1 "}, clear=False), patch.object(
                youtube_api_batch_upload, "UPLOAD_HISTORY", history
            ), patch.object(
                youtube_api_batch_upload, "UPLOAD_HISTORY_LOCK", lock
            ), patch.object(
                youtube_api_batch_upload, "get_youtube_channel_config", return_value={"id": ""}
            ), patch.object(
                youtube_api_batch_upload,
                "upload_video",
                return_value={
                    "title": "Whitespace Notify Test",
                    "description": "",
                    "visibility": "unlisted",
                    "video_id": "vid999",
                    "uploaded_url": "https://youtu.be/vid999",
                },
            ) as upload_mock:
                youtube_api_batch_upload.upload_manifest_with_api(
                    source_manifest=manifest,
                    output_manifest=output,
                    visibility="unlisted",
                    update_history=True,
                    update_archive=False,
                    start_label="START",
                    done_label="DONE",
                )

            self.assertTrue(upload_mock.call_args.kwargs["notify_subscribers"])

    def test_batch_upload_cleanup_error_does_not_mask_upload_error(self):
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
                            "metadata": {"title": "Upload Failure Test"},
                            "overall_quality_pass": True,
                        }
                    ]
                ),
                encoding="utf-8",
            )

            with patch.object(youtube_api_batch_upload, "UPLOAD_HISTORY", history), patch.object(
                youtube_api_batch_upload, "UPLOAD_HISTORY_LOCK", lock
            ), patch.object(
                youtube_api_batch_upload, "get_youtube_channel_config", return_value={"id": ""}
            ), patch.object(
                youtube_api_batch_upload, "upload_video", side_effect=RuntimeError("quota exceeded")
            ), patch.object(
                youtube_api_batch_upload,
                "clear_upload_reservation",
                side_effect=OSError("disk busy"),
            ):
                with self.assertRaisesRegex(RuntimeError, "quota exceeded"):
                    youtube_api_batch_upload.upload_manifest_with_api(
                        source_manifest=manifest,
                        output_manifest=output,
                        visibility="unlisted",
                        update_history=True,
                        update_archive=False,
                        start_label="START",
                        done_label="DONE",
                    )

    def test_verify_recent_public_shorts_distinguishes_private_and_unlisted_korean_labels(self):
        fake_selenium = types.ModuleType("selenium")
        fake_webdriver = types.ModuleType("selenium.webdriver")
        fake_common = types.ModuleType("selenium.webdriver.common")
        fake_by = types.ModuleType("selenium.webdriver.common.by")
        fake_by.By = MagicMock()
        fake_youtube_mod = types.ModuleType("classes.YouTube")
        fake_youtube_mod.YouTube = MagicMock()
        fake_studio_mod = types.ModuleType("youtube_studio")
        fake_studio_mod.studio_channel_url = MagicMock()
        fake_studio_mod.verify_expected_studio_channel = MagicMock()

        sys.modules.pop("verify_recent_public_shorts", None)
        with patch.dict(
            sys.modules,
            {
                "selenium": fake_selenium,
                "selenium.webdriver": fake_webdriver,
                "selenium.webdriver.common": fake_common,
                "selenium.webdriver.common.by": fake_by,
                "classes.YouTube": fake_youtube_mod,
                "youtube_studio": fake_studio_mod,
            },
        ):
            import verify_recent_public_shorts

            self.assertFalse(verify_recent_public_shorts._body_has_public("동영상 상태: 비공개"))
            self.assertFalse(verify_recent_public_shorts._body_has_public("동영상 상태: 일부 공개"))
            self.assertFalse(verify_recent_public_shorts._body_has_public("동영상 상태: 일부공개"))
            self.assertTrue(verify_recent_public_shorts._body_has_public("동영상 상태: 공개"))
            self.assertTrue(verify_recent_public_shorts._body_has_public("Visibility: Public"))
            self.assertFalse(verify_recent_public_shorts._body_has_public("Visibility: Unlisted"))

            with tempfile.TemporaryDirectory() as tmpdir:
                out_dir = Path(tmpdir)
                (out_dir / "publish_manifest_public.json").write_bytes(b"\xff\xfe\x00invalid")
                (out_dir / "upload_manifest_public.json").write_text(
                    json.dumps([{"uploaded_url": "https://youtu.be/ok123"}]),
                    encoding="utf-8",
                )
                with patch.object(verify_recent_public_shorts, "OUT", out_dir):
                    self.assertEqual(
                        verify_recent_public_shorts._load_expected_urls(),
                        ["https://youtu.be/ok123"],
                    )
        sys.modules.pop("verify_recent_public_shorts", None)

    def test_cron_validates_required_account_fields_and_non_dict_metadata(self):
        fake_modules = {
            "kittentts": types.SimpleNamespace(KittenTTS=object),
            "ollama": types.SimpleNamespace(Client=object),
            "llm_provider": types.SimpleNamespace(select_model=lambda m: None),
            "classes.Tts": types.SimpleNamespace(TTS=MagicMock()),
            "classes.Twitter": types.SimpleNamespace(Twitter=MagicMock()),
            "classes.YouTube": types.SimpleNamespace(YouTube=MagicMock()),
        }
        sys.modules.pop("cron", None)
        with patch.dict(sys.modules, fake_modules):
            import cron

            with patch.object(cron, "get_accounts", return_value=[{"id": "tw-1", "nickname": "Bot"}]), patch.object(
                cron, "get_verbose", return_value=False
            ), patch.object(sys, "argv", ["cron.py", "twitter", "tw-1", "model-x"]):
                with self.assertRaises(SystemExit) as cm:
                    cron.main()
                self.assertEqual(cm.exception.code, 1)

            yt_instance = MagicMock()
            yt_instance.upload_video.return_value = True
            yt_instance.video_path = "/tmp/v.mp4"
            yt_instance.metadata = None
            with patch.object(
                cron,
                "get_accounts",
                return_value=[
                    {"id": "yt-1", "nickname": "Ch", "niche": "tech", "language": "Korean"}
                ],
            ), patch.object(cron, "get_verbose", return_value=False), patch.object(
                cron.YouTube, "for_api_upload", return_value=yt_instance
            ), patch.object(
                cron, "maybe_crosspost_youtube_short"
            ) as crosspost_mock, patch.object(
                sys, "argv", ["cron.py", "youtube", "yt-1", "model-x"]
            ):
                cron.main()
            crosspost_mock.assert_called_once_with(
                video_path="/tmp/v.mp4",
                title="",
                interactive=False,
            )
        sys.modules.pop("cron", None)


if __name__ == "__main__":
    unittest.main()
