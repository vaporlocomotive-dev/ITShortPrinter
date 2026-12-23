from __future__ import annotations

import time

import _bootstrap  # noqa: F401
from classes.YouTube import YouTube
from config import get_youtube_channel_config
from news.duplicate_guard import atomic_write_json
from project_paths import project_root, youtube_firefox_profile
from youtube_studio import capture_video_url
from youtube_studio import clean_title
from youtube_studio import click_publish_or_done
from youtube_studio import go_to_visibility_step
from youtube_studio import is_hex_uuid_title
from youtube_studio import open_first_draft
from youtube_studio import read_opened_draft_title
from youtube_studio import select_visibility_radio
from youtube_studio import studio_channel_url
from youtube_studio import verify_expected_studio_channel

ROOT = project_root()
PROFILE = youtube_firefox_profile()
OUT = ROOT / ".mp" / "batch_top5"
RESULTS = OUT / "publish_manifest.json"
SCREEN_DIR = OUT / "publish_screens"

VISIBILITY = "unlisted"


def publish_opened_draft(driver, idx: int, title: str) -> dict:
    raw = str(title or "").strip()
    cleaned = clean_title(raw)
    if not raw or not cleaned or is_hex_uuid_title(raw):
        raise RuntimeError(f"Refusing to publish draft with empty or UUID title: {raw!r}")

    print(f"PUBLISH_{idx}_OPENED|title={cleaned}", flush=True)
    time.sleep(8)
    opened_title = read_opened_draft_title(driver)
    if opened_title is not None and clean_title(opened_title) != cleaned:
        raise RuntimeError(
            f"Opened draft title mismatch: row={cleaned!r}, dialog={opened_title!r}"
        )
    if not go_to_visibility_step(driver, VISIBILITY, max_steps=4):
        raise RuntimeError("Could not reach visibility step")

    url = capture_video_url(driver)
    ok = select_visibility_radio(driver, VISIBILITY)
    print(f"PUBLISH_{idx}_UNLISTED_SELECTED={ok}|url={url}", flush=True)
    if not ok:
        raise RuntimeError("Unlisted radio did not select")

    SCREEN_DIR.mkdir(parents=True, exist_ok=True)
    screenshot = str(SCREEN_DIR / f"before_save_{idx}.png")
    driver.save_screenshot(screenshot)
    if not click_publish_or_done(driver, "SAVE", retry_delay=2, attempts=2):
        raise RuntimeError("Could not click Save/Done")

    time.sleep(8)
    published_url = capture_video_url(driver) or url
    if not published_url:
        raise RuntimeError("Could not verify saved unlisted video URL")
    return {
        "sequence": idx,
        "title": cleaned,
        "url": published_url,
        "visibility": VISIBILITY,
        "screenshot": screenshot,
    }


def main() -> int:
    SCREEN_DIR.mkdir(parents=True, exist_ok=True)
    print("PUBLISH_DRAFTS_START", flush=True)
    channel_config = get_youtube_channel_config()
    if not channel_config["id"]:
        raise RuntimeError("YOUTUBE_CHANNEL_ID is required before publishing drafts")

    y = YouTube(channel_config["slug"], channel_config["name"], PROFILE, "Korean IT News", "Korean")
    d = y.browser
    results = []

    try:
        d.set_page_load_timeout(180)
        channel_url = studio_channel_url(channel_config["id"])
        d.get(f"{channel_url}/videos/short")
        time.sleep(15)
        print("LIST_READY_TITLE=", d.title, flush=True)
        verify_expected_studio_channel(d, channel_config["id"], channel_config["name"])

        for idx in range(1, 6):
            title = open_first_draft(d)
            if not title:
                print("NO_MORE_DRAFTS", flush=True)
                break

            result = publish_opened_draft(d, idx, title)
            results.append(result)
            atomic_write_json(RESULTS, results)
            print(f"PUBLISH_{idx}_SAVED|url={result['url']}", flush=True)
            d.get(f"{channel_url}/videos/short")
            time.sleep(12)

    finally:
        try:
            d.quit()
        except Exception:
            pass
        y.browser = None

    print("PUBLISH_DRAFTS_DONE", flush=True)
    print("PUBLISH_MANIFEST=", str(RESULTS), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
