import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import post_bridge_integration  # noqa: E402
from classes.PostBridge import PostBridge, PostBridgeClientError  # noqa: E402


class Round15ProvidersAndWindowsTests(unittest.TestCase):
    def test_post_bridge_rejects_invalid_api_key_clamps_retries_and_closes_json_response(self):
        for bad_key in ("", "   ", "key\r\nX-Injected: 1", None):
            with self.assertRaises(ValueError):
                PostBridge(bad_key)  # type: ignore[arg-type]

        with self.assertRaises(ValueError):
            PostBridge("valid-key", max_retries=True)  # type: ignore[arg-type]

        fake_session = MagicMock()
        fake_resp = MagicMock()
        fake_resp.status_code = 200
        fake_resp.json.return_value = {"data": []}
        fake_resp.iter_content.return_value = [b'{"data": []}']
        fake_session.request.return_value = fake_resp

        client = PostBridge("valid-key", session=fake_session, max_retries=0)
        self.assertEqual(client._max_retries, 1)
        result = client._request_json("GET", "https://api.post-bridge.com/v1/social-accounts")
        self.assertEqual(result, {"data": []})
        self.assertGreaterEqual(fake_resp.close.call_count, 1)

    def test_post_bridge_upload_media_rejects_non_string_upload_url(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            video = Path(tmpdir) / "clip.mp4"
            video.write_bytes(b"mp4")
            client = PostBridge("valid-key", session=MagicMock())
            with patch.object(
                client,
                "_request_json",
                return_value={"media_id": "m1", "upload_url": 12345},
            ):
                with self.assertRaises(PostBridgeClientError):
                    client.upload_media(str(video))

    def test_post_bridge_integration_handles_none_or_dir_video_path_and_string_warnings(self):
        cfg = {
            "enabled": True,
            "api_key": "pb-key",
            "platforms": ["tiktok"],
            "account_ids": [1],
            "auto_crosspost": True,
        }
        with patch.object(post_bridge_integration, "get_post_bridge_config", return_value=cfg):
            self.assertFalse(
                post_bridge_integration.maybe_crosspost_youtube_short(None, "Title", interactive=False)  # type: ignore[arg-type]
            )
            with tempfile.TemporaryDirectory() as tmpdir:
                self.assertFalse(
                    post_bridge_integration.maybe_crosspost_youtube_short(tmpdir, "Title", interactive=False)
                )

    def test_twitter_guards_none_browser_and_leading_space_truncation(self):
        fake_sf = types.ModuleType("selenium_firefox")
        with patch.dict(sys.modules, {"selenium_firefox": fake_sf}):
            from classes import Twitter as twitter_mod

            tw = twitter_mod.Twitter.__new__(twitter_mod.Twitter)
            tw.browser = None
            with self.assertRaisesRegex(RuntimeError, "browser is not initialized"):
                tw.post("hello")

            tw.topic = "tech"
            with patch.object(twitter_mod, "generate_text", return_value=" " + ("a" * 270)), patch.object(
                twitter_mod, "get_twitter_language", return_value="Korean"
            ), patch.object(twitter_mod, "get_verbose", return_value=False):
                generated = tw.generate_post()
            self.assertTrue(generated.endswith("..."))
            self.assertGreater(len(generated), 10)

    def test_afm_share_pitch_requires_generated_pitch_before_launching_twitter(self):
        fake_sf = types.ModuleType("selenium_firefox")
        with patch.dict(sys.modules, {"selenium_firefox": fake_sf}):
            from classes import AFM as afm_mod

            afm = afm_mod.AffiliateMarketing.__new__(afm_mod.AffiliateMarketing)
            afm.browser = None
            with self.assertRaisesRegex(RuntimeError, "browser is not initialized"):
                afm.scrape_product_information()
            with self.assertRaisesRegex(RuntimeError, "No pitch has been generated"):
                afm.share_pitch("twitter")

    def test_windows_two_hour_script_supports_dot_venv_fallback(self):
        script_text = (PROJECT_ROOT / "scripts" / "run_two_hour_short_job_windows.ps1").read_text(
            encoding="utf-8"
        )
        self.assertIn(r".\venv\Scripts\python.exe", script_text)
        self.assertIn(r".\.venv\Scripts\python.exe", script_text)


if __name__ == "__main__":
    unittest.main()
