import json
import sqlite3
import sys
import tempfile
import time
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

from news import archive, collector, fetcher, shorts  # noqa: E402
from news_pipeline import NewsArticle  # noqa: E402


class Round11NewsAndScriptsTests(unittest.TestCase):
    def test_fetcher_unclosed_cdata_is_linear_time(self):
        payload = "<rss><channel>" + ("<![CDATA[x" * 4000) + "</channel></rss>"
        started = time.perf_counter()
        escaped = fetcher._escape_unsupported_xml_entities(payload)
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 1.0)
        self.assertIn("<![CDATA[x", escaped)

    def test_fetcher_does_not_double_unescape_rss_link_query_params(self):
        xml = """<?xml version="1.0" encoding="UTF-8"?>
        <rss version="2.0"><channel>
          <item>
            <title>Test &amp;amp; Demo</title>
            <link>https://example.com/p?id=1&amp;copy=1&amp;reg=us&amp;times=2</link>
            <description>Summary</description>
          </item>
        </channel></rss>"""
        articles = fetcher.parse_rss(
            xml,
            source_id="test",
            source_name="Test",
            source_tier="news_secondary",
        )
        self.assertEqual(len(articles), 1)
        self.assertEqual(
            articles[0]["url"],
            "https://example.com/p?id=1&copy=1&reg=us&times=2",
        )

    def test_collector_maps_source_tier_and_enforces_alert_gate_and_finite_scores(self):
        aggregator_article = NewsArticle(
            source="google_news_technology",
            url="https://news.google.com/articles/123",
            title="Samsung launches Galaxy S26 globally",
            published_at="2026-12-23T00:00:00Z",
            summary="Official launch details",
            content="Official launch details",
            score=85,
        )
        ranked = collector._advanced_article_to_ranked_dict(aggregator_article)
        self.assertEqual(ranked["source_tier"], "search_aggregator")
        self.assertAlmostEqual(ranked["confidence"], 0.55)
        self.assertFalse(ranked["alert_allowed"])

        official_article = NewsArticle(
            source="apple_newsroom",
            url="https://www.apple.com/newsroom/2026/12/m5-macbook/",
            title="Apple unveils new M5 MacBook Pro",
            published_at="2026-12-23T00:00:00Z",
            summary="Official launch details",
            content="Official launch details",
            score=85,
        )
        ranked_official = collector._advanced_article_to_ranked_dict(official_article)
        self.assertEqual(ranked_official["source_tier"], "official_primary")
        self.assertAlmostEqual(ranked_official["confidence"], 0.95)
        self.assertTrue(ranked_official["alert_allowed"])

        inf_ranked = collector._advanced_article_to_ranked_dict(
            {"title": "Infinite Score", "score": float("inf")}
        )
        self.assertEqual(inf_ranked["shorts_score"], 0)

        ordered = collector.rank_product_slot_articles(
            [
                {"title": "A", "shorts_score": "75.5"},
                {"title": "B", "shorts_score": float("nan")},
                {"title": "C", "shorts_score": "invalid"},
            ]
        )
        self.assertEqual(ordered[0]["title"], "A")

    def test_archive_connect_closes_connection_on_pragma_error_and_ignores_duplicate_column(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "test.sqlite3"
            fake_con = MagicMock()
            fake_con.execute.side_effect = sqlite3.OperationalError("database is locked")
            with patch.object(archive.sqlite3, "connect", return_value=fake_con):
                with self.assertRaises(sqlite3.OperationalError):
                    archive._connect(db_path)
            fake_con.close.assert_called_once()

            # Concurrent migration duplicate column simulation
            archive.init_archive(db_path)
            real_connect = archive._connect

            class _DupColProxy:
                def __init__(self, inner):
                    self._inner = inner

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return self._inner.__exit__(*args)

                def execute(self, sql, *args, **kwargs):
                    if sql.strip().upper().startswith("PRAGMA TABLE_INFO"):
                        rows = self._inner.execute(sql, *args, **kwargs).fetchall()
                        # Pretend 'shorts_rank' is missing so ALTER TABLE runs and hits duplicate column
                        fake_cur = MagicMock()
                        fake_cur.fetchall.return_value = [r for r in rows if r[1] != "shorts_rank"]
                        return fake_cur
                    return self._inner.execute(sql, *args, **kwargs)

            with patch.object(archive, "_connect", side_effect=lambda p: _DupColProxy(real_connect(p))):
                returned_path = archive.init_archive(db_path)
            self.assertEqual(returned_path, db_path)

    def test_shorts_format_article_for_prompt_handles_none_and_non_dict_angle(self):
        formatted = shorts.format_article_for_prompt(
            {
                "title": "Test Article",
                "brands": None,
                "technologies": None,
                "shorts_angle": "unexpected-string",
            }
        )
        self.assertIn("Brands: unknown", formatted)
        self.assertIn("Technologies: unknown", formatted)

    def test_make_news_short_load_cached_articles_ignores_extra_keys(self):
        import make_news_short

        with patch.object(
            make_news_short,
            "get_latest_news_candidates",
            return_value=[
                {
                    "title": "Cached News",
                    "url": "https://example.com/cached",
                    "source": "Example",
                    "extra_field_from_archive": "should-be-ignored",
                    "shorts_score": 88,
                }
            ],
        ):
            articles = make_news_short.load_cached_articles()
        self.assertEqual(len(articles), 1)
        self.assertEqual(articles[0].title, "Cached News")

    def test_render_cached_korean_short_rejects_impossible_calendar_dates(self):
        fake_tts = types.ModuleType("classes.Tts")
        fake_tts.TTS = MagicMock()
        fake_yt = types.ModuleType("classes.YouTube")
        fake_yt.YouTube = MagicMock()
        sys.modules.pop("render_cached_korean_short", None)
        with patch.dict(sys.modules, {"classes.Tts": fake_tts, "classes.YouTube": fake_yt}):
            import render_cached_korean_short

            self.assertEqual(render_cached_korean_short.format_korean_date("2026-02-31"), "최근")
            self.assertEqual(render_cached_korean_short.format_korean_date("2026-02-28"), "2026년 2월 28일")
        sys.modules.pop("render_cached_korean_short", None)

    def test_preflight_handles_malformed_config_and_models_gemini_prefix(self):
        import preflight_local

        with tempfile.TemporaryDirectory() as tmpdir:
            bad_cfg = Path(tmpdir) / "config.json"
            bad_cfg.write_text("{invalid json", encoding="utf-8")
            with patch.object(preflight_local, "CONFIG_PATH", str(bad_cfg)):
                self.assertEqual(preflight_local.main(), 1)

            list_cfg = Path(tmpdir) / "list.json"
            list_cfg.write_text("[]", encoding="utf-8")
            with patch.object(preflight_local, "CONFIG_PATH", str(list_cfg)):
                self.assertEqual(preflight_local.main(), 1)

            gemini_cfg = Path(tmpdir) / "gemini.json"
            gemini_cfg.write_text(
                json.dumps({"text_provider": "ollama", "ollama_model": "models/gemini-2.5-flash"}),
                encoding="utf-8",
            )
            with patch.object(preflight_local, "CONFIG_PATH", str(gemini_cfg)), patch.object(
                preflight_local, "load_env_file"
            ), patch.object(
                preflight_local, "get_text_provider", return_value="ollama"
            ), patch.object(
                preflight_local, "get_ollama_model", return_value="models/gemini-2.5-flash"
            ), patch.object(
                preflight_local, "get_nanobanana2_api_key", return_value=""
            ), patch.object(
                preflight_local, "get_image_provider", return_value="placeholder"
            ), patch.object(
                preflight_local, "get_stt_provider", return_value="third_party_assemblyai"
            ), patch.object(
                preflight_local, "get_tts_provider", return_value="silent"
            ), patch.object(
                preflight_local, "check_url"
            ) as check_url_mock:
                rc = preflight_local.main()
            self.assertEqual(rc, 1)
            check_url_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
