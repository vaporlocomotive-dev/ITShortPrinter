from __future__ import annotations

import json
import math
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


class ConfigSanitizationRound8Tests(unittest.TestCase):
    def _with_config(self, payload: dict):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        Path(temp_dir.name, "config.json").write_text(
            json.dumps(payload), encoding="utf-8"
        )
        patcher = patch("config.ROOT_DIR", temp_dir.name)
        patcher.start()
        self.addCleanup(patcher.stop)
        import config

        config._config_cache = None
        self.addCleanup(setattr, config, "_config_cache", None)
        return config

    def test_news_pipeline_sanitizes_non_finite_weights_and_malformed_keywords(self):
        config = self._with_config(
            {
                "news_pipeline": {
                    "enabled": "false",
                    "use_llm_scoring": "0",
                    "scoring_weights": {
                        "public_interest": "NaN",
                        "realism": "inf",
                        "llm": "-5",
                        "keyword": "0.2",
                    },
                    "priority_keywords": [123, None, " Galaxy ", "", "Galaxy", []],
                }
            }
        )

        news_config = config.get_news_pipeline_config()

        self.assertFalse(news_config["enabled"])
        self.assertFalse(news_config["use_llm_scoring"])
        self.assertEqual(
            news_config["scoring_weights"],
            {
                "public_interest": 0.35,
                "realism": 0.30,
                "llm": 0.0,
                "keyword": 0.2,
            },
        )
        self.assertEqual(news_config["priority_keywords"], ["Galaxy"])
        self.assertTrue(
            all(
                math.isfinite(value) and 0.0 <= value <= 1.0
                for value in news_config["scoring_weights"].values()
            )
        )
        self.assertGreater(sum(news_config["scoring_weights"].values()), 0)

    def test_news_pipeline_zero_or_negative_weights_fall_back_to_defaults(self):
        config = self._with_config(
            {
                "news_pipeline": {
                    "scoring_weights": {
                        "public_interest": 0,
                        "realism": "-1",
                        "llm": "-2",
                        "keyword": 0,
                    }
                }
            }
        )
        news_config = config.get_news_pipeline_config()
        self.assertEqual(
            news_config["scoring_weights"],
            {
                "public_interest": 0.35,
                "realism": 0.30,
                "llm": 0.25,
                "keyword": 0.10,
            },
        )

    def test_string_boolean_flags_are_parsed_without_truthy_false_bug(self):
        config = self._with_config(
            {
                "verbose": "false",
                "headless": "0",
                "script_review_enabled": "no",
                "is_for_kids": "off",
                "post_bridge": {
                    "enabled": "false",
                    "auto_crosspost": "0",
                },
            }
        )
        self.assertFalse(config.get_verbose())
        self.assertFalse(config.get_headless())
        self.assertFalse(config.get_script_review_enabled())
        self.assertFalse(config.get_is_for_kids())
        post_bridge = config.get_post_bridge_config()
        self.assertFalse(post_bridge["enabled"])
        self.assertFalse(post_bridge["auto_crosspost"])

        Path(config.ROOT_DIR, "config.json").write_text(
            json.dumps(
                {
                    "verbose": "yes",
                    "headless": "1",
                    "script_review_enabled": "on",
                    "is_for_kids": "true",
                    "post_bridge": {
                        "enabled": "true",
                        "auto_crosspost": "yes",
                    },
                }
            ),
            encoding="utf-8",
        )
        config._config_cache = None
        self.assertTrue(config.get_verbose())
        self.assertTrue(config.get_headless())
        self.assertTrue(config.get_script_review_enabled())
        self.assertTrue(config.get_is_for_kids())
        post_bridge = config.get_post_bridge_config()
        self.assertTrue(post_bridge["enabled"])
        self.assertTrue(post_bridge["auto_crosspost"])


class NewsPipelineKeywordRound8Tests(unittest.TestCase):
    def test_priority_keyword_scoring_ignores_non_string_values(self):
        from news_pipeline import NewsPipeline

        pipeline_config = {
            "enabled": True,
            "max_article_age_hours": 48,
            "max_candidates_per_source": 2,
            "max_selected_articles": 2,
            "use_llm_scoring": False,
            "sources": [],
            "priority_keywords": [123, None, "", " Samsung "],
            "scoring_weights": {
                "public_interest": 0.35,
                "realism": 0.30,
                "llm": 0.25,
                "keyword": 0.10,
            },
        }
        with patch("news_pipeline.get_processed_news_urls", return_value=[]):
            pipeline = NewsPipeline(session=Mock(), config=pipeline_config)

        score = pipeline._score_keyword_relevance(
            "Samsung new chip launch",
            "A concrete summary about the new device.",
            "Detailed content about the product.",
            "theverge",
        )
        self.assertIsInstance(score, int)
        self.assertGreaterEqual(score, 20)

    def test_sanitized_weights_keep_final_score_finite_integer(self):
        from config import get_news_pipeline_config
        from news_pipeline import NewsPipeline

        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "config.json").write_text(
                json.dumps(
                    {
                        "news_pipeline": {
                            "scoring_weights": {
                                "public_interest": "nan",
                                "realism": "inf",
                                "llm": "0.25",
                                "keyword": "0.10",
                            }
                        }
                    }
                ),
                encoding="utf-8",
            )
            with patch("config.ROOT_DIR", tmp):
                import config

                config._config_cache = None
                pipeline_config = get_news_pipeline_config()
        with patch("news_pipeline.get_processed_news_urls", return_value=[]):
            pipeline = NewsPipeline(session=Mock(), config=pipeline_config)
        final_score = pipeline._calculate_final_score(100, 100, 100, 100)
        self.assertIsInstance(final_score, int)
        self.assertTrue(0 <= final_score <= 100)


if __name__ == "__main__":
    unittest.main()
