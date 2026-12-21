#!/usr/bin/env python3
import argparse
import dataclasses
import os
import sys


ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")

if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from cache import get_latest_news_candidates
from cache import mark_news_processed
from classes.Tts import TTS
from classes.YouTube import YouTube
from news_pipeline import NewsArticle


def format_korean_date(raw_value: str) -> str:
    date_value = str(raw_value or "")[:10]
    if len(date_value) == 10 and date_value[4] == "-" and date_value[7] == "-":
        year, month, day = date_value.split("-")
        try:
            year_int = int(year)
            month_int = int(month)
            day_int = int(day)
        except ValueError:
            return "최근"
        if 1 <= month_int <= 12 and 1 <= day_int <= 31:
            return f"{year_int}년 {month_int}월 {day_int}일"
    return "최근"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Render a Korean local Short from cached news with Korean voice and subtitles."
    )
    parser.add_argument(
        "--article-index",
        type=int,
        default=2,
        help="1-based index from cached ranked news candidates.",
    )
    return parser.parse_args(argv)


def _build_news_article(raw_article: dict) -> NewsArticle:
    allowed_fields = {field.name for field in dataclasses.fields(NewsArticle)}
    filtered = {
        key: value
        for key, value in raw_article.items()
        if key in allowed_fields
    }
    defaults = {
        "source": "",
        "url": "",
        "title": "",
        "published_at": "",
        "summary": "",
        "content": "",
        "score": 0,
    }
    for key, default_value in defaults.items():
        if key not in filtered:
            filtered[key] = default_value
    return NewsArticle(**filtered)


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    args = parse_args(argv)
    cached_articles = get_latest_news_candidates()
    if not cached_articles:
        print("No cached articles found in .mp/news.json.")
        return 1
    if args.article_index < 1 or args.article_index > len(cached_articles):
        print(f"Invalid --article-index. Available range: 1-{len(cached_articles)}")
        return 1

    article = _build_news_article(cached_articles[args.article_index - 1])
    published_date = format_korean_date(article.published_at)
    print(f"Selected article: {article.title}")
    print(article.url)
    print(f"Published date: {published_date}")

    youtube = YouTube.for_local_generation(
        niche="IT device news",
        language="Korean",
    )
    tts = TTS()
    video_path = youtube.generate_video_from_news(tts, article)
    youtube.video_path = os.path.abspath(video_path)
    mark_news_processed(article.url)

    title = (getattr(youtube, "metadata", None) or {}).get("title") or article.title
    print(f"Generated Korean news short: {youtube.video_path}")
    print(f"Title: {title}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
