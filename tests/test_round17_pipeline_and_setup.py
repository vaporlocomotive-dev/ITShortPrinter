import sys
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from news_pipeline import NewsPipeline  # noqa: E402


class Round17PipelineAndSetupTests(unittest.TestCase):
    def test_news_pipeline_unclosed_cdata_is_linear_time(self):
        payload = "<rss><channel>" + ("<![CDATA[x" * 4000) + "</channel></rss>"
        started = time.perf_counter()
        escaped = NewsPipeline._escape_unsupported_xml_entities(payload)
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 1.0)
        self.assertIn("<![CDATA[x", escaped)

    def test_news_pipeline_homepage_extract_tolerates_malformed_href_and_closes_response(self):
        fake_session = MagicMock()
        fake_resp = MagicMock()
        fake_resp.status_code = 200
        fake_resp.url = "https://www.theverge.com/"
        fake_resp.text = (
            '<a href="http://[::1">broken ipv6</a>'
            '<a href="https://www.theverge.com/2026/12/24/real-story">valid story</a>'
        )
        with patch("news_pipeline.get_processed_news_urls", return_value=[]):
            pipeline = NewsPipeline(session=fake_session, config={"sources": [], "max_selected_articles": 5})

        with patch.object(pipeline, "_get", return_value=fake_resp):
            urls = pipeline._extract_candidate_urls_from_homepage(
                "theverge",
                "https://www.theverge.com/",
                {"www.theverge.com", "theverge.com"},
            )
        self.assertEqual(urls, ["https://www.theverge.com/2026/12/24/real-story"])
        fake_resp.close.assert_called_once()
        self.assertFalse(pipeline._is_valid_candidate_url("theverge", "http://[::1", {"www.theverge.com"}))

    def test_news_pipeline_context_manager_closes_owned_session_only(self):
        with patch("news_pipeline.get_processed_news_urls", return_value=[]):
            with NewsPipeline(config={"sources": [], "max_selected_articles": 5}) as owned_pipeline:
                owned_session = owned_pipeline.session
                with patch.object(owned_session, "close") as close_mock:
                    owned_pipeline.close()
                close_mock.assert_called_once()

            external_session = MagicMock()
            with NewsPipeline(session=external_session, config={"sources": [], "max_selected_articles": 5}):
                pass
            external_session.close.assert_not_called()

    def test_setup_local_sh_handles_models_gemini_prefix_and_atomic_config_replace(self):
        script_text = (PROJECT_ROOT / "scripts" / "setup_local.sh").read_text(encoding="utf-8")
        self.assertIn('not ollama_model.lower().startswith("models/gemini")', script_text)
        self.assertIn("os.replace(tmp_cfg_path, cfg_path)", script_text)


if __name__ == "__main__":
    unittest.main()
