import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
SRC_DIR = PROJECT_ROOT / "src"
for p in (str(SCRIPTS_DIR), str(SRC_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

from news import ranker  # noqa: E402
import upload_top5_public_shorts  # noqa: E402
import upload_top5_shorts  # noqa: E402


class Round21RankerAndUploadTests(unittest.TestCase):
    def test_contains_any_ignores_empty_terms(self):
        self.assertFalse(ranker._contains_any("galaxy s26 launch", ["", ""]))
        self.assertTrue(ranker._contains_any("galaxy s26 launch", ["", "galaxy"]))

    def test_ranking_key_handles_nan_inf_bool_and_non_numeric_scores(self):
        items = [
            {"id": "nan", "title": "A", "shorts_score": float("nan")},
            {"id": "inf", "title": "B", "shorts_score": float("inf")},
            {"id": "bool", "title": "C", "shorts_score": True},
            {"id": "str", "title": "D", "shorts_score": "invalid"},
            {"id": "ok", "title": "E", "shorts_score": 88},
        ]
        selected = ranker.select_portfolio_articles(items, count=5)
        self.assertEqual(selected[0]["id"], "ok")

    def test_learned_performance_weight_bonus_ignores_malformed_sections_and_angle(self):
        malformed = {
            "topic_buckets": ["not", "a", "dict"],
            "runtime_topic_bonuses": "bad",
            "audience_fit": None,
            "angles": {"launch_impact": 3},
        }
        self.assertEqual(
            ranker.learned_performance_weight_bonus("pc_chip_device", "consumer", None, weights=malformed),
            0,
        )
        self.assertEqual(
            ranker.learned_performance_weight_bonus(
                "pc_chip_device", "consumer", {"angle_type": "launch_impact"}, weights=malformed
            ),
            3,
        )

    def test_rank_articles_loads_performance_weights_once_and_handles_none_fields(self):
        articles = [
            {"title": None, "raw_excerpt": None, "canonical_url": 12345},
            {"title": "NVIDIA RTX 5090 launch", "raw_excerpt": "New GPU", "url": "https://example.com/1"},
        ]
        with patch.object(ranker, "load_performance_weights", return_value={}) as mock_load:
            ranked = ranker.rank_articles(articles)
        self.assertEqual(mock_load.call_count, 1)
        self.assertEqual(len(ranked), 2)
        self.assertNotIn("none", ranker._text(articles[0]))

    def test_upload_top5_scripts_ignore_whitespace_env_and_refuse_manifest_overwrite(self):
        default_path = Path("fallback.json")
        with patch.dict(os.environ, {"UPLOAD_SOURCE_MANIFEST": "   "}, clear=False):
            self.assertEqual(
                upload_top5_public_shorts._env_path("UPLOAD_SOURCE_MANIFEST", default_path),
                default_path,
            )
            self.assertEqual(
                upload_top5_shorts._env_path("UPLOAD_SOURCE_MANIFEST", default_path),
                default_path,
            )

        with tempfile.TemporaryDirectory() as tmpdir:
            same = Path(tmpdir) / "manifest.json"
            with patch.dict(os.environ, {"ALLOW_PUBLIC_UPLOAD": "1"}, clear=False), patch.object(
                upload_top5_public_shorts, "MANIFEST", same
            ), patch.object(upload_top5_public_shorts, "UPLOAD_MANIFEST", same):
                with self.assertRaises(SystemExit) as ctx:
                    upload_top5_public_shorts.main()
            self.assertIn("overwrite", str(ctx.exception))

            with patch.object(upload_top5_shorts, "MANIFEST", same), patch.object(
                upload_top5_shorts, "UPLOAD_MANIFEST", same
            ):
                with self.assertRaises(SystemExit) as ctx2:
                    upload_top5_shorts.main()
            self.assertIn("overwrite", str(ctx2.exception))


if __name__ == "__main__":
    unittest.main()
