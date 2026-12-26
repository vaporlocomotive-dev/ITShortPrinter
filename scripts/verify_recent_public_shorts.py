from __future__ import annotations

import json
import os
import re
import time

import _bootstrap  # noqa: F401
from classes.YouTube import YouTube
from config import get_youtube_channel_config
from news.duplicate_guard import atomic_write_json
from project_paths import project_root, youtube_firefox_profile
from selenium.webdriver.common.by import By
from youtube_studio import studio_channel_url, verify_expected_studio_channel

ROOT = project_root()
PROFILE = youtube_firefox_profile()
OUT = ROOT / '.mp' / 'batch_top5'
VERIFY = OUT / 'verify_public_manifest.json'
SCREEN = OUT / 'verify_public_list.png'


_PUBLIC_LABEL_RE = re.compile(r"(?<!비)(?<!일부\s)(?<!일부)공개|\bPublic\b")


def _body_has_public(body: str) -> bool:
    return bool(_PUBLIC_LABEL_RE.search(body or ""))


def _load_expected_urls() -> list[str]:
    expected_urls: list[str] = []
    for p in (OUT / 'publish_manifest_public.json', OUT / 'upload_manifest_public.json'):
        if not p.exists():
            continue
        try:
            data = json.loads(p.read_text(encoding='utf-8'))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            print(f'SKIP_UNREADABLE_MANIFEST|path={p}|error={exc}', flush=True)
            continue
        if not isinstance(data, list):
            continue
        for item in data:
            if not isinstance(item, dict):
                continue
            url = item.get('url') or item.get('uploaded_url')
            if url:
                expected_urls.append(url)
    # unique preserve order
    seen: set[str] = set()
    return [u for u in expected_urls if not (u in seen or seen.add(u))]


def main() -> dict:
    OUT.mkdir(parents=True, exist_ok=True)
    expected_urls = _load_expected_urls()
    print('EXPECTED_URLS=', expected_urls, flush=True)

    channel_config = get_youtube_channel_config()
    expected_channel_id = (
        os.getenv('EXPECTED_YOUTUBE_CHANNEL_ID', '').strip()
        or (channel_config.get('id') or '').strip()
    )
    expected_channel_name = (channel_config.get('name') or '').strip()
    if not expected_channel_id:
        raise RuntimeError(
            'YOUTUBE_CHANNEL_ID or EXPECTED_YOUTUBE_CHANNEL_ID is required to verify public Shorts.'
        )

    y = YouTube(
        channel_config.get('slug', ''),
        expected_channel_name,
        PROFILE,
        'Korean IT News',
        'Korean',
    )
    d = y.browser
    result: dict = {}
    try:
        d.set_page_load_timeout(180)
        d.get(f'{studio_channel_url(expected_channel_id)}/videos/short')
        time.sleep(18)
        verify_expected_studio_channel(d, expected_channel_id, expected_channel_name)
        body = d.find_element(By.TAG_NAME, 'body').text
        active_expected_channel = True
        body_has_public = _body_has_public(body)
        print('ACTIVE_EXPECTED_CHANNEL=', active_expected_channel, flush=True)
        print('BODY_HAS_DRAFT=', ('초안' in body or 'Draft' in body), flush=True)
        print('BODY_HAS_PUBLIC=', body_has_public, flush=True)
        rows = []
        for i, row in enumerate(d.find_elements(By.TAG_NAME, 'ytcp-video-row')[:12], 1):
            text = row.text
            hrefs = []
            for a in row.find_elements(By.TAG_NAME, 'a'):
                h = a.get_attribute('href')
                if h:
                    hrefs.append(h)
            rows.append({'index': i, 'text': text, 'hrefs': hrefs})
            print(f'ROW_{i}=', text.replace('\n', ' | ')[:500], flush=True)
            print(f'ROW_{i}_HREFS=', hrefs, flush=True)
        d.save_screenshot(str(SCREEN))
        result = {
            'expected_urls': expected_urls,
            'active_expected_channel': active_expected_channel,
            'body_has_draft': ('초안' in body or 'Draft' in body),
            'body_has_public': body_has_public,
            'rows': rows,
            'screenshot': str(SCREEN),
        }
        atomic_write_json(VERIFY, result)
    finally:
        y.browser = None
        try:
            d.quit()
        except Exception:
            pass
    print('VERIFY_MANIFEST=', VERIFY, flush=True)
    return result


if __name__ == '__main__':
    main()
