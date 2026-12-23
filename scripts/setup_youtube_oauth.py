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
from youtube_api.auth import (  # noqa: E402
    CLIENT_SECRET_PATH,
    DEFAULT_SCOPES,
    TOKEN_PATH,
    get_credentials,
    print_token_status,
    save_credentials,
    youtube_data_service,
)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    print("YouTube OAuth setup for MoneyPrinterV2")
    print("Required OAuth scopes:")
    for scope in DEFAULT_SCOPES:
        print(f"- {scope}")
    print(f"\nClient secret path: {CLIENT_SECRET_PATH}")

    if not CLIENT_SECRET_PATH.exists():
        print("\nMissing client secret JSON.")
        print("Create a Google Cloud OAuth Desktop client and save the downloaded JSON here:")
        print(f"  {CLIENT_SECRET_PATH}")
        print("\nThen rerun:")
        print("  PYTHONPATH=src venv/bin/python scripts/setup_youtube_oauth.py")
        return 2

    creds = get_credentials(interactive=True, persist=False)
    print("\nOAuth completed. Verifying channel identity before saving token...")
    youtube = youtube_data_service(creds)
    response = youtube.channels().list(part="id,snippet", mine=True).execute()
    items = response.get("items", []) if isinstance(response, dict) else []
    if not isinstance(items, list):
        items = []
    compact = [
        {
            "id": item.get("id"),
            "title": (item.get("snippet") or {}).get("title"),
            "customUrl": (item.get("snippet") or {}).get("customUrl"),
        }
        for item in items
        if isinstance(item, dict)
    ]
    print(json.dumps({"channels": compact}, ensure_ascii=False, indent=2))

    active_ids = {item.get("id") for item in items if isinstance(item, dict) and item.get("id")}
    channel_config = get_youtube_channel_config()
    expected_channel_id = (
        os.getenv("EXPECTED_YOUTUBE_CHANNEL_ID", "").strip()
        or str(channel_config.get("id") or "").strip()
    )
    expected_channel_name = channel_config["name"]
    if not active_ids:
        print("\nERROR: OAuth succeeded, but no YouTube channel was returned for this account.")
        return 3
    if expected_channel_id and expected_channel_id not in active_ids:
        try:
            TOKEN_PATH.unlink(missing_ok=True)
        except OSError as exc:
            print(f"\nWARNING: Could not remove mismatched token at {TOKEN_PATH}: {exc}")
        print(
            "\nWARNING: OAuth succeeded, but the authorized channel does not match "
            f"the configured channel ({expected_channel_id})."
        )
        print(f"Did not persist mismatched OAuth token ({TOKEN_PATH}). Re-run OAuth with the right channel.")
        return 3

    save_credentials(creds)
    if expected_channel_id:
        print(f"\nOK: Authorized channel matches configured channel {expected_channel_name}.")
    else:
        print("\nOK: OAuth succeeded. Set YOUTUBE_CHANNEL_ID to enforce channel identity checks.")
    print_token_status()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
