from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


class RankerRound3Tests(unittest.TestCase):
    def test_scope_exclusion_avoids_korean_compound_false_positives_and_keeps_true_exclusions(self):
        from news.ranker import is_channel_scope_excluded

        allowed_titles = (
            "전세계 스마트폰 출하량 10% 증가",
            "갤럭시 S27 예상가격 공개",
            "신형 NPU 성능 향상가능성 확인",
            "메모리 가격 인상가능 소식",
            "반도체 외주가공 계약 확대",
            "메모리 카드사 신형 UFS 출시",
            "가속 카드사 신형 AI 칩 공개",
            "네트워크 카드사 10G 어댑터 발표",
            "그래픽 카드사 차세대 GPU 출시",
        )
        for title in allowed_titles:
            with self.subTest(allowed=title):
                self.assertFalse(is_channel_scope_excluded({"title": title}))

        excluded_titles = (
            "서울 전세 사기 방지 대책 발표",
            "강남 상가 분양 시장 침체",
            "삼성전자 주가 급등 마감",
            "주요 카드사 결제 혜택 축소",
        )
        for title in excluded_titles:
            with self.subTest(excluded=title):
                self.assertTrue(is_channel_scope_excluded({"title": title}))

    def test_select_portfolio_articles_handles_non_positive_count_and_confirmed_priority(self):
        from news.ranker import select_portfolio_articles

        confirmed_1 = {
            "id": "c1",
            "title": "NVIDIA launches RTX 5090 GPU",
            "topic_bucket": "pc_chip_device",
            "shorts_score": 90,
            "rumor_status": "confirmed",
        }
        confirmed_2 = {
            "id": "c2",
            "title": "AMD launches Ryzen 9950X CPU",
            "topic_bucket": "pc_chip_device",
            "shorts_score": 85,
            "rumor_status": "confirmed",
        }
        confirmed_3 = {
            "id": "c3",
            "title": "Intel launches Core Ultra desktop chip",
            "topic_bucket": "pc_chip_device",
            "shorts_score": 80,
            "rumor_status": "confirmed",
        }
        rumor_other_bucket = {
            "id": "r1",
            "title": "OpenAI may launch GPT-6 leak",
            "topic_bucket": "ai_service_model",
            "shorts_score": 74,
            "rumor_status": "rumor",
            "event_type": "rumor_leak",
        }
        rumor_lower = {
            "id": "r2",
            "title": "Apple foldable leak rumor",
            "topic_bucket": "smartphone_foldable",
            "shorts_score": 60,
            "rumor_status": "rumor",
            "event_type": "rumor_leak",
        }

        self.assertEqual(select_portfolio_articles([confirmed_1], count=0), [])
        self.assertEqual(select_portfolio_articles([confirmed_1], count=-2), [])

        # All 3 slots must go to confirmed articles, not the speculative article in an uncovered bucket.
        selected_3 = select_portfolio_articles(
            [rumor_other_bucket, confirmed_3, confirmed_1, confirmed_2],
            count=3,
        )
        self.assertEqual([item["id"] for item in selected_3], ["c1", "c2", "c3"])

        # Backfill speculative only when confirmed items are fewer than count.
        selected_backfill = select_portfolio_articles(
            [rumor_lower, confirmed_2, rumor_other_bucket, confirmed_1],
            count=3,
        )
        self.assertEqual([item["id"] for item in selected_backfill], ["c1", "c2", "r1"])

    def test_is_speculative_inspects_summary_and_masks_calendar_month_may(self):
        from news.ranker import is_speculative, score_article

        # Speculative phrasing only in `summary` must still be detected.
        self.assertTrue(
            is_speculative({
                "title": "Samsung unveils Galaxy OLED panel",
                "raw_excerpt": "",
                "summary": "Industry insiders say shipments could slip.",
            })
        )

        # Calendar-month May patterns must not trigger modal "may".
        calendar_may_cases = (
            "Apple launches MacBook Air on May 15",
            "Samsung ships Galaxy phone on May 1st",
            "Qualcomm announces chipset on May 22nd",
            "NVIDIA GPU arrives in May 2026",
            "Hardware ships 15 May worldwide",
            "Available in May across Korea",
            "Sales open on May for consumers",
            "Deliveries finish by May",
            "Preorders start from May",
            "Offer runs until May",
            "Active since May",
            "Arrives early May in stores",
            "Mid May hardware event confirmed",
            "Late May rollout begins",
            "Launches this May",
            "Scheduled next May",
            "Released last May",
        )
        for text in calendar_may_cases:
            with self.subTest(calendar_may=text):
                self.assertFalse(is_speculative(text))
                self.assertFalse(is_speculative({"title": text, "summary": "Confirmed retail date."}))

        # Modal lowercase "may" must still be flagged, even alongside calendar "May".
        self.assertTrue(is_speculative("Apple may launch MacBook Air on May 15"))
        self.assertTrue(is_speculative({"title": "Apple launches on May 15", "summary": "Price may rise."}))

        # End-to-end score_article preserves casing so calendar May is not downgraded to rumor_leak.
        scored = score_article({
            "title": "Samsung launches Galaxy OLED laptop on May 15",
            "raw_excerpt": "Ships in May 2026 with a brighter display.",
            "source_tier": "official_primary",
        })
        self.assertEqual(scored["event_type"], "product_launch")
        self.assertEqual(scored["rumor_status"], "confirmed")


class CollectorRound3Tests(unittest.TestCase):
    def test_advanced_conversion_populates_id_image_url_excerpt_and_metadata(self):
        from news.collector import _advanced_article_to_ranked_dict
        from news.ranker import content_id

        converted = _advanced_article_to_ranked_dict({
            "source": "theverge",
            "url": "https://www.theverge.com/tech/123/rtx-5090",
            "title": "NVIDIA launches RTX 5090 GPU",
            "summary": "The new GeForce graphics card ships this week.",
            "image_url": "https://www.theverge.com/img/rtx.jpg",
            "score": 82,
        })

        self.assertEqual(converted["id"], content_id(converted))
        self.assertEqual(converted["image_url"], "https://www.theverge.com/img/rtx.jpg")
        self.assertEqual(converted["raw_excerpt"], "The new GeForce graphics card ships this week.")
        self.assertIn("NVIDIA", converted["brands"])
        self.assertIn("gpu", converted["technologies"])
        self.assertEqual(converted["audience_fit"], "consumer")
        self.assertEqual(converted["topic_bucket"], "pc_chip_device")

        # Explicit fields are preserved when provided.
        explicit = _advanced_article_to_ranked_dict({
            "id": "custom-id-99",
            "source": "advanced",
            "url": "https://example.com/custom",
            "title": "Custom story",
            "summary": "Custom summary",
            "score": 70,
            "brands": ["Apple"],
            "technologies": ["display"],
            "audience_fit": "prosumer",
            "topic_bucket": "hardware_device",
        })
        self.assertEqual(explicit["id"], "custom-id-99")
        self.assertEqual(explicit["image_url"], "")
        self.assertEqual(explicit["brands"], ["Apple"])
        self.assertEqual(explicit["technologies"], ["display"])
        self.assertEqual(explicit["audience_fit"], "prosumer")
        self.assertEqual(explicit["topic_bucket"], "hardware_device")

    def test_collect_ranked_news_from_pipeline_sorts_by_ranking_key_and_supports_none_limit(self):
        from news import collector

        rumor_high_score = {
            "source": "advanced",
            "title": "HBM4 GPU 양산 일정 전망",
            "summary": "업계 관측으로 9월 출하 예상",
            "url": "https://example.com/rumor",
            "score": 99,
        }
        confirmed_lower_score = {
            "source": "advanced",
            "title": "SK하이닉스 HBM4 양산 시작",
            "summary": "반도체 출하와 공급 계약이 확정됐다.",
            "url": "https://example.com/confirmed",
            "score": 68,
        }

        class FakePipeline:
            def __init__(self, config=None):
                self.config = config

            def collect_ranked_articles(self):
                return [rumor_high_score, confirmed_lower_score]

        fake_module = types.ModuleType("news_pipeline")
        fake_module.NewsPipeline = FakePipeline

        with patch.object(collector, "get_news_pipeline_config", return_value={"enabled": True}), patch.dict(
            sys.modules, {"news_pipeline": fake_module}
        ):
            top_one = collector._collect_ranked_news_from_pipeline(limit=1)
            all_items = collector._collect_ranked_news_from_pipeline(limit=None)

        self.assertEqual(len(top_one), 1)
        self.assertEqual(top_one[0]["url"], "https://example.com/confirmed")
        self.assertEqual([item["url"] for item in all_items], [
            "https://example.com/confirmed",
            "https://example.com/rumor",
        ])

    def test_collect_ranked_news_dedupes_and_archives_full_advanced_list_before_limit(self):
        import news.collector as collector
        from news.archive import archive_articles, existing_article_keys

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "archive.sqlite3"
            archive_articles(
                [{
                    "id": "already-archived",
                    "title": "Already Archived GPU Launch",
                    "url": "https://example.com/old-gpu",
                    "canonical_url": "https://example.com/old-gpu",
                    "shorts_score": 85,
                }],
                db_path=db_path,
            )

            pipeline_items = [
                {
                    "source": "advanced",
                    "title": "Already Archived GPU Launch",
                    "summary": "Duplicate already in archive.",
                    "url": "https://example.com/old-gpu",
                    "score": 95,
                },
                {
                    "source": "advanced",
                    "title": "NVIDIA launches RTX 5090",
                    "summary": "Official desktop GPU launch.",
                    "url": "https://example.com/rtx-5090",
                    "score": 90,
                },
                {
                    "source": "advanced",
                    "title": "NVIDIA launches RTX 5090",
                    "summary": "Intra-run duplicate title.",
                    "url": "https://example.com/rtx-5090-copy",
                    "score": 89,
                },
                {
                    "source": "advanced",
                    "title": "Samsung launches Galaxy OLED laptop",
                    "summary": "Consumer laptop launch with OLED display.",
                    "url": "https://example.com/galaxy-book",
                    "score": 80,
                },
            ]

            class FakePipeline:
                def __init__(self, config=None):
                    self.config = config

                def collect_ranked_articles(self):
                    return pipeline_items

            fake_module = types.ModuleType("news_pipeline")
            fake_module.NewsPipeline = FakePipeline

            with patch.object(collector, "get_news_pipeline_config", return_value={"enabled": True}), patch.dict(
                sys.modules, {"news_pipeline": fake_module}
            ), patch.object(
                collector, "existing_article_keys", side_effect=lambda: existing_article_keys(db_path=db_path)
            ), patch.object(
                collector, "archive_articles", side_effect=lambda items: archive_articles(items, db_path=db_path)
            ), patch.object(collector, "prune_daily_top_articles", return_value=0):
                result = collector.collect_ranked_news(limit=1)

            self.assertEqual(len(result), 1)
            self.assertEqual(result[0]["url"], "https://example.com/rtx-5090")

            con = sqlite3.connect(db_path)
            try:
                urls = {row[0] for row in con.execute("SELECT url FROM articles").fetchall()}
            finally:
                con.close()
            self.assertEqual(urls, {
                "https://example.com/old-gpu",
                "https://example.com/rtx-5090",
                "https://example.com/galaxy-book",
            })

    def test_collect_product_launch_news_ranks_full_pool_before_slicing_limit(self):
        import news.collector as collector

        observed_limits = []
        pool = [
            {
                "title": "산업용 창고 바코드 스캐너 출시",
                "raw_excerpt": "B2B 물류 기업용 장치",
                "audience_fit": "business_user",
                "shorts_score": 99,
            },
            {
                "title": "소비자용 갤럭시 스마트폰 출시",
                "raw_excerpt": "일반 사용자 스마트폰 신제품",
                "audience_fit": "consumer",
                "shorts_score": 65,
            },
            {
                "title": "전문가용 OLED 모니터 출시",
                "raw_excerpt": "프로슈머 크리에이터 모니터",
                "audience_fit": "prosumer",
                "shorts_score": 70,
            },
        ]

        def fake_collect_ranked_news(sources=None, limit=20):
            observed_limits.append(limit)
            return pool if limit is None else pool[:limit]

        import inspect
        self.assertEqual(inspect.signature(collector.collect_ranked_news).parameters["limit"].default, 20)

        with patch.object(collector, "collect_ranked_news", side_effect=fake_collect_ranked_news):
            selected = collector.collect_product_launch_news(limit=1)

        self.assertEqual(observed_limits, [None])
        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0]["title"], "소비자용 갤럭시 스마트폰 출시")


class DuplicateGuardRound3Tests(unittest.TestCase):
    def test_korean_particles_split_cleanly_from_canonical_brands(self):
        from news.duplicate_guard import duplicate_reason

        now = 2_000_000_000.0
        # Distinct suppliers with Korean particles must NOT collapse as duplicates.
        self.assertIsNone(
            duplicate_reason(
                {"article_title": "삼성전자가 HBM4 양산 시작"},
                [{"article_title": "SK하이닉스가 HBM4 양산 시작", "uploaded_at_unix": now - 60}],
                now=now,
            )
        )
        # Same brand/product with Korean particles must still match English duplicate.
        self.assertEqual(
            duplicate_reason(
                {"article_title": "애플이 아이폰18의 사전예약을 시작"},
                [{"article_title": "Apple begins pre-orders for iPhone 18", "uploaded_at_unix": now - 60}],
                now=now,
            ),
            "semantic_topic",
        )

    def test_model_id_canonicalization_and_foldable_flip_generation_matching(self):
        from news.duplicate_guard import _model_identifiers, duplicate_reason

        self.assertEqual(_model_identifiers("Samsung Galaxy S26 pre-orders"), {"s26"})
        self.assertEqual(_model_identifiers("Samsung S26 pre-orders"), {"s26"})
        self.assertEqual(_model_identifiers("AMD Ryzen 9 9900X3D pre-order"), {"9900x3d"})
        self.assertEqual(_model_identifiers("AMD 9900X3D pre-order"), {"9900x3d"})
        self.assertEqual(_model_identifiers("Samsung Galaxy Z Fold 7"), {"fold7"})
        self.assertEqual(_model_identifiers("Fold 7"), {"fold7"})
        self.assertEqual(_model_identifiers("Samsung Galaxy Z Flip 6"), {"flip6"})

        now = 2_000_000_000.0
        # Prefix-canonicalized models match semantically without triggering model conflict.
        self.assertEqual(
            duplicate_reason(
                {"article_title": "Samsung Galaxy S26 pre-orders begin for Korea buyers"},
                [{"article_title": "Korea retail pre-orders open for Samsung S26 flagship", "uploaded_at_unix": now - 60}],
                now=now,
            ),
            "semantic_topic",
        )
        self.assertEqual(
            duplicate_reason(
                {"article_title": "AMD Ryzen 9 9900X3D pre-order sales begin globally"},
                [{"article_title": "Global retail pre-orders open for AMD 9900X3D desktop CPU", "uploaded_at_unix": now - 60}],
                now=now,
            ),
            "semantic_topic",
        )
        # Distinct Fold / Flip generations must NOT merge as duplicates.
        self.assertIsNone(
            duplicate_reason(
                {"article_title": "Samsung Galaxy Z Fold 8 pre-orders begin"},
                [{"article_title": "Samsung Galaxy Z Fold 7 pre-orders begin", "uploaded_at_unix": now - 60}],
                now=now,
            )
        )
        self.assertIsNone(
            duplicate_reason(
                {"article_title": "Samsung Galaxy Z Flip 7 pre-orders begin"},
                [{"article_title": "Samsung Galaxy Z Flip 6 pre-orders begin", "uploaded_at_unix": now - 60}],
                now=now,
            )
        )

    def test_file_lock_retries_permission_error_on_unlink_and_cleans_up_on_write_failure(self):
        from news.duplicate_guard import file_lock

        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / "test.lock"
            real_unlink = Path.unlink
            attempts = {"count": 0}

            def flaky_unlink(self_path, *args, **kwargs):
                if self_path == lock_path and attempts["count"] < 2:
                    attempts["count"] += 1
                    raise PermissionError("transient lock")
                return real_unlink(self_path, *args, **kwargs)

            with patch.object(Path, "unlink", autospec=True, side_effect=flaky_unlink):
                with file_lock(lock_path):
                    self.assertTrue(lock_path.exists())

            self.assertEqual(attempts["count"], 2)
            self.assertFalse(lock_path.exists())

            # If os.write fails after os.open, lock file must be unlinked and not leaked.
            fail_lock = Path(tmp) / "write_fail.lock"
            with patch("news.duplicate_guard.os.write", side_effect=OSError("disk full")):
                with self.assertRaisesRegex(OSError, "disk full"):
                    with file_lock(fail_lock):
                        pass

            self.assertFalse(fail_lock.exists())


class NewsPipelineRound3Tests(unittest.TestCase):
    def _pipeline(self):
        fake_srt = types.ModuleType("srt_equalizer")
        fake_srt.equalize_srt_file = lambda *args, **kwargs: None
        sys.modules.setdefault("srt_equalizer", fake_srt)
        fake_termcolor = types.ModuleType("termcolor")
        fake_termcolor.colored = lambda text, *args, **kwargs: text
        sys.modules.setdefault("termcolor", fake_termcolor)
        fake_ollama = types.ModuleType("ollama")
        fake_ollama.Client = object
        sys.modules.setdefault("ollama", fake_ollama)

        from news_pipeline import NewsPipeline

        config = {
            "enabled": True,
            "max_article_age_hours": 9999,
            "max_candidates_per_source": 3,
            "max_selected_articles": 3,
            "use_llm_scoring": False,
            "sources": ["theverge", "zdnet_korea"],
            "priority_keywords": ["samsung", "iphone", "launch"],
            "scoring_weights": {
                "public_interest": 0.35,
                "realism": 0.30,
                "llm": 0.25,
                "keyword": 0.10,
            },
        }
        pipeline = NewsPipeline(session=Mock(), config=config)
        pipeline.processed_urls = set()
        return pipeline

    def test_attribute_extractors_preserve_nested_quotes(self):
        pipeline = self._pipeline()
        html_doc = """
        <html>
          <head>
            <meta property="og:title" content="Apple's new iPhone 18 'Pro' launches" />
            <meta content='Samsung says "brighter OLED" ships now' property='og:description' />
          </head>
          <body>
            <time datetime="2026-05-01T10:00:00Z" data-note="Editor's pick"></time>
            <span data-quote='He said "faster chip"'>ok</span>
            <a href="https://www.theverge.com/tech/1/apple's-iphone">link1</a>
            <a href='https://www.theverge.com/tech/2/say-"hi"'>link2</a>
            <a href="" title="ignored">empty</a>
          </body>
        </html>
        """

        self.assertEqual(
            pipeline._extract_meta_content(html_doc, "og:title", "property"),
            "Apple's new iPhone 18 'Pro' launches",
        )
        self.assertEqual(
            pipeline._extract_meta_content(html_doc, "og:description", "property"),
            'Samsung says "brighter OLED" ships now',
        )
        self.assertEqual(
            pipeline._extract_tag_attribute(html_doc, "time", "data-note"),
            "Editor's pick",
        )
        self.assertEqual(
            pipeline._extract_tag_attribute(html_doc, "span", "data-quote"),
            'He said "faster chip"',
        )
        self.assertEqual(
            pipeline._extract_anchor_hrefs(html_doc),
            [
                "https://www.theverge.com/tech/1/apple's-iphone",
                'https://www.theverge.com/tech/2/say-"hi"',
            ],
        )

    def test_extract_published_at_returns_empty_on_undated_and_converts_zdnet_kst_to_utc(self):
        pipeline = self._pipeline()

        undated_html = "<html><body><h1>No date here</h1><p>Just body text.</p></body></html>"
        self.assertEqual(pipeline._extract_published_at(undated_html, "theverge"), "")
        self.assertFalse(
            pipeline._looks_like_article(
                title="Samsung launches a brand new flagship phone",
                content="word " * 60,
                summary="A summary with enough length to pass length checks.",
                published_at="",
            )
        )

        zdnet_html = "<html><body><div>모바일 입력 : 2026/05/01 09:30</div></body></html>"
        self.assertEqual(
            pipeline._extract_published_at(zdnet_html, "zdnet_korea"),
            "2026-05-01T00:30:00",
        )
        zdnet_early_kst = "<html><body><div>모바일 입력 : 2026/05/01 00:30</div></body></html>"
        self.assertEqual(
            pipeline._extract_published_at(zdnet_early_kst, "zdnet_korea"),
            "2026-04-30T15:30:00",
        )

    def test_relative_links_and_images_resolve_against_redirected_response_url(self):
        pipeline = self._pipeline()

        class FakeResp:
            def __init__(self, text: str, url=None):
                self.text = text
                self.url = url
                self.status_code = 200

            def raise_for_status(self):
                return None

        # 1. RSS relative links use final redirected response.url
        rss_xml = """<?xml version="1.0"?>
        <rss><channel><item><link>galaxy-xr-launch</link></item></channel></rss>"""
        pipeline._get = Mock(
            return_value=FakeResp(rss_xml, url="https://www.samsungmobilepress.com/articles/feed.xml")
        )
        rss_urls = pipeline._fetch_rss_urls(
            "https://www.samsungmobilepress.com/feed",
            "samsung_mobile_press",
            {"www.samsungmobilepress.com"},
        )
        self.assertEqual(rss_urls, ["https://www.samsungmobilepress.com/articles/galaxy-xr-launch"])

        # Fallback to original request URL when response.url is empty/non-string
        pipeline._get = Mock(return_value=FakeResp(
            """<?xml version="1.0"?><rss><channel><item><link>/articles/fallback-item</link></item></channel></rss>""",
            url=Mock(),
        ))
        fallback_urls = pipeline._fetch_rss_urls(
            "https://www.samsungmobilepress.com/feed",
            "samsung_mobile_press",
            {"www.samsungmobilepress.com"},
        )
        self.assertEqual(fallback_urls, ["https://www.samsungmobilepress.com/articles/fallback-item"])

        # 2. Homepage relative anchors use final redirected response.url
        pipeline._get = Mock(
            return_value=FakeResp(
                '<a href="galaxy-s27-launch">Story</a>',
                url="https://www.samsungmobilepress.com/articles/index.html",
            )
        )
        home_urls = pipeline._extract_candidate_urls_from_homepage(
            "samsung_mobile_press",
            "https://www.samsungmobilepress.com/",
            {"www.samsungmobilepress.com"},
        )
        self.assertEqual(home_urls, ["https://www.samsungmobilepress.com/articles/galaxy-s27-launch"])

        # 3. Article relative og:image uses final redirected response.url
        article_html = """
        <html>
          <head>
            <meta property="og:title" content="Samsung launches Galaxy OLED phone" />
            <meta property="article:published_time" content="2026-05-01T10:00:00Z" />
            <meta property="og:description" content="Samsung unveils a brighter OLED smartphone for consumers." />
            <meta property="og:image" content="hero.jpg" />
          </head>
          <body>
            <article>
              <p>Samsung launched a new Galaxy smartphone with an upgraded OLED display and larger battery for everyday users.</p>
              <p>The company confirmed consumer retail availability this year along with faster charging and camera improvements.</p>
              <p>Analysts noted the new display hardware brings higher brightness and lower power draw in mainstream devices.</p>
              <p>Preorders begin next week across major markets with competitive pricing for flagship buyers.</p>
            </article>
          </body>
        </html>
        """
        pipeline._get = Mock(
            return_value=FakeResp(
                article_html,
                url="https://www.theverge.com/2026/5/1/galaxy-oled/index.html",
            )
        )
        article = pipeline._fetch_article("theverge", "https://www.theverge.com/short-redirect")
        self.assertIsNotNone(article)
        self.assertEqual(
            article.image_url,
            "https://www.theverge.com/2026/5/1/galaxy-oled/hero.jpg",
        )


class ArchiveRound3Tests(unittest.TestCase):
    def test_prune_daily_top_articles_falls_back_when_fetched_at_is_invalid_date(self):
        from news.archive import archive_articles, prune_daily_top_articles

        for keep_ties in (True, False):
            with self.subTest(keep_ties=keep_ties), tempfile.TemporaryDirectory() as tmp:
                db_path = Path(tmp) / "archive.sqlite3"
                archive_articles(
                    [
                        {
                            "id": "a1",
                            "title": "Top GPU story",
                            "url": "https://example.com/1",
                            "fetched_at": "2026-07-01T00:00:00+00:00",
                            "shorts_score": 95,
                        },
                        {
                            "id": "a2",
                            "title": "Mid GPU story",
                            "url": "https://example.com/2",
                            "fetched_at": "2026-07-01T00:00:00+00:00",
                            "shorts_score": 80,
                        },
                        {
                            "id": "a3",
                            "title": "Low GPU story",
                            "url": "https://example.com/3",
                            "fetched_at": "2026-07-01T00:00:00+00:00",
                            "shorts_score": 40,
                        },
                    ],
                    db_path=db_path,
                )
                con = sqlite3.connect(db_path)
                try:
                    # Simulate non-empty unparseable fetched_at strings; SQLite date() returns NULL on them.
                    con.execute("UPDATE articles SET fetched_at = 'not-a-valid-date'")
                    con.commit()
                finally:
                    con.close()

                deleted = prune_daily_top_articles(per_day_limit=2, keep_ties=keep_ties, db_path=db_path)

                con = sqlite3.connect(db_path)
                try:
                    remaining_ids = [
                        row[0]
                        for row in con.execute("SELECT id FROM articles ORDER BY shorts_score DESC").fetchall()
                    ]
                finally:
                    con.close()

                self.assertEqual(deleted, 1)
                self.assertEqual(remaining_ids, ["a1", "a2"])


if __name__ == "__main__":
    unittest.main()
