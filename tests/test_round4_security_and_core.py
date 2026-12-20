from __future__ import annotations

import codecs
import importlib.util
import io
import sys
import tempfile
import types
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


def _build_zip_bytes(entries: list[tuple[str, bytes]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in entries:
            zf.writestr(zipfile.ZipInfo(name), data)
    return buf.getvalue()


def _load_main_module():
    """Import src/main.py with lightweight stubs for optional GUI/Selenium dependencies."""
    stub_modules: dict[str, types.ModuleType] = {}

    def _add_stub(name: str, attrs: dict | None = None) -> None:
        if name in sys.modules:
            return
        try:
            __import__(name)
            return
        except Exception:
            mod = types.ModuleType(name)
            for key, value in (attrs or {}).items():
                setattr(mod, key, value)
            stub_modules[name] = mod

    class _DummyPrettyTable:
        def __init__(self):
            self.field_names = []
            self.rows = []

        def add_row(self, row):
            self.rows.append(row)

        def __str__(self):
            return ""

    _add_stub("schedule", {"every": Mock(), "run_pending": Mock()})
    _add_stub("termcolor", {"colored": lambda text, *a, **kw: text})
    _add_stub("prettytable", {"PrettyTable": _DummyPrettyTable})
    _add_stub("art", {"print_banner": lambda: None})
    _add_stub("classes", {})
    _add_stub("classes.Tts", {"TTS": object})
    _add_stub("classes.Twitter", {"Twitter": object})
    _add_stub("classes.YouTube", {"YouTube": object})
    _add_stub("classes.Outreach", {"Outreach": object})
    _add_stub("classes.AFM", {"AffiliateMarketing": object})
    _add_stub("llm_provider", {"list_models": Mock(), "select_model": Mock(), "get_active_model": Mock(return_value="")})
    _add_stub("news.collector", {"get_top_news": Mock(return_value=None)})
    _add_stub("post_bridge_integration", {"maybe_crosspost_youtube_short": Mock()})

    with patch.dict(sys.modules, stub_modules):
        spec = importlib.util.spec_from_file_location("_round4_test_main", SRC_DIR / "main.py")
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module


class SafeExtractZipTrailingDotSpaceTests(unittest.TestCase):
    def test_rejects_trailing_dot_and_space_segments_without_extracting(self):
        import utils

        cases = [
            [("sub./track.mp3", b"audio")],
            [("sub /track.mp3", b"audio")],
            [("track.mp3.", b"audio")],
            [("sub/track.mp3", b"clean"), ("sub./track.mp3", b"collision")],
        ]

        for entries in cases:
            with self.subTest(entries=[name for name, _ in entries]):
                raw = _build_zip_bytes(entries)
                with tempfile.TemporaryDirectory() as tmp:
                    dest_dir = Path(tmp) / "out"
                    dest_dir.mkdir()
                    with zipfile.ZipFile(io.BytesIO(raw), "r") as zf:
                        with self.assertRaises(ValueError):
                            utils.safe_extract_zip(zf, dest_dir)
                    self.assertEqual(list(dest_dir.iterdir()), [])


class NewsFetcherSecurityAndEncodingTests(unittest.TestCase):
    def test_parse_rss_filters_unsafe_urls_and_keeps_valid_http_urls(self):
        from news.fetcher import parse_rss

        xml = """<?xml version="1.0" encoding="UTF-8"?>
        <rss><channel><title>Security Feed</title>
          <item>
            <title>JS Link</title>
            <link>javascript:alert(1)</link>
          </item>
          <item>
            <title>File Link</title>
            <link>file:///etc/passwd</link>
          </item>
          <item>
            <title>Data Link</title>
            <link>data:text/html,hi</link>
          </item>
          <item>
            <title>Userinfo Link</title>
            <link>https://user:pass@example.com/a</link>
          </item>
          <item>
            <title>Control Char Link</title>
            <link>https://example.com/bad&#10;line</link>
          </item>
          <item>
            <title>Valid Tech Story</title>
            <link>https://example.com/post</link>
            <description>Legitimate news item.</description>
          </item>
        </channel></rss>
        """

        articles = parse_rss(
            xml,
            source_id="sec_test",
            source_name="Security Test",
            source_tier="tech_secondary",
            base_url="https://example.com/feed.xml",
        )

        self.assertEqual(len(articles), 1)
        self.assertEqual(articles[0]["title"], "Valid Tech Story")
        self.assertEqual(articles[0]["url"], "https://example.com/post")

    def test_parse_rss_preserves_atom_xhtml_nested_title_and_summary(self):
        from news.fetcher import parse_rss

        xml = """<?xml version="1.0" encoding="UTF-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <entry>
            <title type="xhtml">
              <div xmlns="http://www.w3.org/1999/xhtml">Next-Gen <b>AI Chip</b> Launch</div>
            </title>
            <link rel="alternate" href="https://example.com/ai-chip" />
            <summary type="xhtml">
              <div xmlns="http://www.w3.org/1999/xhtml"><p>Faster <em>inference</em> at lower power.</p></div>
            </summary>
            <published>2026-06-15T09:00:00Z</published>
          </entry>
        </feed>
        """

        articles = parse_rss(
            xml,
            source_id="atom_xhtml",
            source_name="Atom XHTML",
            source_tier="official_primary",
        )

        self.assertEqual(len(articles), 1)
        self.assertEqual(articles[0]["title"], "Next-Gen AI Chip Launch")
        self.assertEqual(articles[0]["raw_excerpt"], "Faster inference at lower power.")
        self.assertEqual(articles[0]["url"], "https://example.com/ai-chip")

    def test_fetch_rss_decodes_euc_kr_xml_bytes_losslessly(self):
        from news import fetcher

        korean_title = "삼성전자 차세대 인공지능 반도체 공개"
        xml_str = (
            '<?xml version="1.0" encoding="euc-kr"?>'
            "<rss><channel><title>Korean Feed</title>"
            f"<item><title>{korean_title}</title>"
            "<link>https://example.kr/news/1</link>"
            "<description>국내 기술 뉴스 본문입니다.</description></item>"
            "</channel></rss>"
        )
        raw_euc_kr = xml_str.encode("euc-kr")

        with (
            patch.object(fetcher, "safe_urlopen_read", return_value=(raw_euc_kr, "https://example.kr/rss")),
            patch.object(fetcher.time, "sleep") as sleep_mock,
        ):
            articles = fetcher.fetch_rss(
                "https://example.kr/rss",
                source_id="kr_feed",
                source_name="Korean Feed",
                source_tier="tech_secondary",
            )

        sleep_mock.assert_called_once_with(1)
        self.assertEqual(len(articles), 1)
        self.assertEqual(articles[0]["title"], korean_title)
        self.assertEqual(articles[0]["raw_excerpt"], "국내 기술 뉴스 본문입니다.")

    def test_fetch_rss_handles_unknown_encoding_and_utf8_bom(self):
        from news import fetcher

        utf8_bom_bytes = codecs.BOM_UTF8 + (
            '<?xml version="1.0" encoding="UTF-8"?>'
            "<rss><channel>"
            "<item><title>BOM 포함 제목</title>"
            "<link>https://example.com/bom</link></item>"
            "</channel></rss>"
        ).encode("utf-8")

        for declared_codec in ("not-a-real-codec-999", "idna", "undefined"):
            with self.subTest(declared_codec=declared_codec):
                fallback_bytes = (
                    f'<?xml version="1.0" encoding="{declared_codec}"?>'
                    "<rss><channel>"
                    "<item><title>Fallback UTF-8 제목</title>"
                    "<link>https://example.com/fallback</link></item>"
                    "</channel></rss>"
                ).encode("utf-8")
                with (
                    patch.object(fetcher, "safe_urlopen_read", return_value=(fallback_bytes, "https://example.com/rss")),
                    patch.object(fetcher.time, "sleep"),
                ):
                    fallback_articles = fetcher.fetch_rss(
                        "https://example.com/rss",
                        source_id="unknown_enc",
                        source_name="Unknown Enc",
                        source_tier="tech_secondary",
                    )

                self.assertEqual(len(fallback_articles), 1)
                self.assertEqual(fallback_articles[0]["title"], "Fallback UTF-8 제목")

        with (
            patch.object(fetcher, "safe_urlopen_read", return_value=(utf8_bom_bytes, "https://example.com/rss")),
            patch.object(fetcher.time, "sleep"),
        ):
            bom_articles = fetcher.fetch_rss(
                "https://example.com/rss",
                source_id="utf8_bom",
                source_name="UTF8 BOM",
                source_tier="tech_secondary",
            )

        self.assertEqual(len(bom_articles), 1)
        self.assertEqual(bom_articles[0]["title"], "BOM 포함 제목")


class MainBrowserLifecycleCleanupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.main_mod = _load_main_module()

    def test_twitter_menu_calls_quit_on_normal_exit_option_4(self):
        main_mod = self.main_mod
        twitter_instance = Mock()
        twitter_cls = Mock(return_value=twitter_instance)
        account = {
            "id": "tw-1",
            "nickname": "techbot",
            "firefox_profile": "/tmp/profile",
            "topic": "AI",
        }

        with (
            patch.object(main_mod, "prompt_numbered_option", side_effect=[2, 4]),
            patch.object(main_mod, "get_accounts", return_value=[account]),
            patch.object(main_mod, "question", return_value="1"),
            patch.object(main_mod, "Twitter", twitter_cls),
            patch.object(main_mod, "get_verbose", return_value=False),
            patch.object(main_mod, "info"),
            patch("builtins.print"),
        ):
            main_mod.main()

        twitter_cls.assert_called_once_with("tw-1", "techbot", "/tmp/profile", "AI")
        twitter_instance.quit.assert_called_once()

    def test_twitter_menu_calls_quit_on_exception(self):
        main_mod = self.main_mod
        twitter_instance = Mock()
        twitter_instance.post.side_effect = RuntimeError("post failed")
        twitter_cls = Mock(return_value=twitter_instance)
        account = {
            "id": "tw-1",
            "nickname": "techbot",
            "firefox_profile": "/tmp/profile",
            "topic": "AI",
        }

        with (
            patch.object(main_mod, "prompt_numbered_option", side_effect=[2, 1]),
            patch.object(main_mod, "get_accounts", return_value=[account]),
            patch.object(main_mod, "question", return_value="1"),
            patch.object(main_mod, "Twitter", twitter_cls),
            patch.object(main_mod, "info"),
            patch("builtins.print"),
        ):
            with self.assertRaisesRegex(RuntimeError, "post failed"):
                main_mod.main()

        twitter_instance.quit.assert_called_once()

    def test_afm_empty_cache_calls_quit_when_generate_pitch_raises(self):
        main_mod = self.main_mod
        afm_instance = Mock()
        afm_instance.generate_pitch.side_effect = RuntimeError("pitch failed")
        afm_cls = Mock(return_value=afm_instance)
        account = {
            "id": "tw-uuid-1",
            "nickname": "techbot",
            "firefox_profile": "/tmp/profile",
            "topic": "Gadgets",
        }

        with (
            patch.object(main_mod, "prompt_numbered_option", return_value=3),
            patch.object(main_mod, "get_products", return_value=[]),
            patch.object(
                main_mod,
                "question",
                side_effect=["yes", "https://example.com/product", "tw-uuid-1"],
            ),
            patch.object(main_mod, "get_accounts", return_value=[account]),
            patch.object(main_mod, "add_product"),
            patch.object(main_mod, "AffiliateMarketing", afm_cls),
            patch.object(main_mod, "info"),
            patch.object(main_mod, "warning"),
        ):
            with self.assertRaisesRegex(RuntimeError, "pitch failed"):
                main_mod.main()

        afm_instance.quit.assert_called_once()
        afm_instance.share_pitch.assert_not_called()

    def test_afm_existing_product_calls_quit_when_generate_pitch_raises(self):
        main_mod = self.main_mod
        afm_instance = Mock()
        afm_instance.generate_pitch.side_effect = RuntimeError("pitch failed existing")
        afm_cls = Mock(return_value=afm_instance)
        account = {
            "id": "tw-uuid-2",
            "nickname": "techbot2",
            "firefox_profile": "/tmp/profile2",
            "topic": "Hardware",
        }
        product = {
            "id": "prod-1",
            "affiliate_link": "https://example.com/existing-product",
            "twitter_uuid": "tw-uuid-2",
        }

        with (
            patch.object(main_mod, "prompt_numbered_option", return_value=3),
            patch.object(main_mod, "get_products", return_value=[product]),
            patch.object(main_mod, "question", return_value="1"),
            patch.object(main_mod, "get_accounts", return_value=[account]),
            patch.object(main_mod, "AffiliateMarketing", afm_cls),
            patch.object(main_mod, "info"),
            patch("builtins.print"),
        ):
            with self.assertRaisesRegex(RuntimeError, "pitch failed existing"):
                main_mod.main()

        afm_instance.quit.assert_called_once()
        afm_instance.share_pitch.assert_not_called()


class YouTubeUploaderMediaStreamCloseTests(unittest.TestCase):
    def _run_upload_with_fakes(self, *, execute_error: Exception | None = None, close_error: Exception | None = None):
        from youtube_api import uploader

        stream = Mock()
        if close_error is not None:
            stream.close.side_effect = close_error

        class FakeMediaFileUpload:
            def __init__(self, filename, mimetype, resumable):
                self.filename = filename
                self.mimetype = mimetype
                self.resumable = resumable

            def stream(self):
                return stream

        class FakeRequest:
            def execute(self):
                if execute_error is not None:
                    raise execute_error
                return {"id": "vid789"}

        class FakeVideos:
            def insert(self, **_kwargs):
                return FakeRequest()

        class FakeYouTube:
            def videos(self):
                return FakeVideos()

        fake_googleapiclient = types.ModuleType("googleapiclient")
        fake_http = types.ModuleType("googleapiclient.http")
        fake_http.MediaFileUpload = FakeMediaFileUpload

        with tempfile.NamedTemporaryFile(suffix=".mp4") as tmp:
            with patch.dict(
                sys.modules,
                {
                    "googleapiclient": fake_googleapiclient,
                    "googleapiclient.http": fake_http,
                },
            ):
                result = uploader.upload_video(
                    tmp.name,
                    title="스트림 닫기 테스트",
                    description="desc",
                    visibility="unlisted",
                    youtube_service=FakeYouTube(),
                )
        return result, stream

    def test_upload_video_closes_media_stream_on_success(self):
        result, stream = self._run_upload_with_fakes()
        self.assertEqual(result["video_id"], "vid789")
        stream.close.assert_called_once()

    def test_upload_video_closes_media_stream_on_failure_and_preserves_upload_error(self):
        with self.assertRaisesRegex(RuntimeError, "network failure"):
            self._run_upload_with_fakes(execute_error=RuntimeError("network failure"))

        from youtube_api import uploader

        stream = Mock()
        stream.close.side_effect = OSError("close failed")

        class FakeMediaFileUpload:
            def __init__(self, filename, mimetype, resumable):
                pass

            def stream(self):
                return stream

        class FakeRequest:
            def execute(self):
                raise RuntimeError("upload boom")

        class FakeVideos:
            def insert(self, **_kwargs):
                return FakeRequest()

        class FakeYouTube:
            def videos(self):
                return FakeVideos()

        fake_googleapiclient = types.ModuleType("googleapiclient")
        fake_http = types.ModuleType("googleapiclient.http")
        fake_http.MediaFileUpload = FakeMediaFileUpload

        with tempfile.NamedTemporaryFile(suffix=".mp4") as tmp:
            with patch.dict(
                sys.modules,
                {
                    "googleapiclient": fake_googleapiclient,
                    "googleapiclient.http": fake_http,
                },
            ):
                with self.assertRaisesRegex(RuntimeError, "upload boom"):
                    uploader.upload_video(
                        tmp.name,
                        title="스트림 에러 테스트",
                        visibility="unlisted",
                        youtube_service=FakeYouTube(),
                    )

        stream.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
