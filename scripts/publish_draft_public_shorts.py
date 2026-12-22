from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

import _bootstrap  # noqa: F401
from selenium.webdriver.common.by import By

from classes.YouTube import YouTube
from config import get_youtube_channel_config
from news.duplicate_guard import atomic_write_json
from project_paths import project_root, youtube_firefox_profile
from youtube_studio import PUBLIC_PUBLISH_LABELS
from youtube_studio import capture_video_url
from youtube_studio import clean_title
from youtube_studio import click_publish_or_done
from youtube_studio import go_to_visibility_step
from youtube_studio import is_hex_uuid_title
from youtube_studio import open_first_draft
from youtube_studio import select_visibility_radio
from youtube_studio import studio_channel_url
from youtube_studio import verify_expected_studio_channel

ROOT = project_root()
PROFILE = youtube_firefox_profile()
OUT = ROOT / ".mp" / "batch_top5"
RESULTS = OUT / "publish_manifest_public.json"
REVIEWED_MANIFEST = OUT / "manifest.json"
SCREEN_DIR = OUT / "publish_screens"

VISIBILITY = "public"


def _is_reviewed_manifest_item(item: dict) -> bool:
    if not isinstance(item, dict):
        return False
    if item.get("placeholder_visuals_used") is True:
        return False
    return (
        item.get("review_quality_pass") is True
        and item.get("structure_quality_pass") is True
        and item.get("overall_quality_pass") is True
    )


def load_reviewed_draft_titles(manifest_path: Path) -> set[str]:
    if not manifest_path.exists():
        raise RuntimeError(
            f"Refusing to publish drafts publicly without reviewed manifest: {manifest_path}"
        )
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise RuntimeError(
            f"Reviewed manifest must contain a JSON list: {manifest_path}"
        )

    approved_titles: set[str] = set()
    for item in data:
        if not _is_reviewed_manifest_item(item):
            continue
        metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
        cleaned = clean_title(str(metadata.get("title") or ""))
        if cleaned and not is_hex_uuid_title(cleaned):
            approved_titles.add(cleaned)

    if not approved_titles:
        raise RuntimeError(
            f"Refusing to publish drafts publicly: no quality-approved titles found in {manifest_path}"
        )
    return approved_titles


def validate_draft_for_public_publish(title: str, approved_titles: set[str]) -> str:
    raw = str(title or "").strip()
    if not raw or is_hex_uuid_title(raw):
        raise RuntimeError(
            f"Refusing to publish drafts publicly with empty or UUID title: {raw!r}"
        )
    cleaned = clean_title(raw)
    if not cleaned:
        raise RuntimeError(
            f"Refusing to publish drafts publicly with unsafe title: {raw!r}"
        )
    if cleaned not in approved_titles:
        raise RuntimeError(
            f"Refusing to publish drafts publicly: draft title is not in reviewed manifest ({cleaned!r})"
        )
    return cleaned


def read_opened_draft_title(driver) -> str | None:
    """Best-effort read of the opened Studio edit dialog title textbox."""
    selectors = (
        (By.CSS_SELECTOR, "ytcp-video-title #textbox, ytcp-video-title [contenteditable='true']"),
        (By.ID, "textbox"),
    )
    for by, selector in selectors:
        try:
            elements = driver.find_elements(by, selector)
        except Exception:
            continue
        if not elements:
            continue
        element = elements[0]
        raw_text = getattr(element, "text", "")
        text = re.sub(r"\s+", " ", raw_text).strip() if isinstance(raw_text, str) else ""
        if not text:
            try:
                script_text = driver.execute_script(
                    "return (arguments[0].innerText || arguments[0].textContent || '').trim();",
                    element,
                )
            except Exception:
                script_text = ""
            if isinstance(script_text, str):
                text = re.sub(r"\s+", " ", script_text).strip()
        if text:
            return text
    return None


def main() -> int:
    if os.environ.get("ALLOW_PUBLIC_UPLOAD", "").strip().lower() not in {"1", "true", "yes"}:
        raise SystemExit("Refusing to publish drafts publicly without ALLOW_PUBLIC_UPLOAD=1")

    SCREEN_DIR.mkdir(parents=True, exist_ok=True)

    manifest_path = Path(
        os.environ.get("PUBLISH_REVIEWED_MANIFEST", str(REVIEWED_MANIFEST))
    )
    approved_titles = load_reviewed_draft_titles(manifest_path)

    print("PUBLISH_DRAFTS_PUBLIC_START", flush=True)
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

            validated_title = validate_draft_for_public_publish(title, approved_titles)
            print(f"PUBLISH_{idx}_OPENED|title={validated_title}", flush=True)
            time.sleep(8)
            opened_title = read_opened_draft_title(d)
            if opened_title is not None:
                opened_validated = validate_draft_for_public_publish(opened_title, approved_titles)
                if opened_validated != validated_title:
                    raise RuntimeError(
                        f"Opened draft title mismatch: row={validated_title!r}, dialog={opened_validated!r}"
                    )
            if not go_to_visibility_step(d, VISIBILITY, max_steps=5):
                raise RuntimeError("Could not reach visibility step")

            url = capture_video_url(d)
            ok = select_visibility_radio(d, VISIBILITY)
            print(f"PUBLISH_{idx}_PUBLIC_SELECTED={ok}|url={url}", flush=True)
            if not ok:
                raise RuntimeError("Public radio did not select")

            screenshot = str(SCREEN_DIR / f"before_public_save_{idx}.png")
            d.save_screenshot(screenshot)
            time.sleep(1)
            if not click_publish_or_done(
                d,
                "PUBLISH",
                retry_delay=1,
                attempts=1,
                allowed_labels=PUBLIC_PUBLISH_LABELS,
            ):
                raise RuntimeError("Could not click Publish/Save/Done")

            time.sleep(10)
            published_url = capture_video_url(d) or url
            if not published_url:
                raise RuntimeError("Could not verify published public video URL")
            result = {
                "sequence": idx,
                "title": validated_title,
                "url": published_url,
                "visibility": VISIBILITY,
                "screenshot": screenshot,
            }
            results.append(result)
            atomic_write_json(RESULTS, results)
            print(f"PUBLISH_{idx}_SAVED|url={published_url}", flush=True)
            d.get(f"{channel_url}/videos/short")
            time.sleep(12)

    finally:
        try:
            d.quit()
        except Exception:
            pass

    print("PUBLISH_DRAFTS_PUBLIC_DONE", flush=True)
    print("PUBLISH_MANIFEST=", str(RESULTS), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
