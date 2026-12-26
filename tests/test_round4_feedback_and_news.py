from __future__ import annotations

import importlib.util
import io
import json
import math
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


def _load_script_module(script_name: str):
    path = SCRIPTS_DIR / script_name
    spec = importlib.util.spec_from_file_location(f"round4_{path.stem}", path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


class FeedbackRound4Tests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 7, 20, 12, tzinfo=timezone.utc)

    def _video(self, video_id: str, age_hours: float = 50.0, **overrides):
        base = {
            "video_id": video_id,
            "published_at": (self.now - timedelta(hours=age_hours)).isoformat(),
            "title": f"Video {video_id}",
            "topic_bucket": "pc_chip_device",
            "views": 1000,
            "likes": 40,
            "comments": 5,
        }
        base.update(overrides)
        return base

    def test_number_rejects_bool_nan_and_infinity(self):
        from youtube_api.feedback import _number

        self.assertEqual(_number(42), 42.0)
        self.assertEqual(_number("12.5"), 12.5)
        self.assertEqual(_number(True, default=-1.0), -1.0)
        self.assertEqual(_number(False, default=-1.0), -1.0)
        self.assertEqual(_number("NaN", default=-1.0), -1.0)
        self.assertEqual(_number("inf", default=-1.0), -1.0)
        self.assertEqual(_number("-inf", default=-1.0), -1.0)
        self.assertEqual(_number(float("nan"), default=-1.0), -1.0)
        self.assertEqual(_number(float("inf"), default=-1.0), -1.0)
        self.assertEqual(_number(None, default=3.5), 3.5)

    def test_merge_48h_snapshots_sanitizes_metrics_and_keeps_unusable_analytics_pending(self):
        from youtube_api.feedback import merge_48h_snapshots

        videos = [
            self._video("v_bad_metrics", views="NaN", likes="inf", comments=True),
            self._video("v_empty_analytics"),
            self._video("v_none_analytics"),
            self._video("v_bool_analytics"),
            self._video("v_nan_analytics"),
            self._video("v_valid"),
        ]
        analytics = {
            "v_bad_metrics": {"average_view_percentage": 82.5, "average_view_duration_seconds": 30},
            "v_empty_analytics": {},
            "v_none_analytics": None,
            "v_bool_analytics": {"average_view_percentage": True, "averageViewDuration": False},
            "v_nan_analytics": {"average_view_percentage": "NaN", "averageViewDuration": "inf"},
            "v_valid": {"averageViewDuration": 28.0},
        }

        rows = {
            row["video_id"]: row
            for row in merge_48h_snapshots([], videos, analytics, now=self.now)
        }

        bad = rows["v_bad_metrics"]
        self.assertEqual(bad["status"], "captured")
        self.assertTrue(bad["trainable"])
        self.assertEqual(bad["views"], 0)
        self.assertEqual(bad["likes"], 0)
        self.assertEqual(bad["comments"], 0)

        for pending_id in ("v_empty_analytics", "v_none_analytics", "v_bool_analytics", "v_nan_analytics"):
            with self.subTest(video_id=pending_id):
                self.assertEqual(rows[pending_id]["status"], "analytics_pending")
                self.assertFalse(rows[pending_id]["trainable"])

        self.assertEqual(rows["v_valid"]["status"], "captured")
        self.assertTrue(rows["v_valid"]["trainable"])
        self.assertEqual(rows["v_valid"]["average_view_duration_seconds"], 28.0)

    def test_build_weekly_feedback_ignores_nan_retention_and_inf_views(self):
        from youtube_api.feedback import build_weekly_feedback

        def row(video_id: str, bucket: str, views, retention, likes=10):
            return {
                "video_id": video_id,
                "topic_bucket": bucket,
                "status": "captured",
                "trainable": True,
                "actual_age_hours": 50.0,
                "views": views,
                "average_view_percentage": retention,
                "likes": likes,
            }

        snapshots = [
            row("a1", "bucket_a", 100, "NaN", likes=0),
            row("a2", "bucket_a", 100, "NaN", likes=0),
            row("b1", "bucket_b", "inf", 80.0, likes=0),
            row("b2", "bucket_b", 100, 80.0, likes=0),
        ]

        result = build_weekly_feedback(snapshots, minimum_sample=2)

        # If NaN had turned into 200.0 retention, score would be log1p(100) + 2.0 (~6.6151).
        # With NaN sanitized to 0.0, score is log1p(100) + 0.0 (~4.6151).
        expected_a = round(math.log1p(100.0), 4)
        self.assertEqual(result["topic_summary"]["bucket_a"]["mean_quality_score"], expected_a)

        # If views="inf" had poisoned baseline, mean_quality_score and weights would be inf/NaN.
        expected_b = round((0.8 + (math.log1p(100.0) + 0.8)) / 2.0, 4)
        self.assertEqual(result["topic_summary"]["bucket_b"]["mean_quality_score"], expected_b)
        for weight in result["runtime_weights"].values():
            self.assertTrue(math.isfinite(weight))

    def test_write_json_atomic_rejects_nan_cleans_temp_and_retries_permission_error(self):
        from youtube_api.feedback import write_json_atomic

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            # 1) NaN fails before creating any temp file.
            nan_target = root / "nan.json"
            with self.assertRaises(ValueError):
                write_json_atomic(nan_target, {"bad": float("nan")})
            self.assertEqual(list(root.iterdir()), [])

            # 2) os.replace failure cleans up temporary file.
            fail_target = root / "fail.json"
            with patch("youtube_api.feedback.os.replace", side_effect=OSError("disk error")):
                with self.assertRaises(OSError):
                    write_json_atomic(fail_target, {"ok": True})
            self.assertEqual(list(root.iterdir()), [])

            # 3) PermissionError retries with linear backoff and succeeds.
            retry_target = root / "retry.json"
            real_replace = os.replace
            attempts = {"count": 0}

            def flaky_replace(src, dst):
                attempts["count"] += 1
                if attempts["count"] < 3:
                    raise PermissionError("locked by antivirus")
                return real_replace(src, dst)

            with patch("youtube_api.feedback.os.replace", side_effect=flaky_replace), patch(
                "youtube_api.feedback.time.sleep"
            ) as mock_sleep:
                write_json_atomic(retry_target, {"saved": 123})

            self.assertEqual(attempts["count"], 3)
            self.assertEqual(
                [call.args[0] for call in mock_sleep.call_args_list],
                [0.05, 0.10],
            )
            self.assertEqual(json.loads(retry_target.read_text(encoding="utf-8")), {"saved": 123})
            self.assertEqual([p.name for p in root.iterdir()], ["retry.json"])

            # 4) Exhausted PermissionError retries re-raises and unlinks temp file.
            perm_fail_target = root / "perm_fail.json"
            with patch(
                "youtube_api.feedback.os.replace", side_effect=PermissionError("still locked")
            ), patch("youtube_api.feedback.time.sleep") as mock_sleep_fail:
                with self.assertRaises(PermissionError):
                    write_json_atomic(perm_fail_target, {"saved": 456})
            self.assertEqual(mock_sleep_fail.call_count, 4)
            self.assertEqual([p.name for p in root.iterdir()], ["retry.json"])


class RankerAndCollectorRound4Tests(unittest.TestCase):
    def test_performance_weights_ignore_non_finite_and_bool_values(self):
        from news.ranker import learned_performance_weight_bonus, load_performance_weights

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            static_path = root / "static.json"
            runtime_path = root / "runtime.json"
            static_path.write_text(json.dumps({"topic_buckets": {"pc_chip_device": 2}}), encoding="utf-8")
            # Raw JSON with NaN/Infinity/bool (Python json.loads accepts NaN/Infinity by default)
            runtime_path.write_text(
                '{"runtime_weights": {"good": 1.1, "huge": 1e308, "nan_b": NaN, "inf_b": Infinity, "ninf_b": -Infinity, "t_b": true, "f_b": false}}',
                encoding="utf-8",
            )

            loaded = load_performance_weights(path=static_path, runtime_path=runtime_path)
            self.assertEqual(loaded["runtime_topic_bonuses"], {"good": 2, "huge": 3})

        poisoned = {
            "topic_buckets": {"pc_chip_device": float("nan")},
            "runtime_topic_bonuses": {"pc_chip_device": float("inf")},
            "audience_fit": {"consumer": float("-inf")},
            "angles": {"comparison": True},
        }
        self.assertEqual(
            learned_performance_weight_bonus(
                "pc_chip_device",
                "consumer",
                {"angle_type": "comparison"},
                weights=poisoned,
            ),
            0,
        )
        self.assertEqual(
            learned_performance_weight_bonus(
                "pc_chip_device",
                "consumer",
                {"angle_type": "comparison"},
                weights={
                    "topic_buckets": {"pc_chip_device": 2},
                    "runtime_topic_bonuses": {"pc_chip_device": False},
                    "audience_fit": {"consumer": 1.4},
                    "angles": {"comparison": True},
                },
            ),
            3,
        )

    def test_advanced_article_preserves_shorts_angle_for_prompt_formatting(self):
        from news.collector import _advanced_article_to_ranked_dict
        from news.shorts import format_article_for_prompt
        from news_pipeline import NewsArticle

        article = NewsArticle(
            source="zdnet_korea",
            url="https://zdnet.co.kr/view/?no=20260720120000",
            title="엔비디아 RTX 5080 vs AMD RX 9080 가격 성능 비교",
            published_at="2026-07-20T09:00:00+00:00",
            summary="차세대 GPU 두 제품의 가격과 성능 비교가 공개됐다.",
            content="차세대 GPU 두 제품의 가격과 성능 비교가 공개됐다.",
            score=84,
        )

        ranked = _advanced_article_to_ranked_dict(article)
        self.assertIsInstance(ranked.get("shorts_angle"), dict)
        self.assertTrue(ranked["shorts_angle"].get("angle_type"))
        self.assertTrue(ranked["shorts_angle"].get("hook_type"))
        self.assertTrue(ranked["shorts_angle"].get("viewer_payoff"))

        formatted = format_article_for_prompt(ranked)
        self.assertIn(f"Angle Type: {ranked['shorts_angle']['angle_type']}", formatted)
        self.assertIn(f"Hook Type: {ranked['shorts_angle']['hook_type']}", formatted)
        self.assertIn(f"Viewer Payoff: {ranked['shorts_angle']['viewer_payoff']}", formatted)
        self.assertIn(f"Angle Rationale: {ranked['shorts_angle']['rationale']}", formatted)


class NewsPipelineScopeExclusionRound4Tests(unittest.TestCase):
    def test_fetch_article_drops_samsung_credit_card_galaxy_promo(self):
        from news_pipeline import NewsPipeline

        pipeline = NewsPipeline(
            config={
                "enabled": True,
                "use_llm_scoring": False,
                "sources": ["zdnet_korea"],
                "priority_keywords": [],
                "scoring_weights": {},
            }
        )
        body_words = " ".join(
            [
                "삼성카드",
                "갤럭시",
                "스마트폰",
                "신용카드",
                "결제",
                "할부",
                "캐시백",
                "혜택",
                "이벤트",
                "프로모션",
            ]
            * 6
        )
        html_doc = f"""
        <html>
          <head>
            <title>삼성카드 갤럭시 S26 사전예약 결제 캐시백 프로모션</title>
            <meta property="og:title" content="삼성카드 갤럭시 S26 사전예약 결제 캐시백 프로모션" />
            <meta name="description" content="삼성카드 신용카드 고객 대상 갤럭시 S26 결제 혜택 및 할부 프로모션 안내입니다." />
            <meta property="article:published_time" content="2026-07-20T09:00:00+00:00" />
          </head>
          <body>
            <article>
              <p>{body_words}</p>
            </article>
          </body>
        </html>
        """
        fake_response = Mock()
        fake_response.text = html_doc
        fake_response.url = "https://zdnet.co.kr/view/?no=202607200001"
        fake_response.raise_for_status = Mock()

        import news_pipeline as news_pipeline_mod

        with patch.object(pipeline, "_get", return_value=fake_response), patch.object(
            pipeline, "_looks_like_article", wraps=pipeline._looks_like_article
        ) as spy_looks, patch.object(
            news_pipeline_mod,
            "is_channel_scope_excluded",
            wraps=news_pipeline_mod.is_channel_scope_excluded,
        ) as spy_excluded, patch.object(
            pipeline, "_matches_device_focus", wraps=pipeline._matches_device_focus
        ) as spy_device, patch.object(
            pipeline, "_score_with_llm"
        ) as mock_llm:
            result = pipeline._fetch_article("zdnet_korea", fake_response.url)

        self.assertIsNone(result)
        spy_looks.assert_called_once()
        spy_excluded.assert_called_once()
        spy_device.assert_not_called()
        mock_llm.assert_not_called()


class WeeklyFeedbackScriptRound4Tests(unittest.TestCase):
    def test_main_filters_future_snapshots_and_rejects_invalid_now(self):
        mod = _load_script_module("build_weekly_youtube_feedback.py")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            input_path = root / "snapshots.json"
            output_path = root / "weekly.json"

            now = datetime(2026, 7, 20, 12, 0, tzinfo=timezone.utc)
            rows = [
                {
                    "video_id": "too_old",
                    "topic_bucket": "pc_chip_device",
                    "status": "captured",
                    "trainable": True,
                    "actual_age_hours": 50.0,
                    "observed_at": (now - timedelta(days=8)).isoformat(),
                    "views": 100,
                    "likes": 10,
                    "average_view_percentage": 80.0,
                },
                {
                    "video_id": "in_window_1",
                    "topic_bucket": "pc_chip_device",
                    "status": "captured",
                    "trainable": True,
                    "actual_age_hours": 50.0,
                    "observed_at": (now - timedelta(days=2)).isoformat(),
                    "views": 200,
                    "likes": 20,
                    "average_view_percentage": 85.0,
                },
                {
                    "video_id": "in_window_2",
                    "topic_bucket": "pc_chip_device",
                    "status": "captured",
                    "trainable": True,
                    "actual_age_hours": 50.0,
                    "observed_at": now.isoformat(),
                    "views": 300,
                    "likes": 30,
                    "average_view_percentage": 90.0,
                },
                {
                    "video_id": "future_row",
                    "topic_bucket": "pc_chip_device",
                    "status": "captured",
                    "trainable": True,
                    "actual_age_hours": 50.0,
                    "observed_at": (now + timedelta(minutes=1)).isoformat(),
                    "views": 99999,
                    "likes": 5000,
                    "average_view_percentage": 150.0,
                },
            ]
            input_path.write_text(json.dumps(rows), encoding="utf-8")

            stdout = io.StringIO()
            with redirect_stdout(stdout):
                exit_code = mod.main(
                    [
                        "--input",
                        str(input_path),
                        "--output",
                        str(output_path),
                        "--days",
                        "7",
                        "--now",
                        now.isoformat(),
                    ]
                )

            self.assertEqual(exit_code, 0)
            saved = json.loads(output_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["eligible_sample_count"], 2)
            self.assertEqual(saved["window"]["end_at"], now.isoformat())

            stderr = io.StringIO()
            with redirect_stderr(stderr), self.assertRaises(SystemExit) as ctx:
                mod.main(
                    [
                        "--input",
                        str(input_path),
                        "--output",
                        str(output_path),
                        "--now",
                        "invalid",
                    ]
                )
            self.assertEqual(ctx.exception.code, 2)


class ChannelIdAndAuthCheckRound4Tests(unittest.TestCase):
    def test_get_channel_summary_honors_expected_youtube_channel_id_env(self):
        from youtube_api.performance import get_channel_summary

        fake_youtube = MagicMock()
        fake_youtube.channels().list().execute.return_value = {
            "items": [
                {
                    "id": "UC_OTHER",
                    "snippet": {"title": "Other"},
                    "statistics": {},
                    "contentDetails": {"relatedPlaylists": {"uploads": "UU_OTHER"}},
                },
                {
                    "id": "UC_EXPECTED",
                    "snippet": {"title": "Target Channel", "customUrl": "@target"},
                    "statistics": {"viewCount": "10", "subscriberCount": "2", "videoCount": "1"},
                    "contentDetails": {"relatedPlaylists": {"uploads": "UU_EXPECTED"}},
                },
            ]
        }

        with patch.dict(
            os.environ,
            {"EXPECTED_YOUTUBE_CHANNEL_ID": "UC_EXPECTED", "YOUTUBE_CHANNEL_ID": ""},
            clear=False,
        ), patch(
            "youtube_api.performance.get_youtube_channel_config",
            return_value={"slug": "s", "name": "", "id": ""},
        ):
            summary = get_channel_summary(fake_youtube)

        self.assertEqual(summary["id"], "UC_EXPECTED")
        self.assertTrue(summary["expected_channel_match"])

    def test_check_youtube_api_auth_honors_expected_channel_id_and_handles_empty_items(self):
        mod = _load_script_module("check_youtube_api_auth.py")

        # 1) Empty items -> returns 2 without calling youtube_analytics_service.
        fake_youtube_empty = MagicMock()
        fake_youtube_empty.channels().list().execute.return_value = {"items": []}
        stdout_empty = io.StringIO()
        with patch.object(mod, "token_status", return_value={"ok": True}), patch.object(
            mod, "get_credentials", return_value=object()
        ), patch.object(
            mod, "youtube_data_service", return_value=fake_youtube_empty
        ), patch.object(
            mod, "youtube_analytics_service"
        ) as mock_analytics, redirect_stdout(stdout_empty):
            rc = mod.main()

        self.assertEqual(rc, 2)
        self.assertIn("No YouTube channel returned", stdout_empty.getvalue())
        mock_analytics.assert_not_called()

        # 2) EXPECTED_YOUTUBE_CHANNEL_ID mismatch when YOUTUBE_CHANNEL_ID is unset -> returns 3.
        fake_youtube_mismatch = MagicMock()
        fake_youtube_mismatch.channels().list().execute.return_value = {
            "items": [{"id": "UC_ACTUAL", "snippet": {"title": "Actual"}, "statistics": {}, "contentDetails": {}}]
        }
        stdout_mismatch = io.StringIO()
        with patch.dict(
            os.environ,
            {"EXPECTED_YOUTUBE_CHANNEL_ID": "UC_EXPECTED", "YOUTUBE_CHANNEL_ID": ""},
            clear=False,
        ), patch.object(
            mod, "get_youtube_channel_config", return_value={"slug": "s", "name": "", "id": ""}
        ), patch.object(mod, "token_status", return_value={"ok": True}), patch.object(
            mod, "get_credentials", return_value=object()
        ), patch.object(
            mod, "youtube_data_service", return_value=fake_youtube_mismatch
        ), patch.object(
            mod, "youtube_analytics_service"
        ) as mock_analytics_mismatch, redirect_stdout(stdout_mismatch):
            rc_mismatch = mod.main()

        self.assertEqual(rc_mismatch, 3)
        self.assertIn("UC_EXPECTED", stdout_mismatch.getvalue())
        mock_analytics_mismatch.assert_not_called()


if __name__ == "__main__":
    unittest.main()
