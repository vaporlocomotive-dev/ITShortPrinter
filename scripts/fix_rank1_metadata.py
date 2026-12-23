from __future__ import annotations

import argparse
import json
import os
import re
import time
from pathlib import Path

import _bootstrap  # noqa: F401
from classes.YouTube import YouTube
from config import get_youtube_channel_config
from news.duplicate_guard import atomic_write_json
from project_paths import project_root, youtube_firefox_profile
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from youtube_studio import (
    clean_description,
    clean_title,
    click_js,
    is_hex_uuid_title,
    set_textbox,
    studio_channel_url,
    verify_expected_studio_channel,
    visible,
)

ROOT = project_root()
PROFILE = youtube_firefox_profile()
MANIFEST = ROOT / ".mp" / "batch_top5" / "manifest.json"
VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,32}$")


def resolve_video_id(cli_video_id: str | None = None) -> str:
    video_id = (cli_video_id or os.environ.get("VIDEO_ID", "")).strip()
    if not video_id:
        raise ValueError("A target YouTube video ID is required via --video-id or VIDEO_ID")
    if not VIDEO_ID_RE.fullmatch(video_id):
        raise ValueError(f"Invalid YouTube video ID format: {video_id!r}")
    return video_id


def load_safe_metadata(manifest_path: Path, item_index: int = 0) -> tuple[str, str]:
    items = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(items, list) or not (0 <= item_index < len(items)):
        raise ValueError(f"Manifest {manifest_path} does not contain item index {item_index}")
    item = items[item_index]
    if not isinstance(item, dict):
        raise ValueError(f"Manifest {manifest_path} item #{item_index} is not an object")
    metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
    raw_title = str(metadata.get("title") or item.get("article_title") or "").strip()
    if not raw_title or is_hex_uuid_title(raw_title):
        raise ValueError(f"Refusing to apply empty or UUID/hex title: {raw_title!r}")
    title = clean_title(raw_title)
    if not title:
        raise ValueError(f"Refusing to apply unsafe title: {raw_title!r}")
    desc = clean_description(str(metadata.get("description") or ""))
    return title, desc


def click_save(d) -> bool:
    buttons = []
    for _ in range(10):
        buttons = []
        buttons.extend(d.find_elements(By.ID, "save-button"))
        buttons.extend(
            [
                b
                for b in d.find_elements(
                    By.CSS_SELECTOR, "ytcp-button, tp-yt-paper-button, button"
                )
                if b.text.strip() in ("저장", "Save")
            ]
        )
        for b in buttons:
            if (
                visible(b)
                and b.get_attribute("aria-disabled") != "true"
                and b.get_attribute("disabled") is None
            ):
                click_js(d, b)
                return True
        time.sleep(1)
    print(
        "SAVE_DEBUG=",
        [
            (
                b.get_attribute("id"),
                b.text,
                b.get_attribute("aria-disabled"),
                b.get_attribute("disabled"),
            )
            for b in buttons
        ],
        flush=True,
    )
    return False


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Update YouTube Studio metadata for an explicit video ID from a manifest."
    )
    parser.add_argument("--video-id", help="Explicit YouTube video ID (or set VIDEO_ID env var).")
    parser.add_argument("--manifest", type=Path, default=MANIFEST, help="Manifest JSON path.")
    parser.add_argument("--index", type=int, default=0, help="0-based manifest item index.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    video_id = resolve_video_id(args.video_id)
    title, desc = load_safe_metadata(args.manifest, item_index=args.index)
    output_dir = args.manifest.parent
    output_dir.mkdir(parents=True, exist_ok=True)
    out_path = output_dir / "fix_rank1_metadata_result.json"
    screenshot_path = output_dir / "rank1_metadata_fixed.png"

    print("FIX_VIDEO_ID=", video_id, flush=True)
    print("FIX_TITLE=", title, flush=True)

    channel_config = get_youtube_channel_config()
    expected_channel_id = (
        os.environ.get("EXPECTED_YOUTUBE_CHANNEL_ID", "").strip()
        or str(channel_config.get("id") or "").strip()
    )
    expected_channel_name = str(channel_config.get("name") or "").strip()
    if not expected_channel_id and not expected_channel_name:
        raise RuntimeError(
            "YOUTUBE_CHANNEL_ID, EXPECTED_YOUTUBE_CHANNEL_ID, or YOUTUBE_CHANNEL_NAME is required before editing Studio metadata"
        )

    y = YouTube(channel_config["slug"], expected_channel_name, PROFILE, "Korean IT News", "Korean")
    d = y.browser
    try:
        d.set_page_load_timeout(180)
        d.get(studio_channel_url(expected_channel_id))
        time.sleep(8)
        verify_expected_studio_channel(d, expected_channel_id, expected_channel_name)

        d.get(f"https://studio.youtube.com/video/{video_id}/edit")
        WebDriverWait(d, 180).until(lambda drv: len(drv.find_elements(By.ID, "textbox")) >= 2)
        time.sleep(8)
        textboxes = d.find_elements(By.ID, "textbox")
        set_textbox(textboxes[0], title)
        if desc:
            set_textbox(textboxes[-1], desc)
        if not click_save(d):
            raise RuntimeError("Could not save metadata")
        time.sleep(8)
        d.save_screenshot(str(screenshot_path))
        result = {
            "video_id": video_id,
            "url": f"https://youtube.com/shorts/{video_id}",
            "title": title,
            "description": desc,
            "saved": True,
        }
        atomic_write_json(out_path, result)
    finally:
        y.browser = None
        try:
            d.quit()
        except Exception:
            pass
    print("FIX_METADATA_DONE=", out_path, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
