from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

import _bootstrap  # noqa: F401
from news.archive import mark_shorts_status
from news.duplicate_guard import atomic_write_json, duplicate_reason, file_lock, load_history
from news.ranker import is_channel_scope_excluded
from classes.YouTube import YouTube
from classes.Tts import TTS
from classes.youtube_review import build_structure_quality_fields, extract_video_review_frame, review_archive_status
from config import get_image_provider, get_nanobanana2_model, get_subtitle_max_chars, get_tts_provider, get_env_var
from project_paths import project_root

ROOT = project_root()
REPORT = Path(os.environ.get('CURATED_NEWS_REPORT', str(ROOT / 'reports/news/collected_news_all_20260510_134648.json')))
OUT_DIR = ROOT / '.mp' / 'batch_top5'
MANIFEST = OUT_DIR / 'manifest.json'
UPLOAD_HISTORY = ROOT / 'data' / 'upload_history.json'
UPLOAD_HISTORY_LOCK = ROOT / 'data' / 'upload_history.lock'

TARGET_TITLES = [
    'Weekly deals: the Samsung Galaxy S26 trio gets discounts up to €500, iPhones also get price cuts',
    'Weekly poll: would you buy a Motorola Razr 70, Razr 70+ or Razr 70 Ultra? Which one?',
    'Nothing Ear (open) Bluetooth earphones are getting a new color on May 11',
    '에이서, 지마켓 ‘빅스마일데이’서 게이밍·AI 노트북 최대 36% 할인',
    'Samsung Galaxy Buds3 Pro and Buds4 Pro receive stability-focused software updates',
]


def norm(s: str) -> str:
    return re.sub(r'\s+', ' ', (s or '').strip().lower())


def main() -> list[dict]:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    print('CURATED_TOP5_START', flush=True)
    print('image_provider=', get_image_provider(), flush=True)
    print('image_model=', get_nanobanana2_model(), flush=True)
    print('tts_provider=', get_tts_provider(), flush=True)
    print('google_key_visible=', bool(get_env_var('GOOGLE_API_KEY')), flush=True)

    if not REPORT.is_file():
        raise SystemExit(f'Curated news report not found: {REPORT}')
    try:
        raw_articles = json.loads(REPORT.read_text(encoding='utf-8-sig'))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SystemExit(f'Failed to read curated news report {REPORT}: {exc}') from exc
    if not isinstance(raw_articles, list):
        raise SystemExit('Curated news report must contain a JSON array')
    articles = [article for article in raw_articles if isinstance(article, dict)]
    by_title = {norm(a.get('title', '')): a for a in articles}
    selected = []
    for title in TARGET_TITLES:
        article = by_title.get(norm(title))
        if not article:
            raise SystemExit(f'Missing target article: {title}')
        selected.append(article)

    print('SELECTED_CURATED_TOP5=', flush=True)
    for i, a in enumerate(selected, 1):
        print(f"TOP{i}|score={a.get('shorts_score')}|bucket={a.get('topic_bucket')}|source={a.get('source_name')}|title={a.get('title')}", flush=True)

    with file_lock(UPLOAD_HISTORY_LOCK):
        history = load_history(UPLOAD_HISTORY)

    manifest: list[dict] = []
    for idx, article in enumerate(selected, 1):
        if is_channel_scope_excluded(article):
            print(f"GENERATE_{idx}_SKIP_CHANNEL_SCOPE|title={article.get('title')}", flush=True)
            continue
        dup = duplicate_reason(article, history)
        if dup:
            print(f"GENERATE_{idx}_SKIP_DUPLICATE|match={dup}|title={article.get('title')}", flush=True)
            continue

        print(f'GENERATE_{idx}_START', flush=True)
        try:
            mark_shorts_status(article, 'selected', rank=idx)
            yt = YouTube.for_local_generation(niche='Korean IT News', language='Korean')
            path = yt.generate_video_from_news(TTS(), article)
            if not path or not Path(path).is_file():
                raise RuntimeError(f'Generated video file missing: {path!r}')
            abs_path = str(Path(path).resolve())
            frame_path = OUT_DIR / f'frame_rank{idx}.png'
            subtitle_path = getattr(yt, 'subtitles_path', '')
            review = extract_video_review_frame(
                abs_path,
                frame_path,
                subtitle_path=subtitle_path,
                title_overlay_expected=True,
            )
            script = getattr(yt, 'script', '')
            images = list(getattr(yt, 'images', []))
            structure = build_structure_quality_fields(
                script=script,
                images=images,
                image_prompts=list(getattr(yt, 'image_prompts', [])),
                duration=review['duration'],
                metadata=getattr(yt, 'metadata', {}),
                subtitle_path=subtitle_path,
                validate_image_files=True,
                subtitle_max_chars=get_subtitle_max_chars(),
                placeholder_visuals_used=bool(getattr(yt, 'has_placeholder_visuals', False)),
                placeholder_visual_reasons=list(getattr(yt, 'placeholder_visual_reasons', [])),
            )
            archive_status = review_archive_status(review, structure)
            info = {
                'rank': idx,
                'score': article.get('shorts_score'),
                'topic_bucket': article.get('topic_bucket'),
                'audience_fit': article.get('audience_fit'),
                'source': article.get('source_name'),
                'article_title': article.get('title'),
                'article_url': article.get('url'),
                'article_id': article.get('id'),
                'video_path': abs_path,
                'metadata': getattr(yt, 'metadata', {}),
                'script': script,
                'images': images,
                'bytes': Path(abs_path).stat().st_size,
                'duration': review['duration'],
                'size': review['size'],
                'fps': review['fps'],
                'review_file_size_bytes': review['review_file_size_bytes'],
                'frame_path': review['frame_path'],
                'review_frame_timestamp': review['review_frame_timestamp'],
                'review_frame_paths': review['review_frame_paths'],
                'review_frame_timestamps': review['review_frame_timestamps'],
                'review_sheet_path': review['review_sheet_path'],
                'review_sheet_frame_count': review['review_sheet_frame_count'],
                'review_frame_brightness': review['review_frame_brightness'],
                'review_frame_contrast': review['review_frame_contrast'],
                'review_frame_brightness_values': review['review_frame_brightness_values'],
                'review_frame_contrast_values': review['review_frame_contrast_values'],
                'review_frame_center_brightness': review['review_frame_center_brightness'],
                'review_frame_center_contrast': review['review_frame_center_contrast'],
                'review_frame_center_brightness_values': review['review_frame_center_brightness_values'],
                'review_frame_center_contrast_values': review['review_frame_center_contrast_values'],
                'review_title_frame_count': review['review_title_frame_count'],
                'review_frame_title_contrast': review['review_frame_title_contrast'],
                'review_frame_title_dark_ratio': review['review_frame_title_dark_ratio'],
                'review_frame_title_bright_ratio': review['review_frame_title_bright_ratio'],
                'review_frame_title_contrast_values': review['review_frame_title_contrast_values'],
                'review_frame_title_dark_ratio_values': review['review_frame_title_dark_ratio_values'],
                'review_frame_title_bright_ratio_values': review['review_frame_title_bright_ratio_values'],
                'review_subtitle_frame_count': review['review_subtitle_frame_count'],
                'review_frame_caption_contrast': review['review_frame_caption_contrast'],
                'review_frame_caption_dark_ratio': review['review_frame_caption_dark_ratio'],
                'review_frame_caption_bright_ratio': review['review_frame_caption_bright_ratio'],
                'review_frame_caption_contrast_values': review['review_frame_caption_contrast_values'],
                'review_frame_caption_dark_ratio_values': review['review_frame_caption_dark_ratio_values'],
                'review_frame_caption_bright_ratio_values': review['review_frame_caption_bright_ratio_values'],
                'review_frame_motion_scores': review['review_frame_motion_scores'],
                'review_frame_average_motion_score': review['review_frame_average_motion_score'],
                'review_audio_peak': review['review_audio_peak'],
                'review_audio_rms': review['review_audio_rms'],
                'review_warnings': review['review_warnings'],
                'review_quality_pass': review['review_quality_pass'],
                **structure,
                'overall_quality_pass': review['review_quality_pass'] and structure['structure_quality_pass'],
                'review_archive_status': archive_status,
                'review_used_temp_copy': review['used_temp_copy'],
            }
            mark_shorts_status(article, archive_status, rank=idx, video_path=abs_path)
        except Exception:
            try:
                mark_shorts_status(article, 'needs_review', rank=idx)
            except Exception:
                pass
            raise
        manifest.append(info)
        atomic_write_json(MANIFEST, manifest)
        print(
            f"GENERATE_{idx}_DONE|path={abs_path}|duration={info['duration']}|"
            f"bytes={info['bytes']}|review_status={archive_status}",
            flush=True,
        )

    print('CURATED_TOP5_DONE', flush=True)
    print('MANIFEST=', str(MANIFEST), flush=True)
    return manifest


if __name__ == '__main__':
    main()
