#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from config import get_youtube_channel_config  # noqa: E402
from youtube_api.auth import READONLY_SCOPES, get_credentials, token_status, youtube_analytics_service, youtube_data_service  # noqa: E402


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    print(json.dumps({"oauth_status": token_status()}, ensure_ascii=False, indent=2))
    creds = get_credentials(scopes=READONLY_SCOPES, interactive=False)

    youtube = youtube_data_service(creds)
    channels = youtube.channels().list(part="id,snippet,statistics,contentDetails", mine=True).execute()
    raw_items = channels.get("items", []) if isinstance(channels, dict) else []
    items = [item for item in raw_items if isinstance(item, dict)] if isinstance(raw_items, list) else []
    compact_channels = []
    for item in items:
        snippet = item.get("snippet") if isinstance(item.get("snippet"), dict) else {}
        content_details = item.get("contentDetails") if isinstance(item.get("contentDetails"), dict) else {}
        related = content_details.get("relatedPlaylists") if isinstance(content_details.get("relatedPlaylists"), dict) else {}
        compact_channels.append(
            {
                "id": item.get("id"),
                "title": snippet.get("title"),
                "customUrl": snippet.get("customUrl"),
                "statistics": item.get("statistics", {}) if isinstance(item.get("statistics"), dict) else {},
                "uploads_playlist": related.get("uploads"),
            }
        )
    print(json.dumps({"channels": compact_channels}, ensure_ascii=False, indent=2))

    if not items:
        print("WARNING: No YouTube channel returned for authorized account.")
        return 2

    active_ids = {item.get("id") for item in items}
    expected_channel_id = (
        os.getenv("EXPECTED_YOUTUBE_CHANNEL_ID", "").strip()
        or get_youtube_channel_config()["id"]
    )
    if expected_channel_id and expected_channel_id not in active_ids:
        print(f"WARNING: Expected channel id not found: {expected_channel_id}")
        return 3

    analytics = youtube_analytics_service(creds)
    # Minimal Analytics smoke query: last 7 complete days is handled by YouTube if data exists.
    # Keep metrics low and non-monetary for read-only validation.
    from datetime import datetime, timedelta, timezone

    end_date = datetime.now(timezone.utc).date() - timedelta(days=1)
    start_date = end_date - timedelta(days=6)
    report = analytics.reports().query(
        ids="channel==MINE",
        startDate=start_date.isoformat(),
        endDate=end_date.isoformat(),
        metrics="views,estimatedMinutesWatched,averageViewDuration,subscribersGained",
        dimensions="day",
        sort="day",
    ).execute()
    print(json.dumps({"analytics_smoke_report": report}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
