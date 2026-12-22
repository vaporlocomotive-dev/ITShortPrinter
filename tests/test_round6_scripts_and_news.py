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
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
for _path in (str(SRC_DIR), str(SCRIPTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)


def _ensure_module(name: str, attrs: dict | None = None) -> None:
    try:
        mod = importlib.import_module(name)
    except ModuleNotFoundError:
        module = types.ModuleType(name)
        module.__path__ = []
        for key, value in (attrs or {}).items():
            setattr(module, key, value)
        sys.modules.setdefault(name, module)
        mod = sys.modules[name]
    if "." in name:
        parent_name, child_name = name.rsplit(".", 1)
        parent = sys.modules.get(parent_name)
        if parent is not None and not hasattr(parent, child_name):
            setattr(parent, child_name, mod)


_ensure_module("srt_equalizer", {"equalize_srt_file": lambda *args, **kwargs: None})
_ensure_module("termcolor", {"colored": lambda text, *args, **kwargs: text})
_ensure_module("ollama", {"Client": lambda *args, **kwargs: SimpleNamespace()})

try:
    from selenium.webdriver.common.by import By
except ModuleNotFoundError:
    selenium = types.ModuleType("selenium")
    webdriver = types.ModuleType("selenium.webdriver")
    common = types.ModuleType("selenium.webdriver.common")
    action_chains = types.ModuleType("selenium.webdriver.common.action_chains")
    by_mod = types.ModuleType("selenium.webdriver.common.by")
    keys_mod = types.ModuleType("selenium.webdriver.common.keys")
    support = types.ModuleType("selenium.webdriver.support")
    ec = types.ModuleType("selenium.webdriver.support.expected_conditions")
    ui = types.ModuleType("selenium.webdriver.support.ui")

    class _By:
        ID = "id"
        CSS_SELECTOR = "css selector"
        TAG_NAME = "tag name"
        XPATH = "xpath"
        NAME = "name"

    class _ActionChains:
        def __init__(self, *_args, **_kwargs):
            pass

        def move_to_element(self, _element):
            return self

        def perform(self):
            return None

    class _Keys:
        CONTROL = "CONTROL"
        BACKSPACE = "BACKSPACE"
        ESCAPE = "ESCAPE"

    def _presence(_locator):
        return lambda _driver: True

    class _WebDriverWait:
        def __init__(self, *_args, **_kwargs):
            pass

        def until(self, condition):
            return condition

    by_mod.By = _By
    action_chains.ActionChains = _ActionChains
    keys_mod.Keys = _Keys
    ec.presence_of_element_located = _presence
    ec.element_to_be_clickable = _presence
    ui.WebDriverWait = _WebDriverWait
    webdriver.common = common
    webdriver.Firefox = Mock
    common.by = by_mod
    common.action_chains = action_chains
    common.keys = keys_mod
    webdriver.support = support
    support.expected_conditions = ec
    support.ui = ui
    selenium.webdriver = webdriver

    for _name, _module in (
        ("selenium", selenium),
        ("selenium.webdriver", webdriver),
        ("selenium.webdriver.common", common),
        ("selenium.webdriver.common.action_chains", action_chains),
        ("selenium.webdriver.common.by", by_mod),
        ("selenium.webdriver.common.keys", keys_mod),
        ("selenium.webdriver.support", support),
        ("selenium.webdriver.support.expected_conditions", ec),
        ("selenium.webdriver.support.ui", ui),
    ):
        sys.modules.setdefault(_name, _module)
    By = _By


def _load_script_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _seed_archive_article(db_path: Path, article: dict) -> None:
    from news import archive

    archive.init_archive(db_path)
    archive.archive_articles([article], db_path=db_path)


def _archive_status(db_path: Path, article_id: str) -> str | None:
    con = sqlite3.connect(db_path)
    try:
        row = con.execute(
            "SELECT shorts_video_status FROM articles WHERE id = ?",
            (article_id,),
        ).fetchone()
    finally:
        con.close()
    return row[0] if row else None


class YouTubeStudioRound6Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.studio = importlib.import_module("youtube_studio")

    def test_safe_video_filename_avoids_windows_reserved_device_names(self):
        reserved = {"CON", "PRN", "AUX", "NUL", "COM1", "COM9", "LPT1", "LPT9"}
        for title in ("CON", "prn", "AUX", "NUL", "COM1", "LPT9", "con.foo", "CON .foo", "NUL.txt", "COM1.mp4"):
            with self.subTest(title=title):
                filename = self.studio.safe_video_filename(title)
                self.assertTrue(filename.endswith(".mp4"))
                first_part = filename[:-4].split(".", 1)[0].strip(" .").upper()
                self.assertNotIn(first_part, reserved)
        self.assertEqual(
            self.studio.safe_video_filename("스마트TV 데이터도 자연어로 분석한다"),
            "스마트TV 데이터도 자연어로 분석한다.mp4",
        )

    def test_row_title_line_and_published_row_named_draft(self):
        self.assertEqual(self.studio._row_title_line(["0:42", "초안"]), "")
        published_named_draft = SimpleNamespace(
            text="0:42\nDraft\n공개",
            find_elements=lambda *_a, **_kw: [],
        )
        real_btn = self._button("초안 수정")
        real_draft = SimpleNamespace(
            text="0:50\n진짜 초안 제목\n초안",
            find_elements=lambda *_a, **_kw: [real_btn],
        )
        driver = SimpleNamespace(find_elements=lambda *_a, **_kw: [published_named_draft, real_draft])
        with patch.object(self.studio, "WebDriverWait"), patch.object(
            self.studio, "ActionChains"
        ), patch.object(self.studio.time, "sleep"), patch.object(
            self.studio, "click_js"
        ):
            self.assertEqual(self.studio.open_first_draft(driver), "진짜 초안 제목")

    @staticmethod
    def _button(text: str):
        return SimpleNamespace(
            text=text,
            is_displayed=lambda: True,
            get_attribute=lambda _name: None,
        )

    class _ClickDriver:
        def __init__(self, done_buttons, css_buttons):
            self.done_buttons = list(done_buttons)
            self.css_buttons = list(css_buttons)
            self.clicked = []

        def find_elements(self, by, selector):
            if by == By.ID:
                return list(self.done_buttons)
            if by == By.CSS_SELECTOR:
                return list(self.css_buttons)
            return []

        def execute_script(self, script, *args):
            if args and ".click()" in script:
                self.clicked.append(args[0])

    def test_click_publish_or_done_allowed_labels_filters_done_and_css_buttons(self):
        save_done = self._button("Save")
        save_css = self._button("저장")
        driver = self._ClickDriver([save_done], [save_css])
        self.assertFalse(
            self.studio.click_publish_or_done(
                driver,
                "PUBLISH",
                attempts=1,
                allowed_labels=self.studio.PUBLIC_PUBLISH_LABELS,
            )
        )
        self.assertEqual(driver.clicked, [])

        publish_done = self._button("Publish")
        driver2 = self._ClickDriver([publish_done], [save_css])
        self.assertTrue(
            self.studio.click_publish_or_done(
                driver2,
                "PUBLISH",
                attempts=1,
                allowed_labels=self.studio.PUBLIC_PUBLISH_LABELS,
            )
        )
        self.assertEqual(driver2.clicked, [publish_done])

        publish_css = self._button("게시")
        driver3 = self._ClickDriver([], [save_css, publish_css])
        self.assertTrue(
            self.studio.click_publish_or_done(
                driver3,
                "PUBLISH",
                attempts=1,
                allowed_labels=self.studio.PUBLIC_PUBLISH_LABELS,
            )
        )
        self.assertEqual(driver3.clicked, [publish_css])

        driver4 = self._ClickDriver([], [save_css])
        self.assertTrue(
            self.studio.click_publish_or_done(driver4, "SAVE", attempts=1)
        )
        self.assertEqual(driver4.clicked, [save_css])

    class _Row:
        def __init__(self, text: str, buttons: list | None = None, row_selector_calls: list | None = None):
            self.text = text
            self.buttons = list(buttons or [])
            self.row_selector_calls = row_selector_calls if row_selector_calls is not None else []

        def find_elements(self, by, selector):
            self.row_selector_calls.append((by, selector))
            if by == By.CSS_SELECTOR:
                return list(self.buttons)
            return []

    class _OpenDraftDriver:
        def __init__(self, rows, page_buttons=None):
            self.rows = list(rows)
            self.page_buttons = list(page_buttons or [])
            self.driver_css_calls = []
            self.scripts = []

        def find_elements(self, by, selector):
            if by == By.TAG_NAME:
                return list(self.rows)
            if by == By.CSS_SELECTOR:
                self.driver_css_calls.append((by, selector))
                return list(self.page_buttons)
            return []

        def execute_script(self, script, *args):
            self.scripts.append((script, args))

    class _NoopWait:
        def __init__(self, *_args, **_kwargs):
            pass

        def until(self, _condition):
            return True

    class _NoopChains:
        def __init__(self, *_args, **_kwargs):
            pass

        def move_to_element(self, _element):
            return self

        def perform(self):
            return None

    def test_open_first_draft_ignores_published_title_word_and_uses_same_row_button(self):
        published = self._Row("EU AI 규제 초안 발표\n공개\n0:42", [])
        edit_button = SimpleNamespace(text="초안 수정")
        draft = self._Row("진짜 새 제목\n초안\n0:42", [edit_button])
        driver = self._OpenDraftDriver([published, draft])
        with patch.object(self.studio, "WebDriverWait", self._NoopWait), patch.object(
            self.studio, "ActionChains", self._NoopChains
        ), patch.object(self.studio.time, "sleep"), patch.object(
            self.studio, "click_js"
        ) as click_mock:
            title = self.studio.open_first_draft(driver)

        self.assertEqual(title, "진짜 새 제목")
        click_mock.assert_called_once_with(driver, edit_button)
        self.assertEqual(driver.driver_css_calls, [])

    def test_open_first_draft_never_falls_back_to_page_wide_edit_button(self):
        row = self._Row("제목 줄\n초안", [])
        decoy = SimpleNamespace(text="Edit draft")
        driver = self._OpenDraftDriver([row], page_buttons=[decoy])
        with patch.object(self.studio, "WebDriverWait", self._NoopWait), patch.object(
            self.studio, "ActionChains", self._NoopChains
        ), patch.object(self.studio.time, "sleep"), patch.object(
            self.studio, "click_js"
        ) as click_mock:
            with self.assertRaisesRegex(RuntimeError, "No draft edit button found"):
                self.studio.open_first_draft(driver)

        self.assertEqual(driver.driver_css_calls, [])
        click_mock.assert_not_called()

    def test_open_first_draft_keeps_lines_one_title_compatibility(self):
        row = self._Row("초안\n표준 제목\n0:42", [SimpleNamespace(text="Edit draft")])
        driver = self._OpenDraftDriver([row])
        with patch.object(self.studio, "WebDriverWait", self._NoopWait), patch.object(
            self.studio, "ActionChains", self._NoopChains
        ), patch.object(self.studio.time, "sleep"), patch.object(
            self.studio, "click_js"
        ):
            self.assertEqual(self.studio.open_first_draft(driver), "표준 제목")


class PublishDraftPublicRound6Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pub = _load_script_module(
            "publish_draft_public_round6_test",
            SCRIPTS_DIR / "publish_draft_public_shorts.py",
        )

    @staticmethod
    def _reviewed_item(metadata_title: str = "승인 제목", **extra) -> dict:
        item = {
            "metadata": {"title": metadata_title},
            "review_quality_pass": True,
            "structure_quality_pass": True,
            "overall_quality_pass": True,
            "placeholder_visuals_used": False,
        }
        item.update(extra)
        return item

    def test_load_reviewed_draft_titles_approves_only_metadata_title(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            manifest = Path(tmpdir) / "manifest.json"
            manifest.write_text(
                json.dumps(
                    [
                        self._reviewed_item(
                            "승인 제목",
                            article_title="원 기사 제목",
                            title="일반 제목",
                        )
                    ],
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            approved = self.pub.load_reviewed_draft_titles(manifest)
            self.assertEqual(approved, {"승인 제목"})
            for rejected in ("원 기사 제목", "일반 제목"):
                with self.subTest(rejected=rejected):
                    with self.assertRaises(RuntimeError):
                        self.pub.validate_draft_for_public_publish(rejected, approved)

            for bad_item in (
                self._reviewed_item(article_title="원 기사만", metadata={}),
                self._reviewed_item(title="일반 제목만", metadata={}),
            ):
                manifest.write_text(
                    json.dumps([bad_item], ensure_ascii=False),
                    encoding="utf-8",
                )
                with self.assertRaises(RuntimeError):
                    self.pub.load_reviewed_draft_titles(manifest)

    def test_read_opened_draft_title_helper(self):
        class _TitleDriver:
            def __init__(self, textboxes, script_text="", scoped_textboxes=None):
                self.textboxes = textboxes
                self.scoped_textboxes = textboxes if scoped_textboxes is None else scoped_textboxes
                self.script_text = script_text

            def find_elements(self, by, selector):
                if by == By.CSS_SELECTOR and "ytcp-video-title" in selector:
                    return list(self.scoped_textboxes)
                if by == By.ID:
                    return list(self.textboxes)
                return []

            def execute_script(self, _script, _element):
                return self.script_text

        self.assertEqual(
            self.pub.read_opened_draft_title(
                _TitleDriver(
                    [SimpleNamespace(text="잘못된 필드")],
                    scoped_textboxes=[SimpleNamespace(text="  열린   제목  ")],
                )
            ),
            "열린 제목",
        )
        self.assertEqual(
            self.pub.read_opened_draft_title(
                _TitleDriver([SimpleNamespace(text="JS 제목")], scoped_textboxes=[SimpleNamespace(text="")], script_text="")
            ),
            "JS 제목",
        )
        self.assertEqual(
            self.pub.read_opened_draft_title(
                _TitleDriver([SimpleNamespace(text=None)], script_text="JS 제목")
            ),
            "JS 제목",
        )
        self.assertIsNone(self.pub.read_opened_draft_title(_TitleDriver([])))

    def test_main_rejects_mismatched_opened_dialog_title_before_visibility_step(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            manifest = tmp / "manifest.json"
            manifest.write_text(
                json.dumps([self._reviewed_item("승인 제목")], ensure_ascii=False),
                encoding="utf-8",
            )
            fake_driver = Mock()
            fake_driver.title = "Studio"
            fake_yt = SimpleNamespace(browser=fake_driver)
            with patch.dict(
                os.environ,
                {
                    "ALLOW_PUBLIC_UPLOAD": "1",
                    "PUBLISH_REVIEWED_MANIFEST": str(manifest),
                },
                clear=False,
            ), patch.object(self.pub, "SCREEN_DIR", tmp / "screens"), patch.object(
                self.pub, "RESULTS", tmp / "results.json"
            ), patch.object(
                self.pub,
                "get_youtube_channel_config",
                return_value={"id": "UC_TEST", "name": "Test Channel", "slug": "test"},
            ), patch.object(
                self.pub, "YouTube", return_value=fake_yt
            ), patch.object(
                self.pub, "verify_expected_studio_channel"
            ), patch.object(
                self.pub, "open_first_draft", return_value="승인 제목"
            ), patch.object(
                self.pub, "read_opened_draft_title", return_value="다른 미승인 제목"
            ), patch.object(
                self.pub, "go_to_visibility_step"
            ) as visibility_mock, patch.object(
                self.pub.time, "sleep"
            ):
                with self.assertRaises(RuntimeError):
                    self.pub.main()

            visibility_mock.assert_not_called()
            fake_driver.quit.assert_called_once()

    def test_main_requires_nonempty_published_url_and_passes_public_labels(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            manifest = tmp / "manifest.json"
            manifest.write_text(
                json.dumps([self._reviewed_item("승인 제목")], ensure_ascii=False),
                encoding="utf-8",
            )
            fake_driver = Mock()
            fake_driver.title = "Studio"
            fake_yt = SimpleNamespace(browser=fake_driver)
            results = tmp / "results.json"
            with patch.dict(
                os.environ,
                {
                    "ALLOW_PUBLIC_UPLOAD": "1",
                    "PUBLISH_REVIEWED_MANIFEST": str(manifest),
                },
                clear=False,
            ), patch.object(self.pub, "SCREEN_DIR", tmp / "screens"), patch.object(
                self.pub, "RESULTS", results
            ), patch.object(
                self.pub,
                "get_youtube_channel_config",
                return_value={"id": "UC_TEST", "name": "Test Channel", "slug": "test"},
            ), patch.object(
                self.pub, "YouTube", return_value=fake_yt
            ), patch.object(
                self.pub, "verify_expected_studio_channel"
            ), patch.object(
                self.pub, "open_first_draft", return_value="승인 제목"
            ), patch.object(
                self.pub, "read_opened_draft_title", return_value="승인 제목"
            ), patch.object(
                self.pub, "go_to_visibility_step", return_value=True
            ), patch.object(
                self.pub, "capture_video_url", return_value=None
            ), patch.object(
                self.pub, "select_visibility_radio", return_value=True
            ), patch.object(
                self.pub, "click_publish_or_done", return_value=True
            ) as click_mock, patch.object(self.pub.time, "sleep"):
                with self.assertRaisesRegex(RuntimeError, "URL"):
                    self.pub.main()

            self.assertFalse(results.exists())
            self.assertEqual(
                click_mock.call_args.kwargs.get("allowed_labels"),
                self.pub.PUBLIC_PUBLISH_LABELS,
            )
            fake_driver.quit.assert_called_once()

            # Now verify a non-empty final URL is recorded as public.
            with patch.dict(
                os.environ,
                {
                    "ALLOW_PUBLIC_UPLOAD": "1",
                    "PUBLISH_REVIEWED_MANIFEST": str(manifest),
                },
                clear=False,
            ), patch.object(self.pub, "SCREEN_DIR", tmp / "screens_ok"), patch.object(
                self.pub, "RESULTS", results
            ), patch.object(
                self.pub,
                "get_youtube_channel_config",
                return_value={"id": "UC_TEST", "name": "Test Channel", "slug": "test"},
            ), patch.object(
                self.pub, "YouTube", return_value=SimpleNamespace(browser=Mock())
            ), patch.object(
                self.pub, "verify_expected_studio_channel"
            ), patch.object(
                self.pub, "open_first_draft", side_effect=["승인 제목", None]
            ), patch.object(
                self.pub, "read_opened_draft_title", return_value="승인 제목"
            ), patch.object(
                self.pub, "go_to_visibility_step", return_value=True
            ), patch.object(
                self.pub,
                "capture_video_url",
                side_effect=["https://youtube.com/shorts/initial", "https://youtube.com/shorts/published"],
            ), patch.object(
                self.pub, "select_visibility_radio", return_value=True
            ), patch.object(
                self.pub, "click_publish_or_done", return_value=True
            ), patch.object(self.pub.time, "sleep"):
                self.assertEqual(self.pub.main(), 0)
            saved = json.loads(results.read_text(encoding="utf-8"))
            self.assertEqual(saved[0]["visibility"], "public")
            self.assertEqual(saved[0]["url"], "https://youtube.com/shorts/published")


class RankerRound6Tests(unittest.TestCase):
    def test_contains_any_handles_consonant_y_plurals(self):
        from news.ranker import _contains_any

        self.assertTrue(_contains_any("new solid-state batteries arrive", ["battery"]))
        self.assertTrue(_contains_any("chip supplies tighten", ["supply"]))
        self.assertTrue(_contains_any("new display panels", ["display"]))
        self.assertFalse(_contains_any("battery", ["supply"]))

    def test_is_speculative_detects_inflected_rumor_wording(self):
        from news.ranker import is_speculative

        for text in (
            "Samsung leaks Galaxy S26 design",
            "Galaxy S26 rumors spread online",
            "Apple claims new battery breakthrough",
            "Analyst forecasts iPhone 18 demand",
            "Report alleges supplier delay",
            "Samsung suggested a launch delay",
            "Apple is expected to launch a foldable",
        ):
            with self.subTest(text=text):
                self.assertTrue(is_speculative({"title": text}))

    def test_is_speculative_preserves_calendar_may_and_confirmation_rules(self):
        from news.ranker import is_speculative

        self.assertFalse(is_speculative({"title": "Samsung launches Galaxy S26 in May"}))
        self.assertFalse(is_speculative({"title": "Samsung Galaxy S26 launch on May 12"}))
        confirmed = {"title": "Samsung may launch Galaxy S26", "rumor_status": "confirmed"}
        self.assertFalse(is_speculative(confirmed))
        self.assertTrue(is_speculative(confirmed, allow_structured_confirmation=False))
        self.assertTrue(
            is_speculative(
                {"title": "Samsung may launch Galaxy S26", "source_tier": "rumor_leak"}
            )
        )


class NewsPipelineRound6Tests(unittest.TestCase):
    ARTICLE_HTML = """
        <html>
            <head>
                <meta property="og:title" content="Samsung UDC phone launch" />
                <meta property="article:published_time" content="2026-04-21T10:00:00+00:00" />
                <meta property="og:description" content="Samsung unveiled a new UDC concept." />
                <meta property="og:image" content="/images/samsung-udc.jpg" />
            </head>
            <body>
                <article>
                    <p>Samsung unveiled a new under-display camera phone.</p>
                    <p>The launch focuses on display quality and battery life.</p>
                    <p>The product is expected to arrive in consumer devices soon.</p>
                    <p>Executives said the technology is designed for mainstream devices instead of distant concept hardware.</p>
                    <p>The company also highlighted better image processing and improved panel transparency for daily use.</p>
                    <p>Additional detail describes the smartphone display and battery improvements for consumers.</p>
                </article>
            </body>
        </html>
    """

    class _FakeResponse:
        def __init__(self, text: str, url: str):
            self.text = text
            self.url = url
            self.status_code = 200

        def raise_for_status(self):
            return None

    def _build_pipeline(self):
        import news_pipeline

        config = {
            "enabled": True,
            "max_article_age_hours": 9999,
            "max_candidates_per_source": 3,
            "max_selected_articles": 3,
            "use_llm_scoring": False,
            "sources": ["theverge"],
            "priority_keywords": ["samsung", "battery", "launch"],
            "scoring_weights": {
                "public_interest": 0.35,
                "realism": 0.30,
                "llm": 0.25,
                "keyword": 0.10,
            },
        }
        with patch.object(news_pipeline, "get_processed_news_urls", return_value=[]):
            return news_pipeline.NewsPipeline(session=Mock(), config=config), news_pipeline

    def test_fetch_article_rejects_off_domain_redirect_and_allows_same_domain(self):
        pipeline, news_pipeline = self._build_pipeline()
        candidate_url = "https://www.theverge.com/2026/04/21/sample-story"
        for bad_url in (
            "https://evil.example/story",
            "https://www.theverge.com:8443/story",
            "https://u:p@www.theverge.com/story",
        ):
            with self.subTest(bad_url=bad_url):
                off_domain = self._FakeResponse(self.ARTICLE_HTML, bad_url)
                with patch.object(pipeline, "_get", return_value=off_domain), patch.object(
                    news_pipeline, "warning"
                ) as warning_mock:
                    self.assertIsNone(pipeline._fetch_article("theverge", candidate_url))
                warning_mock.assert_called()

        same_domain = self._FakeResponse(self.ARTICLE_HTML, candidate_url)
        with patch.object(pipeline, "_get", return_value=same_domain):
            article = pipeline._fetch_article("theverge", candidate_url)
        self.assertIsNotNone(article)
        self.assertEqual(article.source, "theverge")

    def test_fetch_article_keeps_google_news_technology_exempt_from_redirect_check(self):
        pipeline, news_pipeline = self._build_pipeline()
        url = "https://news.google.com/rss/articles/sample"
        off_domain = self._FakeResponse(self.ARTICLE_HTML, "https://evil.example/story")
        with patch.object(pipeline, "_get", return_value=off_domain), patch.object(
            news_pipeline, "warning"
        ) as warning_mock:
            article = pipeline._fetch_article("google_news_technology", url)
        self.assertIsNotNone(article)
        warning_mock.assert_not_called()


class ArchiveGenerationRound6Tests(unittest.TestCase):
    def _seed_article(self, db_path: Path, article: dict) -> None:
        _seed_archive_article(db_path, article)

    def test_generate_top5_rolls_back_selected_status_on_render_failure(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            db_path = tmp / "data" / "news_archive.sqlite3"
            article = {
                "id": "rt6-top5-1",
                "title": "Samsung Galaxy S26 launch details",
                "url": "https://example.com/top5-story",
                "canonical_url": "https://example.com/top5-story",
                "source_name": "Example",
                "shorts_score": 90,
                "raw_excerpt": "Samsung Galaxy S26 launch details for consumers.",
                "fetched_at": "2026-06-09T00:00:00+00:00",
                "archived_at": "2026-06-09T00:00:00+00:00",
            }
            with patch.dict(os.environ, {"MONEYPRINTER_ROOT": str(tmp)}):
                self._seed_article(db_path, article)
                mod = _load_script_module(
                    "generate_top5_round6_test",
                    SCRIPTS_DIR / "generate_top5_shorts.py",
                )
                articles = []
                for index in range(1, 6):
                    item = dict(article)
                    item["id"] = f"rt6-top5-{index}"
                    item["title"] = f"Samsung Galaxy S26 launch details {index}"
                    item["url"] = f"https://example.com/top5-{index}"
                    item["canonical_url"] = item["url"]
                    articles.append(item)
                fake_yt = SimpleNamespace(
                    generate_video_from_news=Mock(side_effect=RuntimeError("render boom"))
                )
                with patch.object(mod, "OUT_DIR", tmp / "out"), patch.object(
                    mod, "MANIFEST", tmp / "out" / "manifest.json"
                ), patch.object(
                    mod, "UPLOAD_HISTORY", tmp / "history.json"
                ), patch.object(
                    mod, "UPLOAD_HISTORY_LOCK", tmp / "history.lock"
                ), patch.object(
                    mod, "collect_ranked_news", return_value=articles
                ), patch.object(
                    mod,
                    "select_portfolio_articles",
                    side_effect=lambda candidates, count=5: list(candidates)[:count],
                ), patch.object(
                    mod,
                    "YouTube",
                    SimpleNamespace(for_local_generation=Mock(return_value=fake_yt)),
                ), patch.object(
                    mod, "TTS", return_value=object()
                ):
                    with self.assertRaisesRegex(RuntimeError, "render boom"):
                        mod.main()

            self.assertEqual(_archive_status(db_path, "rt6-top5-1"), "needs_review")

    def test_daily2_rolls_back_selected_status_on_render_failure(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            db_path = tmp / "data" / "news_archive.sqlite3"
            article = {
                "id": "rt6-daily-1",
                "title": "Samsung Galaxy S26 launch details",
                "url": "https://example.com/daily-story",
                "canonical_url": "https://example.com/daily-story",
                "source_name": "Example",
                "shorts_score": 90,
                "raw_excerpt": "Samsung Galaxy S26 launch details for consumers.",
                "fetched_at": "2026-06-09T00:00:00+00:00",
                "archived_at": "2026-06-09T00:00:00+00:00",
            }
            with patch.dict(os.environ, {"MONEYPRINTER_ROOT": str(tmp)}):
                self._seed_article(db_path, article)
                mod = _load_script_module(
                    "generate_daily2_round6_rollback_test",
                    SCRIPTS_DIR / "generate_daily2_from_archive.py",
                )
                fake_yt = SimpleNamespace(
                    generate_video_from_news=Mock(side_effect=RuntimeError("render boom"))
                )
                with patch.object(mod, "DB_PATH", db_path), patch.object(
                    mod, "OUT_DIR", tmp / "out"
                ), patch.object(
                    mod, "MANIFEST", tmp / "out" / "manifest.json"
                ), patch.object(
                    mod, "UPLOAD_HISTORY", tmp / "history.json"
                ), patch.object(
                    mod,
                    "YouTube",
                    SimpleNamespace(for_local_generation=Mock(return_value=fake_yt)),
                ), patch.object(
                    mod, "TTS", return_value=object()
                ):
                    with self.assertRaisesRegex(RuntimeError, "render boom"):
                        mod.main()

            self.assertEqual(_archive_status(db_path, "rt6-daily-1"), "needs_review")

    def test_yesterday_today_rolls_back_selected_status_on_render_failure(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            db_path = tmp / "data" / "news_archive.sqlite3"
            kst = timezone(timedelta(hours=9))
            now_kst = datetime.now(kst).isoformat()
            article = {
                "id": "rt6-yt-1",
                "title": "Samsung Galaxy S26 launch details",
                "url": "https://example.com/yt-story",
                "canonical_url": "https://example.com/yt-story",
                "source_name": "Example",
                "shorts_score": 90,
                "raw_excerpt": "Samsung Galaxy S26 launch details for consumers.",
                "published_at": now_kst,
                "fetched_at": now_kst,
                "archived_at": now_kst,
            }
            with patch.dict(os.environ, {"MONEYPRINTER_ROOT": str(tmp)}):
                self._seed_article(db_path, article)
                mod = _load_script_module(
                    "generate_yesterday_round6_rollback_test",
                    SCRIPTS_DIR / "generate_yesterday_today_top5_from_archive.py",
                )
                fake_yt = SimpleNamespace(
                    generate_video_from_news=Mock(side_effect=RuntimeError("render boom"))
                )
                with patch.object(mod, "DB_PATH", db_path), patch.object(
                    mod, "OUT_DIR", tmp / "out"
                ), patch.object(
                    mod, "RUN_INFO", tmp / "out" / "run_info.json"
                ), patch.object(
                    mod, "MANIFEST", tmp / "out" / "manifest.json"
                ), patch.object(
                    mod, "UPLOAD_HISTORY", tmp / "history.json"
                ), patch.object(
                    mod,
                    "YouTube",
                    SimpleNamespace(for_local_generation=Mock(return_value=fake_yt)),
                ), patch.object(
                    mod, "TTS", return_value=object()
                ):
                    with self.assertRaisesRegex(RuntimeError, "render boom"):
                        mod.main()

            self.assertEqual(_archive_status(db_path, "rt6-yt-1"), "needs_review")

    def test_archive_scripts_do_not_create_dirs_on_import(self):
        with patch("pathlib.Path.mkdir") as mkdir_mock:
            _load_script_module(
                "generate_daily2_round6_import_test",
                SCRIPTS_DIR / "generate_daily2_from_archive.py",
            )
            _load_script_module(
                "generate_yesterday_round6_import_test",
                SCRIPTS_DIR / "generate_yesterday_today_top5_from_archive.py",
            )
        mkdir_mock.assert_not_called()

    def test_daily2_select_uses_duplicate_guard_tracking_stale_nondict_and_semantic(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            db_path = tmp / "data" / "news_archive.sqlite3"
            history_path = tmp / "history.json"
            article = {
                "id": "rt6-daily-dup-1",
                "title": "Brand New Foldable Phone Launches",
                "url": "https://example.com/story",
                "canonical_url": "https://example.com/story",
                "source_name": "Example",
                "shorts_score": 80,
                "raw_excerpt": "Brand new foldable phone launches for consumers.",
                "fetched_at": "2026-06-09T00:00:00+00:00",
                "archived_at": "2026-06-09T00:00:00+00:00",
            }
            self._seed_article(db_path, article)
            mod = _load_script_module(
                "generate_daily2_round6_dup_test",
                SCRIPTS_DIR / "generate_daily2_from_archive.py",
            )
            with patch.object(mod, "DB_PATH", db_path), patch.object(
                mod, "UPLOAD_HISTORY", history_path
            ):
                self.assertEqual(mod._upload_history_lock_path().name, "history.lock")
                history_path.write_text(
                    json.dumps(
                        [
                            {
                                "article_url": "https://example.com/story?utm_source=x",
                                "article_title": "Different Old Title",
                            }
                        ]
                    ),
                    encoding="utf-8",
                )
                self.assertEqual(mod.select_daily_articles(per_day=2), [])

                history_path.write_text(
                    json.dumps(
                        [
                            "junk-entry",
                            {
                                "upload_status": "pending_upload",
                                "reserved_at_unix": 1,
                                "article_url": "https://example.com/story",
                                "article_title": "Old Pending Title",
                            },
                        ]
                    ),
                    encoding="utf-8",
                )
                selected = mod.select_daily_articles(per_day=2)
                self.assertEqual([item["id"] for item in selected], ["rt6-daily-dup-1"])

                history_path.write_text(
                    json.dumps(
                        [
                            {
                                "article_url": "https://example.com/other",
                                "article_title": "Brand New Foldable Phone Launches",
                            }
                        ]
                    ),
                    encoding="utf-8",
                )
                self.assertEqual(mod.select_daily_articles(per_day=2), [])

    def test_yesterday_select_uses_duplicate_guard_tracking_stale_nondict_and_semantic(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            db_path = tmp / "data" / "news_archive.sqlite3"
            history_path = tmp / "history.json"
            kst = timezone(timedelta(hours=9))
            now_kst = datetime.now(kst).isoformat()
            article = {
                "id": "rt6-yt-dup-1",
                "title": "Brand New Foldable Phone Launches",
                "url": "https://example.com/story",
                "canonical_url": "https://example.com/story",
                "source_name": "Example",
                "shorts_score": 80,
                "raw_excerpt": "Brand new foldable phone launches for consumers.",
                "published_at": now_kst,
                "fetched_at": now_kst,
                "archived_at": now_kst,
            }
            self._seed_article(db_path, article)
            mod = _load_script_module(
                "generate_yesterday_round6_dup_test",
                SCRIPTS_DIR / "generate_yesterday_today_top5_from_archive.py",
            )
            with patch.object(mod, "DB_PATH", db_path), patch.object(
                mod, "UPLOAD_HISTORY", history_path
            ), patch.object(mod, "OUT_DIR", tmp / "out"), patch.object(
                mod, "RUN_INFO", tmp / "out" / "run_info.json"
            ):
                self.assertEqual(mod._upload_history_lock_path().name, "history.lock")
                history_path.write_text(
                    json.dumps(
                        [
                            {
                                "article_url": "https://example.com/story?utm_source=x",
                                "article_title": "Different Old Title",
                            }
                        ]
                    ),
                    encoding="utf-8",
                )
                self.assertEqual(mod.select_articles(per_day=5), [])

                history_path.write_text(
                    json.dumps(
                        [
                            "junk-entry",
                            {
                                "upload_status": "pending_upload",
                                "reserved_at_unix": 1,
                                "article_url": "https://example.com/story",
                                "article_title": "Old Pending Title",
                            },
                        ]
                    ),
                    encoding="utf-8",
                )
                selected = mod.select_articles(per_day=5)
                self.assertEqual([item["id"] for item in selected], ["rt6-yt-dup-1"])

                history_path.write_text(
                    json.dumps(
                        [
                            {
                                "article_url": "https://example.com/other",
                                "article_title": "Brand New Foldable Phone Launches",
                            }
                        ]
                    ),
                    encoding="utf-8",
                )
                self.assertEqual(mod.select_articles(per_day=5), [])


class UploadPublicRound6Tests(unittest.TestCase):
    def test_import_has_no_side_effects_and_refused_run_creates_no_dirs(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            with patch.dict(os.environ, {"ALLOW_PUBLIC_UPLOAD": ""}, clear=False), patch(
                "pathlib.Path.mkdir"
            ) as mkdir_mock:
                mod = _load_script_module(
                    "upload_top5_public_round6_import_test",
                    SCRIPTS_DIR / "upload_top5_public_shorts.py",
                )
            mkdir_mock.assert_not_called()

            screens = tmp / "screens"
            history_path = tmp / "data" / "upload_history.json"
            with patch.object(mod, "SCREEN_DIR", screens), patch.object(
                mod, "UPLOAD_HISTORY", history_path
            ), patch.dict(os.environ, {"ALLOW_PUBLIC_UPLOAD": ""}, clear=False), patch.object(
                mod, "upload_manifest_with_api"
            ) as upload_mock:
                with self.assertRaises(SystemExit):
                    mod.main()
            upload_mock.assert_not_called()
            self.assertFalse(screens.exists())
            self.assertFalse(history_path.parent.exists())

            with patch.object(mod, "SCREEN_DIR", screens), patch.object(
                mod, "UPLOAD_HISTORY", history_path
            ), patch.dict(os.environ, {"ALLOW_PUBLIC_UPLOAD": "1"}, clear=False), patch.object(
                mod, "upload_manifest_with_api"
            ) as upload_mock:
                self.assertEqual(mod.main(), 0)
            upload_mock.assert_called_once()
            self.assertTrue(screens.exists())
            self.assertTrue(history_path.parent.exists())


if __name__ == "__main__":
    unittest.main()
