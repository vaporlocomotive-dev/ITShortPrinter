import json
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
SRC_DIR = PROJECT_ROOT / "src"
for path in (str(SCRIPTS_DIR), str(SRC_DIR)):
    if path not in sys.path:
        sys.path.insert(0, path)

import cache  # noqa: E402
import utils  # noqa: E402


class Round14CacheSsrfAndScriptsTests(unittest.TestCase):
    def test_cache_mutators_refuse_to_wipe_corrupt_json_and_preserve_extra_keys(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.object(cache, "ROOT_DIR", tmpdir):
                yt_path = Path(cache.get_youtube_cache_path())
                yt_path.parent.mkdir(parents=True, exist_ok=True)
                yt_path.write_text("{corrupt", encoding="utf-8")

                with self.assertRaises(json.JSONDecodeError):
                    cache.add_account("youtube", {"id": "a1"})
                self.assertEqual(yt_path.read_text(encoding="utf-8"), "{corrupt")

                yt_path.write_text(
                    json.dumps({"accounts": [{"id": "a1"}], "meta_version": 2}),
                    encoding="utf-8",
                )
                cache.add_account("youtube", {"id": "a2"})
                saved = json.loads(yt_path.read_text(encoding="utf-8"))
                self.assertEqual(saved["meta_version"], 2)
                self.assertEqual([a["id"] for a in saved["accounts"]], ["a1", "a2"])

                cache.remove_account("youtube", "a1")
                saved_after_rm = json.loads(yt_path.read_text(encoding="utf-8"))
                self.assertEqual(saved_after_rm["meta_version"], 2)
                self.assertEqual([a["id"] for a in saved_after_rm["accounts"]], ["a2"])

                news_path = Path(cache.get_news_cache_path())
                news_path.write_text(
                    json.dumps({"processed_urls": ["https://example.com/existing"], "latest_candidates": []}),
                    encoding="utf-8",
                )
                with patch("builtins.open", side_effect=PermissionError("locked")):
                    with self.assertRaises(PermissionError):
                        cache.mark_news_processed("https://example.com/1")
                saved_news = json.loads(news_path.read_text(encoding="utf-8"))
                self.assertEqual(saved_news["processed_urls"], ["https://example.com/existing"])

    def test_safe_http_request_custom_requester_enforces_dns_ssrf_check(self):
        fake_requester = MagicMock()
        fake_addrinfo = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]
        with patch.object(utils.socket, "getaddrinfo", return_value=fake_addrinfo):
            with self.assertRaises(ValueError):
                utils.safe_http_request(
                    "GET",
                    "https://rebind.example.test/data",
                    requester=fake_requester,
                )
        fake_requester.assert_not_called()

    def test_set_env_keys_rejects_nul_and_invalid_keys_and_fsyncs(self):
        import set_env_keys

        with self.assertRaises(ValueError):
            set_env_keys.validate_secret_value("KEY", "abc\x00def")
        with self.assertRaises(ValueError):
            set_env_keys.merge_env_content("", {"BAD=KEY": "val"})
        with self.assertRaises(ValueError):
            set_env_keys.merge_env_content("", {"": "val"})

        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            with patch.object(set_env_keys.os, "fsync") as fsync_mock:
                set_env_keys.write_env_atomic(env_path, "GOOGLE_API_KEY=ok\n")
            fsync_mock.assert_called_once()
            self.assertEqual(env_path.read_text(encoding="utf-8"), "GOOGLE_API_KEY=ok\n")

    def test_check_youtube_api_auth_uses_readonly_scopes(self):
        import check_youtube_api_auth
        from youtube_api.auth import READONLY_SCOPES

        fake_yt = MagicMock()
        fake_yt.channels.return_value.list.return_value.execute.return_value = {"items": []}

        with patch.object(check_youtube_api_auth, "token_status", return_value={}), patch.object(
            check_youtube_api_auth, "get_credentials", return_value="creds"
        ) as get_creds_mock, patch.object(
            check_youtube_api_auth, "youtube_data_service", return_value=fake_yt
        ):
            rc = check_youtube_api_auth.main()

        self.assertEqual(rc, 2)
        get_creds_mock.assert_called_once_with(scopes=READONLY_SCOPES, interactive=False)

    def test_analyze_youtube_performance_rejects_out_of_range_days(self):
        import analyze_youtube_performance

        with self.assertRaises(SystemExit) as cm:
            analyze_youtube_performance.main(["--days", "1000000"])
        self.assertNotEqual(cm.exception.code, 0)


if __name__ == "__main__":
    unittest.main()
