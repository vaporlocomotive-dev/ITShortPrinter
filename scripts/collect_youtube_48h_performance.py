#!/usr/bin/env python3
"""Collect one idempotent performance snapshot after each Short reaches 48 hours."""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from config import get_youtube_channel_config  # noqa: E402
from youtube_api.feedback import (  # noqa: E402
    analytics_date_window,
    infer_topic_bucket_from_title,
    load_json,
    merge_48h_snapshots,
    query_analytics_or_pending,
    require_expected_channel,
    write_json_atomic,
)

DEFAULT_OUTPUT = PROJECT_ROOT / "data" / "youtube_48h_performance.json"


def _parse_utc(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _live_inputs(
    max_videos: int,
    *,
    existing: Iterable[dict[str, Any]] | None = None,
    now: datetime | None = None,
    eligibility_hours: float = 48.0,
    maximum_age_hours: float = 72.0,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Read Data/Analytics APIs only; deliberately imports no uploader module."""
    from youtube_api.auth import get_credentials, youtube_analytics_service, youtube_data_service

    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    today_iso = now_utc.date().isoformat()
    existing_rows = [row for row in (existing or []) if isinstance(row, dict)]
    pending_ids = {
        str(row.get("video_id") or "").strip()
        for row in existing_rows
        if row.get("status") == "analytics_pending"
    }
    captured_ids = {
        str(row.get("video_id") or "").strip()
        for row in existing_rows
        if row.get("status") == "captured"
    }

    credentials = get_credentials(interactive=False)
    youtube = youtube_data_service(credentials)
    analytics_service = youtube_analytics_service(credentials)
    channel_response = youtube.channels().list(part="id,contentDetails", mine=True).execute()
    channels = channel_response.get("items", [])
    if not channels:
        raise RuntimeError("Authorized account returned no YouTube channel.")
    expected_channel_id = (
        os.getenv("EXPECTED_YOUTUBE_CHANNEL_ID", "").strip()
        or get_youtube_channel_config()["id"]
    )
    matched_channel = next(
        (ch for ch in channels if expected_channel_id and ch.get("id") == expected_channel_id),
        channels[0],
    )
    require_expected_channel(matched_channel.get("id", ""), expected_channel_id)
    playlist_id = (
        matched_channel.get("contentDetails", {})
        .get("relatedPlaylists", {})
        .get("uploads")
    )
    if not playlist_id:
        return [], {}
    playlist = youtube.playlistItems().list(
        part="contentDetails", playlistId=playlist_id, maxResults=min(max_videos, 50)
    ).execute()
    ids = [item.get("contentDetails", {}).get("videoId") for item in playlist.get("items", [])]
    ids = [video_id for video_id in ids if video_id]
    if not ids:
        return [], {}
    response = youtube.videos().list(part="id,snippet,statistics", id=",".join(ids)).execute()
    videos = []
    analytics: dict[str, dict[str, Any]] = {}
    for item in response.get("items", []):
        video_id = str(item.get("id") or "").strip()
        snippet = item.get("snippet", {})
        stats = item.get("statistics", {})
        published_at = snippet.get("publishedAt")
        published_dt = _parse_utc(published_at)
        if not video_id or published_dt is None:
            continue
        videos.append({
            "video_id": video_id,
            "title": snippet.get("title", ""),
            "published_at": published_at,
            "topic_bucket": infer_topic_bucket_from_title(snippet.get("title", "")),
            "views": stats.get("viewCount", 0),
            "likes": stats.get("likeCount", 0),
            "comments": stats.get("commentCount", 0),
        })
        age_hours = (now_utc - published_dt).total_seconds() / 3600.0
        is_pending = video_id in pending_ids
        is_captured = video_id in captured_ids
        in_window = eligibility_hours <= age_hours <= maximum_age_hours
        if is_captured or (not in_window and not is_pending):
            continue
        published_date, target_date = analytics_date_window(published_at)
        if target_date > today_iso:
            continue
        report = query_analytics_or_pending(lambda: analytics_service.reports().query(
            ids="channel==MINE",
            startDate=published_date,
            endDate=target_date,
            metrics="averageViewDuration,averageViewPercentage",
            dimensions="video",
            filters=f"video=={video_id}",
            maxResults=1,
        ).execute())
        rows = report.get("rows", [])
        if rows:
            headers = [header.get("name") for header in report.get("columnHeaders", [])]
            analytics[video_id] = dict(zip(headers, rows[0]))
    return videos, analytics


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only, idempotent YouTube 48-hour snapshot collector.")
    parser.add_argument("--fixture", type=Path, help="Local JSON with videos and analytics; skips OAuth/API calls.")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="Snapshot JSON state path.")
    parser.add_argument("--now", help="UTC ISO timestamp override for deterministic fixture runs.")
    parser.add_argument("--max-videos", type=int, default=50, help="Bounded recent-video API limit (1-50).")
    args = parser.parse_args(argv)

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    if args.now:
        now = _parse_utc(args.now)
        if now is None:
            parser.error("--now must be a valid ISO-8601 timestamp")
    else:
        now = datetime.now(timezone.utc)
    try:
        existing = load_json(args.output, [], strict=True)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        parser.error(f"Failed to read existing output state {args.output}: {exc}")
    if not isinstance(existing, list):
        parser.error(f"Existing output state must be a JSON array: {args.output}")

    if args.fixture:
        if not args.fixture.exists():
            parser.error(f"Fixture file not found: {args.fixture}")
        try:
            fixture = load_json(args.fixture, {}, strict=True)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            parser.error(f"Failed to read fixture {args.fixture}: {exc}")
        if not isinstance(fixture, dict):
            parser.error("fixture must be a JSON object")
        videos = fixture.get("videos", [])
        analytics = fixture.get("analytics", {})
        if not isinstance(videos, list):
            parser.error("fixture videos must be a list")
        if not isinstance(analytics, dict):
            parser.error("fixture analytics must be an object")
    else:
        videos, analytics = _live_inputs(
            max(1, min(50, args.max_videos)),
            existing=existing,
            now=now,
        )
    merged = merge_48h_snapshots(existing, videos, analytics, now=now)
    write_json_atomic(args.output, merged)
    status = {
        "ok": True,
        "output": str(args.output),
        "records": len(merged),
        "captured": sum(row.get("status") == "captured" for row in merged),
        "analytics_pending": sum(row.get("status") == "analytics_pending" for row in merged),
    }
    print(json.dumps(status, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
