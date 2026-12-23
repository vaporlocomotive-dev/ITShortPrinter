from __future__ import annotations

from dataclasses import asdict
import math

from config import get_news_pipeline_config
from status import warning

from .archive import (
    archive_articles,
    article_matches_existing_keys,
    existing_article_keys,
    normalize_key,
    prune_daily_top_articles,
)
from .fetcher import fetch_rss
from .ranker import (
    SOURCE_CONFIDENCE,
    _ranking_key,
    classify_audience_fit,
    classify_event,
    content_id,
    determine_shorts_angle,
    extract_brands,
    extract_technologies,
    is_channel_scope_excluded,
    is_speculative,
    rank_articles,
    strategy_priority_bonus,
    topic_bucket,
)
from .sources import PHASE_1_SOURCES, PRODUCT_LAUNCH_SOURCES

_ALERT_ALLOWED_TIERS = frozenset({"official_primary", "standards_primary", "news_secondary"})


def _build_source_tier_map() -> dict[str, str]:
    mapping: dict[str, str] = {}
    for source in (*PHASE_1_SOURCES, *PRODUCT_LAUNCH_SOURCES):
        tier = str(source.get("tier") or "").strip()
        if not tier:
            continue
        for key in (source.get("id"), source.get("name")):
            normalized = str(key or "").strip().lower()
            if normalized:
                mapping[normalized] = tier
    return mapping


_SOURCE_TIER_BY_KEY = _build_source_tier_map()


def _safe_int_score(value, default: int = 0) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        numeric = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(numeric):
        return default
    return int(round(numeric))


def _resolve_source_tier(item: dict, source_id: str) -> str:
    explicit = str(item.get("source_tier") or "").strip()
    if explicit:
        return explicit
    for candidate in (source_id, item.get("source"), item.get("source_name")):
        key = str(candidate or "").strip().lower()
        if key and key in _SOURCE_TIER_BY_KEY:
            return _SOURCE_TIER_BY_KEY[key]
    return "news_secondary"


def _advanced_article_to_ranked_dict(article) -> dict:
    """Convert NewsPipeline articles to the lightweight ranked-news contract."""
    item = (
        asdict(article)
        if hasattr(article, "__dataclass_fields__")
        else dict(article)
    )
    summary = item.get("summary") or item.get("content", "")
    base_score = _safe_int_score(item.get("score", 0), default=0)
    text = f"{item.get('title', '')} {summary}".lower()
    source_id = item.get("source_id") or item.get("source", "")
    source_tier = _resolve_source_tier(item, source_id)
    canonical_url = item.get("canonical_url") or item.get("url", "")
    classification_input = {
        **item,
        "source_id": source_id,
        "source_tier": source_tier,
        "raw_excerpt": summary,
    }
    event_type = item.get("event_type") or classify_event(classification_input, text)
    classification_record = {**classification_input, "event_type": event_type}
    speculative = is_speculative(classification_record)
    rumor_status = item.get("rumor_status") or ("rumor" if speculative else "confirmed")
    policy_bonus = strategy_priority_bonus(text, classification_record)
    shorts_score = min(100, base_score + policy_bonus)
    if speculative:
        shorts_score = min(shorts_score, 74)
    confidence = item.get("confidence")
    if confidence is None:
        confidence = SOURCE_CONFIDENCE.get(source_tier, 0.55)
    brands = item.get("brands") or extract_brands(text)
    technologies = item.get("technologies") or extract_technologies(text)
    audience_fit = item.get("audience_fit") or classify_audience_fit(text, technologies)
    angle = item.get("shorts_angle") or determine_shorts_angle(
        text, event_type, brands, technologies, audience_fit
    )
    bucket = item.get("topic_bucket") or topic_bucket(text, technologies, angle)
    record = {
        "source_id": source_id,
        "source_name": item.get("source_name") or item.get("source", ""),
        "source_tier": source_tier,
        "language": item.get("language", "unknown"),
        "title": item.get("title", ""),
        "url": item.get("url", ""),
        "canonical_url": canonical_url,
        "image_url": item.get("image_url") or "",
        "published_at": item.get("published_at"),
        "fetched_at": item.get("fetched_at", ""),
        "author": item.get("author"),
        "raw_excerpt": summary,
        "brands": brands,
        "technologies": technologies,
        "event_type": event_type,
        "confidence": confidence,
        "audience_fit": audience_fit,
        "shorts_angle": angle,
        "topic_bucket": bucket,
        "shorts_score": shorts_score,
        "strategy_priority_bonus": policy_bonus,
        "alert_allowed": (
            shorts_score >= 75
            and not speculative
            and float(confidence) >= 0.65
            and source_tier in _ALERT_ALLOWED_TIERS
            and not is_channel_scope_excluded(classification_record)
        ),
        "rumor_status": rumor_status,
        "advanced_scores": {
            "public_interest": item.get("public_interest_score", 0),
            "realism": item.get("realism_score", 0),
            "llm": item.get("llm_score", 0),
            "keyword": item.get("keyword_score", 0),
            "reason": item.get("score_reason", ""),
        },
    }
    record["id"] = item.get("id") or content_id(record)
    return record


def _filter_channel_scope(articles) -> list:
    """Apply the hard off-channel gate before archive or live selection."""
    return [
        article for article in articles
        if not is_channel_scope_excluded(article if isinstance(article, dict) else asdict(article))
    ]


def rank_product_slot_articles(articles: list[dict]) -> list[dict]:
    """Apply audience ordering only to the dedicated 13:00 product slot."""
    def priority(item: dict) -> tuple[int, int]:
        text = f"{item.get('title', '')} {item.get('raw_excerpt', '')} {item.get('summary', '')}".lower()
        rumor_status = str(item.get("rumor_status") or "").lower()
        event_type = str(item.get("event_type") or "").lower()
        source_tier = str(item.get("source_tier") or "").lower()
        speculative = is_speculative(item)
        affirmative = (
            rumor_status in {"confirmed", "verified", "official"}
            or event_type in {"official_release", "product_launch", "price_availability", "production_start"}
            or any(term in text for term in ("official", "confirmed", "verified", "공식", "확정", "확인"))
        )
        confirmed = (
            affirmative
            and rumor_status not in {"rumor", "unconfirmed", "speculative", "leak"}
            and event_type != "rumor_leak"
            and source_tier != "rumor_leak"
            and not speculative
        )
        strategic = confirmed and strategy_priority_bonus(text, item) > 0 and any(
            term in text for term in ("semiconductor", "반도체", "hbm", "gpu")
        ) and any(
            term in text for term in ("mass production", "production starts", "shipment", "양산", "대량 생산", "출하")
        )
        if strategic:
            band = 0
        else:
            audience = str(item.get("audience_fit") or "").lower()
            explicit_bands = {"consumer": 1, "prosumer": 2, "business_user": 4, "developer": 4, "researcher": 4}
            if audience in explicit_bands:
                band = explicit_bands[audience]
            elif any(term in text for term in ("consumer", "일반 사용자", "소비자용", "개인 사용자")):
                band = 1
            elif any(term in text for term in ("prosumer", "프로슈머", "creator", "크리에이터", "전문가용")):
                band = 2
            elif any(term in text for term in (
                "b2b", "enterprise", "industrial", "business", "commercial", "corporate",
                "business customers", "기업용", "산업용", "물류", "업무용", "법인", "기업 고객", "사무용",
            )):
                band = 4
            else:
                band = 3
        return band, -_safe_int_score(item.get("shorts_score", 0), default=0)

    return sorted(articles, key=priority)


def _collect_ranked_news_from_pipeline(limit: int | None = None) -> list[dict]:
    config = get_news_pipeline_config()
    if not config.get("enabled", False):
        return []

    from news_pipeline import NewsPipeline

    pipeline = NewsPipeline(config=config)
    ranked = sorted(
        _filter_channel_scope([
            _advanced_article_to_ranked_dict(article)
            for article in pipeline.collect_ranked_articles()
        ]),
        key=_ranking_key,
    )
    return ranked if limit is None else ranked[:limit]


def collect_ranked_news(sources: list[dict] | None = None, limit: int | None = 20) -> list[dict]:
    """Fetch configured sources and return newly collected/ranked tech-news candidates.

    Prefer the advanced news pipeline when enabled and no explicit source list is
    provided. Check the persistent archive before saving and ranking so previously
    collected URLs or titles are skipped, and archive the full ranked list before
    applying `limit`.
    """
    try:
        archive_keys = existing_article_keys()
        existing_count = len(archive_keys.get("ids", set()))
        if existing_count:
            print(f"NEWS_ARCHIVE_EXISTING_COUNT={existing_count}")
    except Exception as exc:
        print(f"NEWS_ARCHIVE_DEDUPE_LOAD_ERROR={type(exc).__name__}:{exc}")
        archive_keys = {"ids": set(), "urls": set(), "titles": set()}

    if sources is None:
        try:
            advanced_articles = _collect_ranked_news_from_pipeline(limit=None)
            if advanced_articles:
                deduped_advanced = []
                run_urls = set()
                run_titles = set()
                duplicate_count = 0
                for article in advanced_articles:
                    url_key = normalize_key(article.get("canonical_url") or article.get("url"))
                    title_key = normalize_key(article.get("title"))
                    if article_matches_existing_keys(article, archive_keys):
                        duplicate_count += 1
                        continue
                    if (url_key and url_key in run_urls) or (title_key and title_key in run_titles):
                        duplicate_count += 1
                        continue
                    if url_key:
                        run_urls.add(url_key)
                    if title_key:
                        run_titles.add(title_key)
                    deduped_advanced.append(article)
                if duplicate_count:
                    print(f"NEWS_ARCHIVE_SKIPPED_DUPLICATES={duplicate_count}")
                if deduped_advanced:
                    try:
                        archived_count = archive_articles(deduped_advanced)
                        if archived_count:
                            print(f"NEWS_ARCHIVE_SAVED={archived_count}")
                        pruned_count = prune_daily_top_articles(per_day_limit=50, keep_ties=True)
                        if pruned_count:
                            print(f"NEWS_ARCHIVE_PRUNED_BELOW_DAILY_TOP50={pruned_count}")
                    except Exception as exc:
                        print(f"NEWS_ARCHIVE_ERROR={type(exc).__name__}:{exc}")
                return deduped_advanced if limit is None else deduped_advanced[:limit]
        except Exception as exc:
            warning(f"Advanced news pipeline failed; falling back to RSS: {exc}")

    all_articles = []
    run_urls = set()
    run_titles = set()
    duplicate_count = 0
    for source in sources or PHASE_1_SOURCES:
        try:
            fetched_articles = fetch_rss(
                source["rss_url"],
                source_id=source["id"],
                source_name=source["name"],
                source_tier=source["tier"],
            )
        except Exception as exc:
            warning(f"Failed to fetch RSS source {source.get('id', '?')}: {exc}")
            continue
        for article in fetched_articles:
            url_key = normalize_key(article.get("canonical_url") or article.get("url"))
            title_key = normalize_key(article.get("title"))
            if article_matches_existing_keys(article, archive_keys):
                duplicate_count += 1
                continue
            if (url_key and url_key in run_urls) or (title_key and title_key in run_titles):
                duplicate_count += 1
                continue
            if url_key:
                run_urls.add(url_key)
            if title_key:
                run_titles.add(title_key)
            if not is_channel_scope_excluded(article):
                all_articles.append(article)

    if duplicate_count:
        print(f"NEWS_ARCHIVE_SKIPPED_DUPLICATES={duplicate_count}")
    ranked_articles = rank_articles(all_articles)
    try:
        archived_count = archive_articles(ranked_articles)
        if archived_count:
            print(f"NEWS_ARCHIVE_SAVED={archived_count}")
        pruned_count = prune_daily_top_articles(per_day_limit=50, keep_ties=True)
        if pruned_count:
            print(f"NEWS_ARCHIVE_PRUNED_BELOW_DAILY_TOP50={pruned_count}")
    except Exception as exc:
        print(f"NEWS_ARCHIVE_ERROR={type(exc).__name__}:{exc}")
    return ranked_articles if limit is None else ranked_articles[:limit]


def collect_product_launch_news(limit: int | None = 20) -> list[dict]:
    """Collect only product-launch/new-release candidates for the 13:00 slot.

    This intentionally bypasses the optional broad advanced pipeline and uses
    launch-focused RSS/search feeds so the product cron job does not spend its
    candidate budget on market/context/component stories.
    """
    ranked = rank_product_slot_articles(
        _filter_channel_scope(collect_ranked_news(sources=PRODUCT_LAUNCH_SOURCES, limit=None))
    )
    return ranked if limit is None else ranked[:limit]


def get_top_news(sources: list[dict] | None = None) -> dict | None:
    ranked = collect_ranked_news(sources=sources, limit=1)
    return ranked[0] if ranked else None
