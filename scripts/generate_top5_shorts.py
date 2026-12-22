from __future__ import annotations

import os
import re
from pathlib import Path

import _bootstrap  # noqa: F401
from classes.Tts import TTS
from classes.YouTube import YouTube
from classes.youtube_review import (
    build_structure_quality_fields,
    extract_video_review_frame,
    review_archive_status,
)
from config import (
    get_env_var,
    get_image_provider,
    get_nanobanana2_model,
    get_subtitle_max_chars,
    get_tts_provider,
)
from news.archive import mark_shorts_status
from news.collector import collect_ranked_news
from news.duplicate_guard import (
    active_history_items,
    atomic_write_json,
    duplicate_reason,
    file_lock,
    load_history,
)
from news.ranker import select_portfolio_articles
from project_paths import project_root

ROOT = project_root()
OUT_DIR = ROOT / '.mp' / 'batch_top5'
MANIFEST = OUT_DIR / 'manifest.json'
UPLOAD_HISTORY = ROOT / 'data' / 'upload_history.json'
UPLOAD_HISTORY_LOCK = ROOT / 'data' / 'upload_history.lock'

# Current daily cron scope includes AI/software/platform as valid IT news
# alongside hardware categories. Keep default exclusions empty; callers can still
# pass one-off exclusions through EXCLUDE_TERMS when needed.
DEFAULT_EXCLUDE_TERMS: list[str] = []


def _norm_text(value: str) -> str:
    return re.sub(r'\s+', ' ', (value or '').strip().lower())


def _read_positive_int_env(name: str, default: int) -> int:
    raw = os.environ.get(name, '').strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        print(f'INVALID_ENV_INT|name={name}|value={raw}|default={default}', flush=True)
        return default
    if value < 1:
        print(f'INVALID_ENV_INT|name={name}|value={raw}|default={default}', flush=True)
        return default
    return value


def _load_active_upload_history() -> list[dict]:
    with file_lock(UPLOAD_HISTORY_LOCK):
        return active_history_items(load_history(UPLOAD_HISTORY))


def _matches_exclude_term(haystack: str, term: str) -> bool:
    # Short technical tokens such as "ai" must match as standalone words;
    # otherwise unrelated strings can be filtered by accident.
    if term in {'ai'}:
        return bool(re.search(r'(?<![a-z0-9])ai(?![a-z0-9])', haystack))
    return term in haystack


def select_candidates(
    articles: list[dict],
    upload_history: list[dict],
    exclude_terms: list[str],
) -> list[dict]:
    seen: set[str] = set()
    candidates: list[dict] = []
    for a in articles:
        key = (a.get('url') or a.get('title') or '').strip().lower()
        title = (a.get('title') or '').strip()
        if not key or not title:
            continue
        title_norm = _norm_text(title)
        reason = duplicate_reason(a, upload_history)
        if reason:
            print(f"SKIP_ALREADY_UPLOADED|match={reason}|title={title}", flush=True)
            continue
        haystack = ' '.join(
            str(a.get(field) or '').lower()
            for field in ('title', 'url', 'summary', 'excerpt', 'source_name')
        )
        matched_exclude = next(
            (term for term in exclude_terms if _matches_exclude_term(haystack, term)),
            None,
        )
        if matched_exclude:
            print(f"SKIP_EXCLUDED|term={matched_exclude}|title={title}", flush=True)
            continue
        if key in seen or title_norm in seen:
            continue
        seen.add(key)
        seen.add(title_norm)
        candidates.append(a)
    return candidates


_current_generation: tuple[dict, int | None] | None = None


def _main_impl() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    print('BATCH_TOP5_START', flush=True)
    print('image_provider=', get_image_provider(), flush=True)
    print('image_model=', get_nanobanana2_model(), flush=True)
    print('tts_provider=', get_tts_provider(), flush=True)
    print('google_key_visible=', bool(get_env_var('GOOGLE_API_KEY')), flush=True)

    news_limit = _read_positive_int_env('NEWS_LIMIT', 50)
    articles = collect_ranked_news(limit=news_limit)

    extra_exclude_terms = [
        term.strip().lower()
        for term in os.environ.get('EXCLUDE_TERMS', '').split('|')
        if term.strip()
    ]
    exclude_terms: list[str] = []
    for term in DEFAULT_EXCLUDE_TERMS + extra_exclude_terms:
        if term and term not in exclude_terms:
            exclude_terms.append(term)

    if exclude_terms:
        print('EXCLUDE_TERMS=', ' | '.join(exclude_terms), flush=True)

    upload_history = _load_active_upload_history()
    if upload_history:
        print('UPLOAD_HISTORY_COUNT=', len(upload_history), flush=True)

    candidates = select_candidates(articles, upload_history, exclude_terms)
    selected = select_portfolio_articles(candidates, count=5)

    if len(selected) < 5:
        raise SystemExit(f'Only found {len(selected)} unique ranked articles')

    print('SELECTED_TOP5=', flush=True)
    for i, a in enumerate(selected, 1):
        print(
            f"TOP{i}|score={a.get('shorts_score')}|bucket={a.get('topic_bucket')}|"
            f"audience={a.get('audience_fit')}|angle={(a.get('shorts_angle') or {}).get('angle_type')}|"
            f"source={a.get('source_name')}|title={a.get('title')}",
            flush=True,
        )

    manifest = []
    global _current_generation
    for idx, article in enumerate(selected, 1):
        print(f'GENERATE_{idx}_START', flush=True)
        _current_generation = (article, idx)
        mark_shorts_status(article, 'selected', rank=idx)
        yt = YouTube.for_local_generation(niche='Korean IT News', language='Korean')
        path = yt.generate_video_from_news(TTS(), article)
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
            'strategic_importance_score': article.get('strategic_importance_score'),
            'shorts_angle': article.get('shorts_angle'),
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
        _current_generation = None
        manifest.append(info)
        atomic_write_json(MANIFEST, manifest)
        print(
            f"GENERATE_{idx}_DONE|path={abs_path}|duration={info['duration']}|"
            f"bytes={info['bytes']}|review_status={archive_status}",
            flush=True,
        )

    print('BATCH_TOP5_DONE', flush=True)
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
