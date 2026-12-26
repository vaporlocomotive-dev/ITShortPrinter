import re
import unicodedata
from dataclasses import asdict, is_dataclass

SCRIPT_MIN_CHARS = 120
SCRIPT_MAX_CHARS = 520
SCRIPT_MIN_SENTENCES = 3
SCRIPT_SENTENCE_RE = re.compile(r"(?<=[.!?。！？…])\s+")
METADATA_TITLE_MAX_CHARS = 68


def script_char_count(script: str) -> int:
    """Count non-space characters for Shorts narration pacing checks."""
    return len(re.sub(r"\s+", "", str(script or "")))


def script_sentence_count(script: str) -> int:
    """Estimate sentence count in a generated narration script."""
    text = str(script or "").strip()
    if not text:
        return 0
    sentences = [part for part in SCRIPT_SENTENCE_RE.split(text) if part.strip()]
    return max(1, len(sentences))


def script_quality_warnings(script: str) -> list[str]:
    """Return structural warnings for a generated Shorts narration script."""
    char_count = script_char_count(script)
    warnings: list[str] = []
    if char_count <= 0:
        warnings.append("structure_script_empty")
    elif char_count < SCRIPT_MIN_CHARS:
        warnings.append("structure_script_too_short")
    elif char_count > SCRIPT_MAX_CHARS:
        warnings.append("structure_script_too_long")

    if char_count > 0 and script_sentence_count(script) < SCRIPT_MIN_SENTENCES:
        warnings.append("structure_script_sentence_count_low")
    return warnings


def clean_generated_korean_text(text: str) -> str:
    """Clean common LLM artifacts before TTS/subtitles/metadata are rendered."""
    text = unicodedata.normalize("NFC", str(text or ""))
    replacements = {
        "Agentic AIagentic": "에이전틱 AI",
        "agentic AIagentic": "에이전틱 AI",
        "AI Agentic": "에이전틱 AI",
        "AIagentic": "AI",
        "갤럭시 에이37 5세대": "갤럭시 A37 5G",
        "에이37 5세대": "A37 5G",
        "A375G": "A37 5G",
        "갤럭시 에스이십칠 프로": "갤럭시 S27 Pro",
        "에스이십칠 프로": "S27 Pro",
        "갤럭시 에스이십칠": "갤럭시 S27",
        "에스이십칠": "S27",
        "갤럭시 에스이십육 FE": "갤럭시 S26 FE",
        "에스이십육 FE": "S26 FE",
        "중국형 가격대": "중급형 가격대",
        "마케팅마케팅": "마케팅",
    }
    for old, new in replacements.items():
        text = text.replace(old, new)
    text = re.sub(r"```(?:json)?|```", "", text, flags=re.IGNORECASE)
    text = re.sub(r"(?m)^\s*(?:NARRATOR|VOICEOVER|대본|내레이션)\s*[:：-]\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"(?m)^\s*(?:[-*•]+|\d{1,2}(?!\d)[.)])\s+", "", text)
    text = re.sub(r"[\u1100-\u11ff]+", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _strip_outer_delimiters(title: str) -> str:
    """Strip wrapping quotes or balanced outer bracket pairs without mangling prefixes/suffixes."""
    quote_chars = "\"'“”‘’"
    bracket_pairs = {"[": "]", "(": ")", "{": "}", "<": ">"}
    changed = True
    while changed and title:
        changed = False
        stripped = title.strip()
        if stripped != title:
            title = stripped
            changed = True
        if not title:
            break
        if title[0] in quote_chars or title[-1] in quote_chars:
            trimmed = title.strip(quote_chars).strip()
            if trimmed != title:
                title = trimmed
                changed = True
                continue
        open_ch = title[0]
        close_ch = bracket_pairs.get(open_ch)
        if close_ch and len(title) >= 2 and title[-1] == close_ch:
            depth = 0
            wraps_entire_string = True
            for idx, ch in enumerate(title):
                if ch == open_ch:
                    depth += 1
                elif ch == close_ch:
                    depth -= 1
                    if depth == 0 and idx < len(title) - 1:
                        wraps_entire_string = False
                        break
            if wraps_entire_string and depth == 0:
                title = title[1:-1].strip()
                changed = True
    return title


def clean_metadata_title(title: str, source_text: str | list | tuple = "") -> str:
    """Normalize title text used for upload metadata and persistent overlays."""
    title = clean_generated_korean_text(title)
    title = re.sub(r"^\s*(?:제목|Title)\s*[:：-]\s*", "", title, flags=re.IGNORECASE)
    title = _strip_outer_delimiters(title)

    hype_replacements = {
        "국내 최초!": "",
        "국내 최초": "",
        "역대급": "큰 변화",
        "대박": "주목",
        "초특가": "",
        "무조건 사야": "살펴볼",
        "놓치면 후회": "확인할",
        "충격": "변화",
        "실화?": "",
    }
    for old, new in hype_replacements.items():
        title = title.replace(old, new)
    if isinstance(source_text, (list, tuple)):
        sources = [unicodedata.normalize("NFC", str(value or "")).casefold() for value in source_text]
    else:
        sources = [unicodedata.normalize("NFC", str(source_text or "")).casefold()]

    def remove_unsupported_digit_hashtag(match: re.Match) -> str:
        candidate = match.group(1)
        digit_chars = [char for char in candidate if char.isdigit()]
        if not digit_chars:
            return match.group(0)
        if any(char not in "0123456789" for char in digit_chars):
            grounded = any(
                re.search(rf"(?<!\w){re.escape(candidate.casefold())}(?!\w)", source)
                for source in sources
            )
            return match.group(0) if grounded else ""
        tag = re.sub(r"[^0-9a-z가-힣]", "", candidate.casefold())
        separator = r"[^0-9a-z가-힣]*"
        source_pattern = separator.join(re.escape(char) for char in tag)
        ends_with_ascii_alnum = bool(tag) and (
            ("0" <= tag[-1] <= "9") or ("a" <= tag[-1] <= "z")
        )
        trailing_boundary = r"(?![0-9a-z])" if ends_with_ascii_alnum else r"(?![0-9a-z가-힣])"
        grounded = any(
            re.search(
                rf"(?<![0-9a-z가-힣]){source_pattern}{trailing_boundary}",
                source,
                flags=re.IGNORECASE,
            )
            for source in sources
        )
        return match.group(0) if grounded else ""

    title = re.sub(r"#([^\s#]+)", remove_unsupported_digit_hashtag, title)
    title = re.sub(r"\s+", " ", title).strip()
    title = re.sub(r"\s+([!?])", r"\1", title)
    title = re.sub(r"\s+", " ", title).strip(" -|")
    if len(title) > METADATA_TITLE_MAX_CHARS:
        title = title[: METADATA_TITLE_MAX_CHARS - 3].rstrip(" .,!?:;~-|") + "..."
    return title or "오늘의 IT 핵심 뉴스"


def normalize_news_article(article) -> dict:
    """Normalize supported news article shapes into the shorts prompt contract."""
    if is_dataclass(article) and not isinstance(article, type):
        raw_article = asdict(article)
    elif isinstance(article, dict):
        raw_article = dict(article)
    else:
        raise TypeError("article must be a dict or dataclass-compatible news article.")

    excerpt = (
        raw_article.get("raw_excerpt")
        or raw_article.get("summary")
        or raw_article.get("content")
        or ""
    )
    if len(str(excerpt)) > 500:
        excerpt = str(excerpt)[:500].rstrip() + "..."

    def _coerce_list(value) -> list:
        if value is None:
            return []
        if isinstance(value, list):
            return value
        if isinstance(value, (tuple, set)):
            return list(value)
        if isinstance(value, str):
            stripped = value.strip()
            return [stripped] if stripped else []
        return []

    raw_title = raw_article.get("title")
    title = "" if raw_title is None else str(raw_title)
    url = raw_article.get("url") or raw_article.get("canonical_url") or ""
    canonical_url = raw_article.get("canonical_url") or raw_article.get("url") or ""
    raw_event_type = raw_article.get("event_type")
    raw_confidence = raw_article.get("confidence")
    raw_shorts_score = raw_article.get("shorts_score")
    if raw_shorts_score is None:
        raw_shorts_score = raw_article.get("score")

    return {
        **raw_article,
        "title": title,
        "raw_excerpt": excerpt,
        "url": url,
        "canonical_url": canonical_url,
        "brands": _coerce_list(raw_article.get("brands")),
        "technologies": _coerce_list(raw_article.get("technologies")),
        "event_type": "" if raw_event_type is None else raw_event_type,
        "confidence": "" if raw_confidence is None else raw_confidence,
        "shorts_score": "" if raw_shorts_score is None else raw_shorts_score,
    }
