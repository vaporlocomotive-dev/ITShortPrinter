import contextlib
import sqlite3
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from news import archive  # noqa: E402
from youtube_api import auth, performance  # noqa: E402


class Round18AuthPerfArchiveTests(unittest.TestCase):
    def test_load_credentials_returns_none_on_corrupt_token_json(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            bad_token = Path(tmpdir) / "token.json"
            bad_token.write_text("{corrupt-token", encoding="utf-8")
            with patch.object(auth, "TOKEN_PATH", bad_token):
                self.assertIsNone(auth.load_credentials())

    def test_query_video_analytics_batches_explicit_video_ids_and_sanitizes_markdown(self):
        analytics = MagicMock()
        analytics.reports.return_value.query.return_value.execute.return_value = {
            "columnHeaders": [{"name": "video"}, {"name": "views"}],
            "rows": [["v1", 120]],
        }
        vids = [f"vid{i}" for i in range(60)]
        result = performance.query_video_analytics(
            analytics, date(2026, 12, 1), date(2026, 12, 23), video_ids=vids
        )
        self.assertEqual(analytics.reports.return_value.query.call_count, 2)
        self.assertIn("v1", result)

        table = performance.render_video_table(
            [
                {
                    "title": "[속보] 라인1\n라인2 | 구분",
                    "url": "https://youtu.be/v1",
                    "analytics_window": {
                        "views": 100,
                        "average_view_duration_seconds": 12.0,
                        "retention_signal_percentage": 80.0,
                        "net_subscribers": 3,
                    },
                }
            ]
        )
        self.assertNotIn("\n라인2", table)
        self.assertIn("(속보) 라인1 라인2   구분", table)

    def test_prune_daily_top_articles_keep_ties_prunes_undated_rows(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "archive.sqlite3"
            archive.init_archive(db_path)
            with contextlib.closing(sqlite3.connect(db_path)) as con:
                for i in range(5):
                    con.execute(
                        """
                        INSERT INTO articles (id, title, archived_at, fetched_at, published_at, shorts_score, payload_json)
                        VALUES (?, ?, '', '', '', ?, '{}')
                        """,
                        (f"undated-{i}", f"Title {i}", 100 - i * 10),
                    )
                con.commit()
            deleted = archive.prune_daily_top_articles(per_day_limit=2, keep_ties=True, db_path=db_path)
            self.assertEqual(deleted, 3)


if __name__ == "__main__":
    unittest.main()
