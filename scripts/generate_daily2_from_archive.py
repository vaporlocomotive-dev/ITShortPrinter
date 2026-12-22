from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

import _bootstrap  # noqa: F401

from classes.Tts import TTS
from classes.YouTube import YouTube
from classes.youtube_review import build_structure_quality_fields, extract_video_review_frame, review_archive_status
from config import get_env_var, get_image_provider, get_nanobanana2_model, get_subtitle_max_chars, get_tts_provider
from news.archive import init_archive, mark_shorts_status, parse_article_payload
from news.duplicate_guard import atomic_write_json
from project_paths import project_root

ROOT = project_root()
DB_PATH = ROOT / 'data' / 'news_archive.sqlite3'
UPLOAD_HISTORY = ROOT / 'data' / 'upload_history.json'
OUT_DIR = ROOT / '.mp' / 'daily2_from_archive'
OUT_DIR.mkdir(parents=True, exist_ok=True)
MANIFEST = OUT_DIR / 'manifest.json'


def _norm(value: object) -> str:
    return re.sub(r'\s+', ' ', str(value or '').strip().lower())


def _load_upload_history() -> tuple[set[str], set[str]]:
    if not UPLOAD_HISTORY.exists():
        return set(), set()
    try:
        data = json.loads(UPLOAD_HISTORY.read_text(encoding='utf-8'))
    except Exception as exc:
        print(f'UPLOAD_HISTORY_READ_FAILED={type(exc).__name__}:{exc}', flush=True)
        raise RuntimeError(f'Upload history is unreadable: {UPLOAD_HISTORY}') from exc
    if not isinstance(data, list):
        return set(), set()
    titles = {
        _norm(item.get(field))
        for item in data
        if isinstance(item, dict)
        for field in ('article_title', 'title')
        if item.get(field)
    }
    urls = {
        _norm(item.get(field))
        for item in data
        if isinstance(item, dict)
        for field in ('article_url', 'url')
        if item.get(field)
    }
    return titles, urls


def select_daily_articles(per_day: int = 2) -> list[dict]:
    history_titles, history_urls = _load_upload_history()
    selected: list[dict] = []
    per_date_counts: dict[str, int] = {}
    skipped_history = 0

    init_archive(DB_PATH)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            """
            SELECT id, date(fetched_at) AS archive_date, payload_json, title, url, canonical_url,
                   source_name, shorts_score
            FROM articles
            WHERE shorts_video_status = 'not_generated'
            ORDER BY date(fetched_at), shorts_score DESC, id ASC
            """
        ).fetchall()
    finally:
        con.close()

    for row in rows:
        archive_date = row['archive_date']
        if per_date_counts.get(archive_date, 0) >= per_day:
            continue
        title_norm = _norm(row['title'])
        url_norm = _norm(row['url'] or row['canonical_url'])
        if (title_norm and title_norm in history_titles) or (url_norm and url_norm in history_urls):
            skipped_history += 1
            continue
        article = parse_article_payload(row['payload_json'])
        article.update(
            {
                'id': row['id'],
                'archive_date': archive_date,
                'title': article.get('title') or row['title'],
                'url': article.get('url') or row['url'] or row['canonical_url'],
                'canonical_url': article.get('canonical_url') or row['canonical_url'] or row['url'],
                'source_name': article.get('source_name') or row['source_name'],
                'shorts_score': article.get('shorts_score') if article.get('shorts_score') is not None else row['shorts_score'],
                'topic_bucket': article.get('topic_bucket'),
                'audience_fit': article.get('audience_fit'),
            }
        )
        per_date_counts[archive_date] = per_date_counts.get(archive_date, 0) + 1
        article['daily_rank_ungenerated'] = per_date_counts[archive_date]
        selected.append(article)

    print(f'SKIPPED_UPLOAD_HISTORY={skipped_history}', flush=True)
    return selected


_current_generation: tuple[dict, int | None] | None = None


def _main_impl() -> int:
    print('DAILY2_ARCHIVE_GENERATION_START', flush=True)
    print('image_provider=', get_image_provider(), flush=True)
    print('image_model=', get_nanobanana2_model(), flush=True)
    print('tts_provider=', get_tts_provider(), flush=True)
    print('google_key_visible=', bool(get_env_var('GOOGLE_API_KEY')), flush=True)

    selected = select_daily_articles(per_day=2)
    if not selected:
        raise SystemExit('No not-generated archive articles found')

    print('SELECTED_DAILY2=', flush=True)
    for idx, article in enumerate(selected, 1):
        print(
            f"ITEM{idx}|date={article.get('archive_date')}|daily_rank={article.get('daily_rank_ungenerated')}|"
            f"score={article.get('shorts_score')}|source={article.get('source_name')}|title={article.get('title')}",
            flush=True,
        )

    manifest: list[dict] = []
    for idx, article in enumerate(selected, 1):
        archive_date = article.get('archive_date') or 'unknown-date'
        daily_rank = article.get('daily_rank_ungenerated') or idx
        print(f'GENERATE_{idx}_START|date={archive_date}|daily_rank={daily_rank}', flush=True)
        global _current_generation
        _current_generation = (article, daily_rank)
        mark_shorts_status(article, 'selected', rank=daily_rank)

        yt = YouTube.for_local_generation(niche='Korean IT News', language='Korean')
        path = yt.generate_video_from_news(TTS(), article)
        abs_path = str(Path(path).resolve())

        frame_path = OUT_DIR / f'frame_{archive_date}_rank{daily_rank}.png'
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
            'batch_index': idx,
            'archive_date': archive_date,
            'daily_rank_ungenerated': daily_rank,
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

        mark_shorts_status(article, archive_status, rank=daily_rank, video_path=abs_path)
        _current_generation = None
        manifest.append(info)
        atomic_write_json(MANIFEST, manifest)
        print(
            f"GENERATE_{idx}_DONE|date={archive_date}|daily_rank={daily_rank}|path={abs_path}|"
            f"duration={info['duration']}|bytes={info['bytes']}|review_status={archive_status}",
            flush=True,
        )

    print('DAILY2_ARCHIVE_GENERATION_DONE', flush=True)
    print('MANIFEST=', str(MANIFEST), flush=True)
    return 0


def main() -> int:
    global _current_generation
    _current_generation = None
    try:
        return _main_impl()
    except Exception:
        current = _current_generation
        _current_generation = None
        if current is not None:
            article, rank = current
            try:
                mark_shorts_status(article, 'needs_review', rank=rank)
            except Exception:
                pass
        raise


if __name__ == '__main__':
    raise SystemExit(main())
