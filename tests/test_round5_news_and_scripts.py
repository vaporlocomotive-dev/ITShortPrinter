from __future__ import annotations

import importlib
import importlib.util
import io
import json
import os
import sqlite3
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
for _path in (str(SRC_DIR), str(SCRIPTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)


def _ensure_stub(module_name: str, attrs: dict | None = None) -> None:
    try:
        importlib.import_module(module_name)
    except ModuleNotFoundError:
        stub = types.ModuleType(module_name)
        for key, value in (attrs or {}).items():
            setattr(stub, key, value)
        sys.modules.setdefault(module_name, stub)


class _FakeBy:
    CSS_SELECTOR = "css selector"
    ID = "id"
    NAME = "name"
    TAG_NAME = "tag name"
    XPATH = "xpath"


class _FakeKeys:
    BACKSPACE = "BACKSPACE"
    CONTROL = "CONTROL"
    ESCAPE = "ESCAPE"


_ensure_stub("selenium", {})
_ensure_stub("selenium.webdriver", {"Firefox": Mock})
_ensure_stub("selenium.webdriver.common", {})
_ensure_stub("selenium.webdriver.common.by", {"By": _FakeBy})
_ensure_stub("selenium.webdriver.common.keys", {"Keys": _FakeKeys})
_ensure_stub("selenium.webdriver.common.action_chains", {"ActionChains": Mock})
_ensure_stub("selenium.webdriver.support", {})
_ensure_stub("selenium.webdriver.support.ui", {"WebDriverWait": Mock})
_ensure_stub(
    "selenium.webdriver.support.expected_conditions",
    {
        "element_to_be_clickable": lambda *a, **kw: None,
        "presence_of_element_located": lambda *a, **kw: None,
    },
)
if not hasattr(sys.modules["selenium"], "webdriver"):
    sys.modules["selenium"].webdriver = sys.modules["selenium.webdriver"]


def _load_script_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class RankerRound5Tests(unittest.TestCase):
    def test_word_boundaries_prevent_substring_false_positives(self):
        from news.ranker import (
            _contains_any,
            classify_event,
            extract_brands,
            score_article,
        )

        self.assertFalse(_contains_any("apple launches new iphone", ["app"]))
        self.assertTrue(_contains_any("apple launches standalone app", ["app"]))
        self.assertFalse(_contains_any("report: samsung launch", ["repo"]))
        self.assertTrue(_contains_any("git repo launch", ["repo"]))
        self.assertFalse(_contains_any("ideal laptop", ["deal"]))
        self.assertTrue(_contains_any("best deal launch", ["deal"]))
        self.assertFalse(_contains_any("client device", ["cli"]))
        self.assertTrue(_contains_any("terminal cli tool", ["cli"]))
        self.assertFalse(_contains_any("laptop launch", ["top"]))
        self.assertTrue(_contains_any("top 10 ranking", ["top"]))
        self.assertTrue(_contains_any("sk hynix starts hbm4 mass production", ["hbm"]))

        apple = score_article(
            {
                "title": "Apple launches new iPhone 18",
                "raw_excerpt": "Apple unveils its flagship iPhone 18 with OLED display.",
                "source_tier": "news_secondary",
            }
        )
        self.assertEqual(apple["event_type"], "product_launch")
        self.assertEqual(
            classify_event(
                {"source_tier": "news_secondary"},
                "apple launches new iphone 18 with oled display",
            ),
            "product_launch",
        )

        for text in (
            "GPT-5 launches with new features",
            "GPT 5 launches with new features",
            "GPT4o launches with new features",
            "GPT5 launches with new features",
        ):
            with self.subTest(text=text):
                self.assertIn("OpenAI", extract_brands(text))
                scored = score_article(
                    {
                        "title": text,
                        "raw_excerpt": "New model release",
                        "source_tier": "news_secondary",
                    }
                )
                self.assertIn("OpenAI", scored["brands"])

        from news.ranker import extract_technologies, is_channel_scope_excluded

        self.assertIn("wifi", extract_technologies("New router adds 802.11ax and 802.11be support"))
        self.assertTrue(is_channel_scope_excluded("Best credit cards for travel"))
        self.assertTrue(is_channel_scope_excluded("Top restaurants and recipes"))
        self.assertTrue(_contains_any("smartphones and gpus from suppliers", ["smartphone", "gpu", "supplier"]))
        self.assertTrue(_contains_any("semiconductors drive display shipments", ["semiconductor", "display", "shipment"]))

        consumer_office = score_article(
            {
                "title": "MacBook Air with Microsoft Office support launches",
                "raw_excerpt": "New consumer laptop update",
                "source_tier": "news_secondary",
            }
        )
        self.assertEqual(consumer_office["audience_fit"], "consumer")

        enterprise = score_article(
            {
                "title": "레노버, 기업용 ThinkPad AI 노트북 신제품 출시",
                "raw_excerpt": "기업 고객과 업무용 시장을 겨냥한 B2B 제품이다.",
                "source_tier": "news_secondary",
            }
        )
        self.assertEqual(enterprise["audience_fit"], "business_user")


class NewsPipelineCacheRound5Tests(unittest.TestCase):
    def test_failed_collection_preserves_existing_news_cache(self):
        import cache
        import news_pipeline
        from news_pipeline import NewsPipeline

        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(cache, "ROOT_DIR", tmp):
                cache.save_latest_news_candidates([{"title": "Keep existing candidate"}])
                self.assertEqual(
                    cache.get_latest_news_candidates(),
                    [{"title": "Keep existing candidate"}],
                )
                config = {
                    "enabled": True,
                    "max_article_age_hours": 9999,
                    "max_candidates_per_source": 3,
                    "max_selected_articles": 3,
                    "use_llm_scoring": False,
                    "sources": ["theverge"],
                    "priority_keywords": [],
                    "scoring_weights": {},
                }
                pipeline = NewsPipeline(session=Mock(), config=config)
                pipeline.processed_urls = set()
                pipeline.session.get.side_effect = RuntimeError("offline")
                with patch.object(news_pipeline, "warning"), patch.object(
                    news_pipeline, "save_latest_news_candidates"
                ) as save_mock:
                    articles = pipeline.collect_ranked_articles()

                self.assertEqual(articles, [])
                save_mock.assert_not_called()
                self.assertEqual(
                    cache.get_latest_news_candidates(),
                    [{"title": "Keep existing candidate"}],
                )


class DuplicateGuardRound5Tests(unittest.TestCase):
    def test_core_ultra_skus_are_distinct_model_identifiers(self):
        from news.duplicate_guard import _model_identifiers, duplicate_reason

        ids_k = _model_identifiers("Intel Core Ultra 9 285K desktop CPU")
        ids_h = _model_identifiers("Intel Core Ultra 9 285H laptop CPU")
        self.assertIn("coreultra9285k", ids_k)
        self.assertIn("coreultra9285h", ids_h)
        self.assertNotEqual(ids_k, ids_h)

        now = 2_000_000_000.0
        self.assertIsNone(
            duplicate_reason(
                {"article_title": "Intel launches Core Ultra 9 285K desktop CPU"},
                [
                    {
                        "article_title": "Intel launches Core Ultra 9 285H laptop CPU",
                        "uploaded_at_unix": now - 60,
                    }
                ],
                now=now,
            )
        )
        from news.duplicate_guard import _model_identifiers
        self.assertEqual(_model_identifiers("Intel Core Ultra 200S desktop"), {"coreultra200s"})
        self.assertEqual(_model_identifiers("Intel Core Ultra 200V laptop"), {"coreultra200v"})
        self.assertEqual(_model_identifiers("Intel Core Ultra 9 2025 refresh"), {"coreultra9"})


class ArchiveRound5Tests(unittest.TestCase):
    def test_moneyprinter_root_overrides_default_archive_db_path(self):
        from news import archive

        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {"MONEYPRINTER_ROOT": tmp}):
                path = archive.init_archive()
            self.assertEqual(
                path,
                Path(tmp).resolve() / "data" / "news_archive.sqlite3",
            )
            self.assertTrue(path.exists())

    def test_partial_legacy_schema_migrates_all_columns(self):
        from news.archive import archive_articles, existing_article_keys, init_archive

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "legacy.sqlite3"
            con = sqlite3.connect(db_path)
            try:
                con.execute(
                    """
                    CREATE TABLE articles (
                        id TEXT PRIMARY KEY,
                        canonical_url TEXT,
                        title TEXT NOT NULL,
                        published_at TEXT,
                        archived_at TEXT NOT NULL,
                        shorts_score INTEGER
                    )
                    """
                )
                con.execute(
                    "INSERT INTO articles (id, canonical_url, title, published_at, archived_at, shorts_score) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (
                        "legacy-1",
                        "https://example.com/legacy",
                        "Legacy phone launch",
                        "2026-05-05T00:00:00+00:00",
                        "2026-05-05T00:00:00+00:00",
                        75,
                    ),
                )
                con.commit()
            finally:
                con.close()

            init_archive(db_path)
            keys = existing_article_keys(db_path)
            self.assertIn("legacy-1", keys["ids"])
            self.assertIn("https://example.com/legacy", keys["urls"])

            archived = archive_articles(
                [
                    {
                        "id": "new-1",
                        "title": "New phone launch",
                        "url": "https://example.com/new",
                        "canonical_url": "https://example.com/new",
                        "shorts_score": 85,
                    }
                ],
                db_path=db_path,
            )
            self.assertEqual(archived, 1)
            con = sqlite3.connect(db_path)
            try:
                columns = {row[1] for row in con.execute("PRAGMA table_info(articles)")}
                count = con.execute("SELECT COUNT(*) FROM articles").fetchone()[0]
            finally:
                con.close()
            self.assertTrue(
                {"url", "payload_json", "fetched_at", "shorts_video_status"}.issubset(columns)
            )
            self.assertEqual(count, 2)

    def test_upsert_preserves_lifecycle_fields_in_payload_json(self):
        from news.archive import archive_articles, mark_shorts_status

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "archive.sqlite3"
            article = {
                "id": "lifecycle-1",
                "title": "Device launch story",
                "url": "https://example.com/life",
                "canonical_url": "https://example.com/life",
                "raw_excerpt": "A new consumer device launch.",
                "shorts_score": 80,
            }
            archive_articles([article], db_path=db_path)
            self.assertEqual(
                mark_shorts_status(article, "selected", rank=2, db_path=db_path), 1
            )
            archive_articles(
                [
                    {
                        "id": "dup-batch-1",
                        "title": "Batch dup story",
                        "url": "https://example.com/dup",
                        "shorts_video_status": "uploaded",
                        "shorts_rank": 3,
                    },
                    {
                        "id": "dup-batch-1",
                        "title": "Batch dup story refreshed",
                        "url": "https://example.com/dup",
                    },
                ],
                db_path=db_path,
            )
            con = sqlite3.connect(db_path)
            try:
                dup_payload = json.loads(
                    con.execute(
                        "SELECT payload_json FROM articles WHERE id = ?", ("dup-batch-1",)
                    ).fetchone()[0]
                )
            finally:
                con.close()
            self.assertEqual(dup_payload["shorts_video_status"], "uploaded")
            self.assertEqual(dup_payload["shorts_rank"], 3)
            self.assertEqual(
                mark_shorts_status(
                    article,
                    "generated",
                    rank=2,
                    video_path="/tmp/lifecycle.mp4",
                    db_path=db_path,
                ),
                1,
            )
            self.assertEqual(
                mark_shorts_status(
                    article,
                    "uploaded",
                    rank=2,
                    video_path="/tmp/lifecycle.mp4",
                    uploaded_url="https://youtu.be/lifecycle",
                    db_path=db_path,
                ),
                1,
            )

            archive_articles(
                [
                    {
                        "id": "lifecycle-1",
                        "title": "Device launch story refreshed",
                        "url": "https://example.com/life",
                        "canonical_url": "https://example.com/life",
                        "shorts_score": 88,
                    }
                ],
                db_path=db_path,
            )

            con = sqlite3.connect(db_path)
            try:
                row = con.execute(
                    "SELECT shorts_video_status, payload_json FROM articles WHERE id = ?",
                    ("lifecycle-1",),
                ).fetchone()
            finally:
                con.close()
            self.assertEqual(row[0], "uploaded")
            payload = json.loads(row[1])
            self.assertEqual(payload["shorts_video_status"], "uploaded")
            self.assertEqual(payload["shorts_rank"], 2)
            self.assertEqual(payload["shorts_video_path"], "/tmp/lifecycle.mp4")
            self.assertEqual(payload["shorts_uploaded_url"], "https://youtu.be/lifecycle")
            self.assertTrue(payload["shorts_selected_at"])
            self.assertTrue(payload["shorts_generated_at"])
            self.assertTrue(payload["shorts_uploaded_at"])

    def test_mark_shorts_status_prefers_matching_id_over_same_title_or_url(self):
        from news.archive import archive_articles, mark_shorts_status

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "archive.sqlite3"
            archive_articles(
                [
                    {
                        "id": "row-a",
                        "title": "Shared device title",
                        "url": "https://example.com/a",
                        "canonical_url": "https://example.com/a",
                    },
                    {
                        "id": "row-b",
                        "title": "Shared device title",
                        "url": "https://example.com/b",
                        "canonical_url": "https://example.com/b",
                    },
                ],
                db_path=db_path,
            )
            updated = mark_shorts_status(
                {
                    "id": "row-a",
                    "title": "Shared device title",
                    "canonical_url": "https://example.com/a",
                },
                "generated",
                rank=1,
                db_path=db_path,
            )
            self.assertEqual(updated, 1)
            con = sqlite3.connect(db_path)
            try:
                statuses = dict(
                    con.execute("SELECT id, shorts_video_status FROM articles").fetchall()
                )
            finally:
                con.close()
            self.assertEqual(statuses["row-a"], "generated")
            self.assertEqual(statuses["row-b"], "not_generated")


class ShortsRound5Tests(unittest.TestCase):
    def test_newline_separated_b2b_script_strips_only_forbidden_line(self):
        from news.shorts import remove_forbidden_choice_questions

        article = {
            "title": "기업용 서버 출시",
            "raw_excerpt": "B2B 기업 고객용 제품",
            "audience_fit": "business_user",
        }
        script = (
            "기업용 서버가 출시됐습니다\n"
            "여러분은 어느 제품을 선택하시겠습니까\n"
            "구독해 주세요"
        )
        cleaned = remove_forbidden_choice_questions(script, article)
        self.assertIn("기업용 서버가 출시됐습니다", cleaned)
        self.assertIn("구독해 주세요", cleaned)
        self.assertNotIn("여러분은", cleaned)
        self.assertNotIn("선택하시겠습니까", cleaned)


class ProjectPathsRound5Tests(unittest.TestCase):
    def test_firefox_profile_uses_env_then_config_then_platform_default(self):
        import config
        import project_paths

        with patch.dict(os.environ, {"YOUTUBE_FIREFOX_PROFILE": "/env/profile"}, clear=True):
            self.assertEqual(project_paths.youtube_firefox_profile(), "/env/profile")

        with patch.dict(os.environ, {}, clear=True), patch.object(
            config, "get_firefox_profile_path", return_value="/configured/profile"
        ):
            self.assertEqual(project_paths.youtube_firefox_profile(), "/configured/profile")

        with patch.dict(os.environ, {}, clear=True), patch.object(
            config, "get_firefox_profile_path", return_value=""
        ), patch.object(project_paths.os, "name", "nt"):
            self.assertEqual(project_paths.youtube_firefox_profile(), "")

        with patch.dict(os.environ, {}, clear=True), patch.object(
            config, "get_firefox_profile_path", return_value=""
        ), patch.object(project_paths.os, "name", "posix"):
            self.assertEqual(
                project_paths.youtube_firefox_profile(),
                "/opt/data/firefox-profiles/youtube",
            )

        with patch.dict(os.environ, {}, clear=True), patch(
            "builtins.__import__", side_effect=ImportError("no config")
        ):
            self.assertEqual(project_paths.youtube_firefox_profile(), "" if os.name == "nt" else "/opt/data/firefox-profiles/youtube")


class UploadTop5ShortsRound5Tests(unittest.TestCase):
    def test_import_has_no_side_effects_and_main_defaults_and_flags(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest = Path(tmp) / "missing_parent" / "manifest.json"
            output = Path(tmp) / "missing_parent" / "upload_manifest.json"
            screen_dir = Path(tmp) / "screens"
            env = {
                "UPLOAD_SOURCE_MANIFEST": str(manifest),
                "UPLOAD_OUTPUT_MANIFEST": str(output),
                "UPLOAD_SCREEN_DIR": str(screen_dir),
            }
            scoped_env = {
                k: v
                for k, v in os.environ.items()
                if not k.startswith(("UPLOAD_", "UPDATE_"))
                and k not in {"START_RANK", "END_RANK"}
            }
            scoped_env.update(env)
            with patch.dict(os.environ, scoped_env, clear=True):
                module = _load_script_module(
                    "upload_top5_shorts_round5_test",
                    SCRIPTS_DIR / "upload_top5_shorts.py",
                )
            self.assertFalse(screen_dir.exists())
            self.assertFalse(manifest.parent.exists())

            with patch.object(module, "SCREEN_DIR", screen_dir), patch.object(
                module, "upload_manifest_with_api", return_value=[]
            ) as upload_mock, patch.dict(os.environ, {}, clear=True):
                module.main()
            self.assertTrue(screen_dir.exists())
            self.assertEqual(upload_mock.call_count, 1)
            kwargs = upload_mock.call_args.kwargs
            self.assertTrue(kwargs["update_history"])
            self.assertTrue(kwargs["update_archive"])
            self.assertEqual(kwargs["visibility"], "unlisted")
            self.assertEqual(kwargs["source_manifest"], manifest)
            self.assertEqual(kwargs["output_manifest"], output)

            for value in ("0", "false", "FALSE", "no", "off"):
                with self.subTest(value=value), patch.object(
                    module, "SCREEN_DIR", screen_dir
                ), patch.object(
                    module, "upload_manifest_with_api", return_value=[]
                ) as upload_mock, patch.dict(
                    os.environ,
                    {
                        "UPDATE_UPLOAD_HISTORY": value,
                        "UPDATE_ARCHIVE_STATUS": value,
                    },
                    clear=True,
                ):
                    module.main()
                    kwargs = upload_mock.call_args.kwargs
                    self.assertFalse(kwargs["update_history"])
                    self.assertFalse(kwargs["update_archive"])

            with patch.object(module, "SCREEN_DIR", screen_dir), patch.object(
                module, "upload_manifest_with_api", return_value=[]
            ) as upload_mock, patch.dict(
                os.environ,
                {
                    "UPDATE_UPLOAD_HISTORY": "on",
                    "UPDATE_ARCHIVE_STATUS": "1",
                },
                clear=True,
            ):
                module.main()
                kwargs = upload_mock.call_args.kwargs
                self.assertTrue(kwargs["update_history"])
                self.assertTrue(kwargs["update_archive"])


class FixRank1MetadataRound5Tests(unittest.TestCase):
    def test_missing_description_does_not_clear_textbox_and_paths_derive_from_manifest_parent(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest_dir = Path(tmp) / "custom_manifest_dir"
            manifest_dir.mkdir()
            manifest = manifest_dir / "manifest.json"
            manifest.write_text(
                json.dumps([{"metadata": {"title": "정상 메타데이터 제목"}}], ensure_ascii=False),
                encoding="utf-8",
            )
            module = _load_script_module(
                "fix_rank1_metadata_round5_test",
                SCRIPTS_DIR / "fix_rank1_metadata.py",
            )
            title_box = Mock()
            desc_box = Mock()
            fake_driver = Mock()
            fake_driver.find_elements.return_value = [title_box, desc_box]
            fake_driver.save_screenshot = Mock()
            fake_youtube = SimpleNamespace(browser=fake_driver)

            class _ImmediateWait:
                def __init__(self, *_args, **_kwargs):
                    pass

                def until(self, condition):
                    return condition(fake_driver)

            with patch.object(
                module,
                "get_youtube_channel_config",
                return_value={"id": "UC_TEST", "name": "Test Channel", "slug": "test"},
            ), patch.object(module, "YouTube", return_value=fake_youtube), patch.object(
                module, "WebDriverWait", _ImmediateWait
            ), patch.object(
                module, "verify_expected_studio_channel"
            ), patch.object(
                module, "set_textbox"
            ) as set_textbox_mock, patch.object(
                module, "click_save", return_value=True
            ), patch.object(
                module.time, "sleep"
            ):
                result = module.main(
                    ["--video-id", "abcDEF12345", "--manifest", str(manifest)]
                )

            self.assertEqual(result, 0)
            set_textbox_mock.assert_called_once_with(title_box, "정상 메타데이터 제목")
            fake_driver.save_screenshot.assert_called_once_with(
                str(manifest_dir / "rank1_metadata_fixed.png")
            )
            out_path = manifest_dir / "fix_rank1_metadata_result.json"
            self.assertTrue(out_path.exists())
            saved = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["title"], "정상 메타데이터 제목")
            self.assertEqual(saved["description"], "")
            self.assertTrue(saved["saved"])
            self.assertEqual(saved["video_id"], "abcDEF12345")

            clean_env = {k: v for k, v in os.environ.items() if k != "VIDEO_ID"}
            with patch.dict(os.environ, clean_env, clear=True):
                with self.assertRaises(ValueError):
                    module.main(["--manifest", str(manifest)])


class AnalyzeYouTubePerformanceRound5Tests(unittest.TestCase):
    def test_cli_rejects_nonpositive_days_and_max_videos(self):
        module = _load_script_module(
            "analyze_youtube_performance_round5_test",
            SCRIPTS_DIR / "analyze_youtube_performance.py",
        )
        self.assertEqual(module._positive_int("7"), 7)
        for args in (
            ["--days", "0"],
            ["--days", "-3"],
            ["--max-videos", "0"],
            ["--max-videos", "-1"],
            ["--days", "not-a-number"],
        ):
            with self.subTest(args=args):
                stderr = io.StringIO()
                with redirect_stderr(stderr), self.assertRaises(SystemExit) as ctx:
                    module.main(args)
                self.assertEqual(ctx.exception.code, 2)

    def test_valid_args_reach_collect_and_write(self):
        module = _load_script_module(
            "analyze_youtube_performance_round5_valid_test",
            SCRIPTS_DIR / "analyze_youtube_performance.py",
        )
        report = {
            "channel": {"id": "UC1", "title": "Channel"},
            "analysis_window": {"start_date": "2026-01-01", "end_date": "2026-01-02", "days": 2},
            "insights": {
                "totals": {"videos_analyzed": 0},
                "top_by_views": [],
                "scope_warnings": [],
            },
        }
        with patch.object(module, "collect_performance_report", return_value=report) as collect_mock, patch.object(
            module, "write_report_files", return_value={"json": "j", "markdown": "m"}
        ) as write_mock:
            code = module.main(["--days", "2", "--max-videos", "5", "--json-only"])
        self.assertEqual(code, 0)
        collect_mock.assert_called_once_with(days=2, max_videos=5)
        write_mock.assert_called_once_with(report)


if __name__ == "__main__":
    unittest.main()
