from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
for _path in (str(SRC_DIR), str(SCRIPTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)


def _ensure_stub(module_name: str, attrs: dict | None = None) -> None:
    try:
        import importlib

        importlib.import_module(module_name)
    except ModuleNotFoundError:
        stub = types.ModuleType(module_name)
        for key, value in (attrs or {}).items():
            setattr(stub, key, value)
        sys.modules.setdefault(module_name, stub)


_ensure_stub("selenium_firefox", {})


def _load_script_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ArchivePayloadRobustnessRound6Tests(unittest.TestCase):
    def test_parse_article_payload_accepts_only_json_objects(self):
        from news.archive import parse_article_payload

        self.assertEqual(parse_article_payload({"id": "a"}), {"id": "a"})
        self.assertEqual(parse_article_payload('{"id": "b"}'), {"id": "b"})
        for malformed in ("[]", "null", "123", '"text"', "{bad", "", None, 42, ["x"]):
            with self.subTest(malformed=malformed):
                self.assertEqual(parse_article_payload(malformed), {})

    def test_run_two_hour_archive_row_tolerates_non_object_payload_json(self):
        job = _load_script_module(
            "run_two_hour_short_job_round6", SCRIPTS_DIR / "run_two_hour_short_job.py"
        )
        row = {
            "id": "row-1",
            "payload_json": "[]",
            "title": "Fallback title",
            "url": "https://example.com/row-1",
            "canonical_url": "https://example.com/row-1",
            "source_id": "src-1",
            "source_name": "Source",
            "shorts_score": 70,
            "event_type": "product_launch",
        }
        article = job._row_to_archive_article(row)
        self.assertEqual(article["id"], "row-1")
        self.assertEqual(article["title"], "Fallback title")
        self.assertEqual(article["url"], "https://example.com/row-1")
        self.assertEqual(article["source_id"], "src-1")

    def test_daily2_and_yesterday_archive_scripts_tolerate_non_object_payload_and_history_rows(self):
        daily2 = _load_script_module(
            "generate_daily2_round6", SCRIPTS_DIR / "generate_daily2_from_archive.py"
        )
        yesterday = _load_script_module(
            "generate_yesterday_round6",
            SCRIPTS_DIR / "generate_yesterday_today_top5_from_archive.py",
        )
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            db_path = tmp_path / "news_archive.sqlite3"
            history_path = tmp_path / "upload_history.json"
            history_path.write_text(
                json.dumps([None, "bad", 42, {"article_title": "Already Uploaded"}]),
                encoding="utf-8",
            )
            con = sqlite3.connect(db_path)
            con.execute(
                """
                CREATE TABLE articles (
                    id TEXT PRIMARY KEY,
                    payload_json TEXT,
                    title TEXT,
                    url TEXT,
                    canonical_url TEXT,
                    source_name TEXT,
                    shorts_score INTEGER,
                    published_at TEXT,
                    fetched_at TEXT,
                    archived_at TEXT,
                    shorts_video_status TEXT
                )
                """
            )
            con.execute(
                "INSERT INTO articles VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    "row-1",
                    "[]",
                    "Fallback daily title",
                    "https://example.com/daily",
                    "https://example.com/daily",
                    "Source",
                    70,
                    "2026-12-22T00:00:00+00:00",
                    "2026-12-22T00:00:00+00:00",
                    "2026-12-22T00:00:00+00:00",
                    "not_generated",
                ),
            )
            con.commit()
            con.close()

            with patch.object(daily2, "DB_PATH", db_path), patch.object(
                daily2, "UPLOAD_HISTORY", history_path
            ):
                selected = daily2.select_daily_articles(per_day=2)
            self.assertEqual(len(selected), 1)
            self.assertEqual(selected[0]["title"], "Fallback daily title")

            with patch.object(yesterday, "DB_PATH", db_path), patch.object(
                yesterday, "UPLOAD_HISTORY", history_path
            ):
                article = yesterday._row_to_article(
                    {
                        "id": "row-1",
                        "payload_json": "null",
                        "title": "Fallback yesterday title",
                        "url": "https://example.com/yesterday",
                        "canonical_url": "https://example.com/yesterday",
                        "source_name": "Source",
                        "shorts_score": 65,
                    },
                    "2026-12-22",
                    1,
                    "published_at_kst",
                )
            self.assertEqual(article["title"], "Fallback yesterday title")
            self.assertEqual(article["url"], "https://example.com/yesterday")

    def test_fix_rank1_metadata_rejects_non_object_manifest_item(self):
        module = _load_script_module(
            "fix_rank1_metadata_round6", SCRIPTS_DIR / "fix_rank1_metadata.py"
        )
        with tempfile.TemporaryDirectory() as tmp:
            manifest = Path(tmp) / "manifest.json"
            manifest.write_text(json.dumps(["not-an-object"]), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "not an object"):
                module.load_safe_metadata(manifest)


class OutputConfigAndFeedbackRobustnessRound6Tests(unittest.TestCase):
    def test_safe_video_filename_sanitizes_trailing_chars_and_reserved_device_names(self):
        from youtube_studio import safe_video_filename

        long_game = safe_video_filename("a" * 89 + "   b")
        stem = long_game.removesuffix(".mp4")
        self.assertEqual(len(stem), 89)
        self.assertFalse(stem.endswith((" ", ".")))

        for reserved in ("CON", "NUL", "aux", "COM1", "LPT1", "CON.txt"):
            with self.subTest(reserved=reserved):
                filename = safe_video_filename(reserved)
                first_part = filename.removesuffix(".mp4").split(".", 1)[0].upper()
                self.assertNotIn(
                    first_part,
                    {"CON", "PRN", "AUX", "NUL", "COM1", "LPT1"},
                )

    def test_feedback_merge_skips_non_object_videos_and_malformed_analytics_mapping(self):
        from youtube_api.feedback import merge_48h_snapshots

        existing = [{"video_id": "keep-1", "status": "captured", "topic_bucket": "general_it"}]
        merged = merge_48h_snapshots(
            existing,
            [None, "bad", {"video_id": "vid-1", "published_at": "not-a-date"}],
            [],  # malformed analytics mapping must not crash
            now="2026-12-22T00:00:00Z",
        )
        self.assertEqual([row["video_id"] for row in merged], ["keep-1"])

    def test_48h_fixture_cli_rejects_non_list_videos_and_non_object_analytics(self):
        module = _load_script_module(
            "collect_48h_round6", SCRIPTS_DIR / "collect_youtube_48h_performance.py"
        )
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            for payload in (
                {"videos": {"not": "a-list"}, "analytics": {}},
                {"videos": [], "analytics": []},
            ):
                fixture = tmp_path / "fixture.json"
                output = tmp_path / "output.json"
                fixture.write_text(json.dumps(payload), encoding="utf-8")
                with self.subTest(payload=payload), self.assertRaises(SystemExit) as ctx:
                    module.main(["--fixture", str(fixture), "--output", str(output)])
                self.assertEqual(ctx.exception.code, 2)

    def test_upload_history_by_video_id_skips_non_object_rows(self):
        from youtube_api.performance import upload_history_by_video_id

        mapped = upload_history_by_video_id(
            [
                None,
                "bad",
                {"uploaded_url": "https://youtu.be/abcDEF12345", "rank": 1},
            ]
        )
        self.assertEqual(list(mapped), ["abcDEF12345"])
        self.assertEqual(mapped["abcDEF12345"]["rank"], 1)


class CacheAndTwitterRobustnessRound6Tests(unittest.TestCase):
    def test_cache_filters_non_object_entries_and_retries_transient_replace_lock(self):
        import cache

        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.object(cache, "ROOT_DIR", tmpdir):
                cache_youtube = Path(cache.get_youtube_cache_path())
                cache_youtube.parent.mkdir(parents=True, exist_ok=True)
                cache_youtube.write_text(
                    json.dumps({"accounts": [None, "bad", {"id": "ok"}]}),
                    encoding="utf-8",
                )
                self.assertEqual(cache.get_accounts("youtube"), [{"id": "ok"}])

                cache_afm = Path(cache.get_afm_cache_path())
                cache_afm.write_text(
                    json.dumps({"products": [None, 12, {"id": "p1"}]}),
                    encoding="utf-8",
                )
                self.assertEqual(cache.get_products(), [{"id": "p1"}])

                news = Path(cache.get_news_cache_path())
                news.write_text(
                    json.dumps(
                        {"processed_urls": [], "latest_candidates": [None, "bad", {"title": "ok"}]}
                    ),
                    encoding="utf-8",
                )
                self.assertEqual(cache.get_latest_news_candidates(), [{"title": "ok"}])

                real_replace = os.replace
                calls: list[int] = []

                def flaky_replace(src, dst):
                    calls.append(1)
                    if len(calls) == 1:
                        raise PermissionError("transient antivirus lock")
                    return real_replace(src, dst)

                with patch("cache.os.replace", side_effect=flaky_replace), patch(
                    "cache.time.sleep"
                ):
                    cache.add_account("youtube", {"id": "new-account"})
                saved = json.loads(cache_youtube.read_text(encoding="utf-8"))
                self.assertEqual(saved["accounts"][-1]["id"], "new-account")
                self.assertEqual(len(calls), 2)
                self.assertEqual(list(cache_youtube.parent.glob("*.tmp")), [])

    def test_twitter_and_youtube_caches_handle_corrupt_and_mixed_account_entries(self):
        from classes import Twitter as twitter_mod
        from classes.YouTube import YouTube
        import cache

        tw = twitter_mod.Twitter.__new__(twitter_mod.Twitter)
        tw.account_uuid = "acc-1"
        with tempfile.TemporaryDirectory() as tmpdir:
            twitter_path = Path(tmpdir) / "twitter.json"
            twitter_path.write_text("{bad json", encoding="utf-8")
            with patch.object(twitter_mod, "get_twitter_cache_path", return_value=str(twitter_path)):
                self.assertEqual(tw.get_posts(), [])

            twitter_path.write_text(
                json.dumps(
                    {
                        "accounts": [
                            None,
                            "bad",
                            {"id": "acc-1", "posts": None},
                        ]
                    }
                ),
                encoding="utf-8",
            )
            with patch.object(twitter_mod, "get_twitter_cache_path", return_value=str(twitter_path)):
                self.assertEqual(tw.get_posts(), [])
                tw.add_post({"content": "새 글", "date": "01/01/2026"})
            saved = json.loads(twitter_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["accounts"][2]["posts"][0]["content"], "새 글")

        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.object(cache, "ROOT_DIR", tmpdir), patch(
                "classes.YouTube.ROOT_DIR", tmpdir
            ):
                youtube_cache = Path(cache.get_youtube_cache_path())
                youtube_cache.parent.mkdir(parents=True, exist_ok=True)
                youtube_cache.write_text("{bad json", encoding="utf-8")
                youtube = YouTube.for_local_generation(niche="IT News", language="Korean")
                youtube._account_uuid = "acc-1"
                self.assertEqual(youtube.get_videos(), [])

                youtube_cache.write_text(
                    json.dumps(
                        {
                            "accounts": [
                                None,
                                "bad",
                                {"id": "acc-1", "videos": [
                                    {"title": "첫 영상"},
                                ]},
                            ]
                        }
                    ),
                    encoding="utf-8",
                )
                youtube.add_video({"title": "둘째 영상"})
                videos = youtube.get_videos()
                self.assertEqual([video["title"] for video in videos], ["첫 영상", "둘째 영상"])

    def test_credentials_and_env_writes_retry_transient_permission_errors(self):
        from youtube_api import auth

        class FakeCreds:
            def to_json(self):
                return '{"token": "updated"}'

        with tempfile.TemporaryDirectory() as tmpdir:
            token_path = Path(tmpdir) / "token.json"
            real_replace = os.replace
            calls: list[int] = []

            def flaky_replace(src, dst):
                calls.append(1)
                if len(calls) == 1:
                    raise PermissionError("token file locked")
                return real_replace(src, dst)

            with patch.object(auth, "TOKEN_PATH", token_path), patch.object(
                auth, "SECRETS_DIR", Path(tmpdir)
            ), patch.object(auth.os, "replace", side_effect=flaky_replace), patch.object(
                auth.time, "sleep"
            ):
                auth.save_credentials(FakeCreds())  # type: ignore[arg-type]
            self.assertTrue(token_path.exists())
            self.assertEqual(token_path.read_text(encoding="utf-8"), '{"token": "updated"}')
            self.assertEqual(len(calls), 2)

        set_env = _load_script_module("set_env_keys_round6", SCRIPTS_DIR / "set_env_keys.py")
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            real_replace = os.replace
            calls = []

            def flaky_env_replace(src, dst):
                calls.append(1)
                if len(calls) == 1:
                    raise PermissionError("env file locked")
                return real_replace(src, dst)

            with patch.object(set_env.os, "replace", side_effect=flaky_env_replace), patch.object(
                set_env.time, "sleep"
            ):
                set_env.write_env_atomic(env_path, "GOOGLE_API_KEY=value\n")
            self.assertEqual(env_path.read_text(encoding="utf-8"), "GOOGLE_API_KEY=value\n")
            self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    unittest.main()
