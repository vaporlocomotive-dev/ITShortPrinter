import copy
import json
import math
import os

try:
    from termcolor import colored
except ModuleNotFoundError:
    def colored(text, *_args, **_kwargs):
        return text

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def get_config_path() -> str:
    """Return the active config path, respecting tests that patch ROOT_DIR."""
    return os.path.join(ROOT_DIR, "config.json")


# Cache of the parsed config keyed by (path, (mtime_ns, size)) so the dozens of
# getter functions don't re-read and re-parse config.json on every single call.
# Checking both mtime_ns and size catches rapid same-tick edits too.
_config_cache: tuple[str, tuple[int, int], dict] | None = None


def load_config() -> dict:
    """Load the project config file (cached, invalidated on file mtime_ns/size change)."""
    global _config_cache

    config_path = get_config_path()
    if not os.path.exists(config_path):
        example_path = os.path.join(ROOT_DIR, "config.example.json")
        if os.path.exists(example_path):
            config_path = example_path
        else:
            return {}

    try:
        st = os.stat(config_path)
        file_sig = (st.st_mtime_ns, st.st_size)
    except OSError:
        file_sig = (-1, -1)

    if (
        _config_cache is not None
        and _config_cache[0] == config_path
        and _config_cache[1] == file_sig
    ):
        # Return a deep copy so callers mutating nested dicts/lists can't corrupt the cache.
        return copy.deepcopy(_config_cache[2])

    with open(config_path, "r", encoding="utf-8") as file:
        data = json.load(file)

    if not isinstance(data, dict):
        data = {}

    _config_cache = (config_path, file_sig, data)
    return copy.deepcopy(data)


def get_config_value(key: str, default=None):
    """Read one top-level config value through the standard config fallback."""
    return load_config().get(key, default)


def load_env_file(path: str | None = None, override: bool = False) -> None:
    """Load simple KEY=VALUE pairs from a local .env file without extra dependencies."""
    env_path = path or os.path.join(ROOT_DIR, ".env")
    if not os.path.exists(env_path):
        return

    try:
        with open(env_path, "r", encoding="utf-8-sig") as file:
            for raw_line in file:
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                if key.startswith("export "):
                    key = key[len("export "):].strip()
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                    value = value[1:-1]
                if not key:
                    continue
                if override or key not in os.environ:
                    os.environ[key] = value
    except (OSError, UnicodeDecodeError):
        return


def get_env_var(name: str, default: str = "") -> str:
    """Read env vars from the current process, then Docker PID 1 env if available."""
    value = os.environ.get(name, "")
    if value:
        return value

    # The Docker PID 1 fallback only exists on Linux; skip the probe elsewhere
    # (e.g. Windows, the project's primary target) to avoid a pointless open().
    if not os.path.exists("/proc/1/environ"):
        return default

    try:
        with open("/proc/1/environ", "rb") as file:
            for item in file.read().split(b"\0"):
                prefix = (name + "=").encode()
                if item.startswith(prefix):
                    return item[len(prefix):].decode("utf-8", "ignore")
    except OSError:
        pass

    return default


load_env_file()

def assert_folder_structure() -> None:
    """
    Make sure that the nessecary folder structure is present.

    Returns:
        None
    """
    # Create the .mp folder
    mp_dir = os.path.join(ROOT_DIR, ".mp")
    if not os.path.exists(mp_dir):
        if get_verbose():
            print(colored(f"=> Creating .mp folder at {mp_dir}", "green"))
        os.makedirs(mp_dir, exist_ok=True)

def get_first_time_running() -> bool:
    """
    Checks if the program is running for the first time by checking if .mp folder exists.

    Returns:
        exists (bool): True if the program is running for the first time, False otherwise
    """
    return not os.path.exists(os.path.join(ROOT_DIR, ".mp"))

def get_email_credentials() -> dict:
    """
    Gets the email credentials from the config file.

    Returns:
        credentials (dict): The email credentials
    """
    raw = get_config_value("email", {})
    return raw if isinstance(raw, dict) else {}

def _coerce_bool_config(value, default: bool) -> bool:
    """Parse explicit config booleans without treating strings like "false" as True."""
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return default
        return value != 0
    if isinstance(value, str):
        normalized = value.strip().lower()
        if not normalized:
            return default
        if normalized in {"1", "true", "yes", "y", "on"}:
            return True
        if normalized in {"0", "false", "no", "n", "off"}:
            return False
    return default


def get_verbose() -> bool:
    """
    Gets the verbose flag from the config file.

    Returns:
        verbose (bool): The verbose flag
    """
    return _coerce_bool_config(load_config().get("verbose", False), False)

def get_firefox_profile_path() -> str:
    """
    Gets the path to the Firefox profile.

    Returns:
        path (str): The path to the Firefox profile
    """
    return get_config_value("firefox_profile", "")

def get_headless() -> bool:
    """
    Gets the headless flag from the config file.

    Returns:
        headless (bool): The headless flag
    """
    return _coerce_bool_config(get_config_value("headless", False), False)

def get_ollama_base_url() -> str:
    """
    Gets the Ollama base URL.

    Returns:
        url (str): The Ollama base URL
    """
    env_url = get_env_var("OLLAMA_BASE_URL", "").strip()
    if env_url:
        return env_url

    return get_config_value("ollama_base_url", "http://host.docker.internal:11434")

def get_ollama_model() -> str:
    """
    Gets the Ollama model name from the config file.

    Returns:
        model (str): The Ollama model name, or default gemma4:e4b if not set.
    """
    return load_config().get("ollama_model", "gemma4:e4b")


def get_text_provider() -> str:
    """
    Gets the text-generation provider.

    Supported values:
    - ollama: local Ollama chat API
    - gemini: Google Generative Language API when the selected model starts with gemini
    - hermes: Hermes CLI, usually backed by Codex gpt-5.6-sol on this machine
    """
    env_provider = get_env_var("TEXT_PROVIDER", "").strip()
    if env_provider:
        return env_provider.lower()
    raw = load_config().get("text_provider")
    if raw is None:
        return "ollama"
    return str(raw).strip().lower() or "ollama"


def get_hermes_model() -> str:
    """Gets the Hermes CLI model used for text generation."""
    env_model = get_env_var("HERMES_TEXT_MODEL", "").strip()
    if env_model:
        return env_model
    raw = load_config().get("hermes_model")
    if raw is None:
        return "gpt-5.6-sol"
    return str(raw).strip() or "gpt-5.6-sol"


def get_hermes_provider() -> str:
    """Gets the Hermes CLI provider used for text generation, when configured."""
    env_provider = get_env_var("HERMES_TEXT_PROVIDER", "").strip()
    if env_provider:
        return env_provider
    raw = load_config().get("hermes_provider")
    if raw is None:
        return ""
    return str(raw).strip()


def get_default_text_model() -> str:
    """Return the provider-aware default text model identifier."""
    provider = get_text_provider()
    if provider == "hermes":
        return f"hermes:{get_hermes_model()}"
    return get_ollama_model()


def get_script_review_enabled() -> bool:
    """
    Gets whether Shorts scripts should be reviewed once by local Ollama after initial generation.

    Returns:
        enabled (bool): True when script review is enabled.
    """
    env_value = get_env_var("SCRIPT_REVIEW_ENABLED", "").strip().lower()
    if env_value:
        return env_value not in ("0", "false", "no", "off")

    return _coerce_bool_config(get_config_value("script_review_enabled", True), True)


def get_script_review_model() -> str:
    """
    Gets the Ollama model used for the post-generation script review.

    Returns:
        model (str): Review model name, defaulting to the normal Ollama model.
    """
    env_value = get_env_var("SCRIPT_REVIEW_MODEL", "").strip()
    if env_value:
        return env_value

    data = load_config()
    return data.get("script_review_model") or data.get("ollama_model", "gemma4:e4b")

def get_twitter_language() -> str:
    """
    Gets the Twitter language from the config file.

    Returns:
        language (str): The Twitter language
    """
    return get_config_value("twitter_language", "English")

def get_nanobanana2_api_base_url() -> str:
    """
    Gets the Nano Banana 2 (Gemini image) API base URL.

    Returns:
        url (str): API base URL
    """
    return get_config_value(
        "nanobanana2_api_base_url",
        "https://generativelanguage.googleapis.com/v1beta",
    )

def get_nanobanana2_api_key() -> str:
    """
    Gets the Nano Banana 2 API key.

    Returns:
        key (str): API key
    """
    configured = get_config_value("nanobanana2_api_key", "")
    return (
        configured
        or get_env_var("GEMINI_API_KEY", "")
        or get_env_var("GOOGLE_API_KEY", "")
    )

def get_nanobanana2_model() -> str:
    """
    Gets the Nano Banana 2 model name.

    Returns:
        model (str): Model name
    """
    return get_config_value("nanobanana2_model", "gemini-3.1-flash-image-preview")

def get_nanobanana2_aspect_ratio() -> str:
    """
    Gets the aspect ratio for Nano Banana 2 image generation.

    Returns:
        ratio (str): Aspect ratio
    """
    return get_config_value("nanobanana2_aspect_ratio", "9:16")

def get_image_provider() -> str:
    """
    Gets the image provider. Use 'gemini' for API image generation, 'hermes' to consume
    Hermes-agent-generated images from .mp/hermes_images/queue, and 'placeholder' only
    for local smoke tests.

    Returns:
        provider (str): Image provider name
    """
    env_provider = get_env_var("IMAGE_PROVIDER", "").strip()
    if env_provider:
        return env_provider.lower()

    raw = get_config_value("image_provider")
    if raw is None:
        return "gemini"
    return str(raw).strip().lower() or "gemini"


def get_max_image_prompts() -> int:
    """
    Gets the maximum number of image prompts to use for a single Short.

    Returns:
        max_prompts (int): Prompt cap
    """
    value = get_config_value("max_image_prompts", 5)
    if isinstance(value, bool):
        return 5
    try:
        return max(1, int(value))
    except (TypeError, ValueError, OverflowError):
        return 5


def _coerce_float_config(key: str, default: float, minimum: float, maximum: float) -> float:
    value = get_config_value(key, default)
    if isinstance(value, bool):
        return default
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(parsed):
        return default
    return min(maximum, max(minimum, parsed))


def get_background_music_volume() -> float:
    """Return background music volume mixed under narration."""
    return _coerce_float_config(
        "background_music_volume",
        default=0.08,
        minimum=0.0,
        maximum=1.0,
    )


def get_background_music_fade_seconds() -> float:
    """Return fade duration for background music starts and endings."""
    return _coerce_float_config(
        "background_music_fade_seconds",
        default=0.75,
        minimum=0.0,
        maximum=3.0,
    )


def get_threads() -> int:
    """
    Gets the amount of threads to use for example when writing to a file with MoviePy.

    Returns:
        threads (int): Amount of threads
    """
    value = load_config().get("threads", 2)
    if isinstance(value, bool):
        return 2
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        return 2
    return max(1, parsed)
    
def get_zip_url() -> str:
    """
    Gets the URL to the zip file containing the songs.

    Returns:
        url (str): The URL to the zip file
    """
    return get_config_value("zip_url", "")

def get_is_for_kids() -> bool:
    """
    Gets the is for kids flag from the config file.

    Returns:
        is_for_kids (bool): The is for kids flag
    """
    return _coerce_bool_config(get_config_value("is_for_kids", False), False)

def get_google_maps_scraper_zip_url() -> str:
    """
    Gets the URL to the zip file containing the Google Maps scraper.

    Returns:
        url (str): The URL to the zip file
    """
    return get_config_value("google_maps_scraper", "")

def get_google_maps_scraper_niche() -> str:
    """
    Gets the niche for the Google Maps scraper.

    Returns:
        niche (str): The niche
    """
    return get_config_value("google_maps_scraper_niche", "")

def get_scraper_timeout() -> int:
    """
    Gets the timeout for the scraper.

    Returns:
        timeout (int): The timeout
    """
    value = get_config_value("scraper_timeout", 300)
    if isinstance(value, bool):
        return 300
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return 300
    if not math.isfinite(parsed) or parsed <= 0:
        return 300
    result = int(parsed)
    return result if result > 0 else 300

def get_outreach_message_subject() -> str:
    """
    Gets the outreach message subject.

    Returns:
        subject (str): The outreach message subject
    """
    return get_config_value("outreach_message_subject", "")
    
def get_outreach_message_body_file() -> str:
    """
    Gets the outreach message body file.

    Returns:
        file (str): The outreach message body file
    """
    return get_config_value("outreach_message_body_file", "")

def get_tts_voice() -> str:
    """
    Gets the TTS voice from the config file.

    Returns:
        voice (str): The TTS voice
    """
    return get_config_value("tts_voice", "ko-KR-SunHiNeural")


def get_tts_provider() -> str:
    """
    Gets the configured TTS provider.

    Returns:
        provider (str): The TTS provider. "edge" uses Microsoft Edge TTS, "kitten" uses KittenTTS, "silent" writes a valid silent WAV for smoke tests.
    """
    raw = get_config_value("tts_provider", "edge")
    if raw is None:
        return "edge"
    return str(raw).strip().lower() or "edge"

def get_assemblyai_api_key() -> str:
    """
    Gets the AssemblyAI API key.

    Returns:
        key (str): The AssemblyAI API key
    """
    return get_config_value("assembly_ai_api_key", "")

def get_stt_provider() -> str:
    """
    Gets the configured STT provider.

    Returns:
        provider (str): The STT provider
    """
    raw = get_config_value("stt_provider", "local_whisper")
    if raw is None:
        return "local_whisper"
    return str(raw).strip().lower() or "local_whisper"

def get_whisper_model() -> str:
    """
    Gets the local Whisper model name.

    Returns:
        model (str): Whisper model name
    """
    return get_config_value("whisper_model", "base")

def get_whisper_device() -> str:
    """
    Gets the target device for Whisper inference.

    Returns:
        device (str): Whisper device
    """
    return get_config_value("whisper_device", "auto")

def get_whisper_compute_type() -> str:
    """
    Gets the compute type for Whisper inference.

    Returns:
        compute_type (str): Whisper compute type
    """
    return get_config_value("whisper_compute_type", "int8")
    
def get_subtitle_max_chars() -> int:
    """Return the preferred maximum characters per rendered subtitle chunk."""
    value = get_config_value("subtitle_max_chars", 24)
    if isinstance(value, bool):
        return 24
    try:
        return min(40, max(10, int(value)))
    except (TypeError, ValueError, OverflowError):
        return 24


def equalize_subtitles(srt_path: str, max_chars: int = 24) -> None:
    """
    Equalizes the subtitles in a SRT file.

    Args:
        srt_path (str): The path to the SRT file
        max_chars (int): The maximum amount of characters in a subtitle

    Returns:
        None
    """
    import time
    from uuid import uuid4
    import srt_equalizer

    parent_dir = os.path.dirname(os.path.abspath(srt_path)) or "."
    base_name = os.path.basename(srt_path)
    tmp_path = os.path.join(parent_dir, f".{base_name}.{os.getpid()}.{uuid4().hex[:8]}.tmp")
    try:
        srt_equalizer.equalize_srt_file(srt_path, tmp_path, max_chars)
        for attempt in range(5):
            try:
                os.replace(tmp_path, srt_path)
                break
            except PermissionError:
                if attempt == 4:
                    raise
                time.sleep(0.05 * (attempt + 1))
    except Exception:
        try:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        except OSError:
            pass
        raise
    
def get_font() -> str:
    """
    Gets the font from the config file.

    Returns:
        font (str): The font
    """
    return load_config().get("font", "bold_font.ttf")

def get_fonts_dir() -> str:
    """
    Gets the fonts directory.

    Returns:
        dir (str): The fonts directory
    """
    return os.path.join(ROOT_DIR, "fonts")

def get_imagemagick_path() -> str:
    """
    Gets the path to ImageMagick.

    Returns:
        path (str): The path to ImageMagick
    """
    return get_config_value("imagemagick_path", "")

def get_script_sentence_length() -> int:
    """
    Gets the forced script's sentence length.
    In case there is no sentence length in config, returns 6 when none

    Returns:
        length (int): Length of script's sentence
    """
    value = load_config().get("script_sentence_length")
    if value is None or isinstance(value, bool):
        return 6
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        return 6
    return max(1, parsed)

def get_news_pipeline_config() -> dict:
    """
    Gets the tech-news collection/ranking pipeline configuration.

    Returns:
        config (dict): Sanitized news pipeline configuration
    """
    defaults = {
        "enabled": True,
        "max_article_age_hours": 48,
        "max_candidates_per_source": 4,
        "max_selected_articles": 8,
        "use_llm_scoring": True,
        "sources": [
            "theverge",
            "zdnet_korea",
            "bloter",
            "etnews",
            "engadget",
            "ars_technica",
            "wired",
            "mit_technology_review",
            "apple_newsroom",
            "google_keyword",
            "microsoft_source",
            "samsung_newsroom",
            "samsung_mobile_press",
            "openai_news",
            "anthropic_news",
            "google_deepmind_blog",
            "google_news_technology",
            "ifixit_news",
            "toms_hardware",
            "meeco_news",
            "quasarzone_hardware_news",
            "quasarzone_mobile_news",
            "geeknews",
            "newstap",
            "the_edit",
        ],
        "priority_keywords": [
            "samsung",
            "galaxy",
            "battery",
            "display",
            "udc",
            "출시",
            "공개",
            "발표",
            "반도체",
            "디스플레이",
            "배터리",
        ],
        "scoring_weights": {
            "public_interest": 0.35,
            "realism": 0.30,
            "llm": 0.25,
            "keyword": 0.10,
        },
    }
    supported_sources = set(defaults["sources"])

    config_json = load_config()

    raw_config = config_json.get("news_pipeline", {})
    if not isinstance(raw_config, dict):
        raw_config = {}

    raw_sources = raw_config.get("sources", defaults["sources"])
    sources = []
    if isinstance(raw_sources, list):
        for source in raw_sources:
            normalized_source = str(source).strip()
            if (
                normalized_source in supported_sources
                and normalized_source not in sources
            ):
                sources.append(normalized_source)
    if not sources:
        sources = defaults["sources"].copy()

    raw_weights = raw_config.get("scoring_weights", {})
    if not isinstance(raw_weights, dict):
        raw_weights = {}
    scoring_weights = defaults["scoring_weights"].copy()
    for key, default_weight in defaults["scoring_weights"].items():
        raw_value = raw_weights.get(key, default_weight)
        if isinstance(raw_value, bool):
            continue
        try:
            parsed_weight = float(raw_value)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(parsed_weight):
            continue
        scoring_weights[key] = min(1.0, max(0.0, parsed_weight))
    if sum(scoring_weights.values()) <= 0:
        scoring_weights = defaults["scoring_weights"].copy()

    def read_int(key: str) -> int:
        raw_val = raw_config.get(key, defaults[key])
        if isinstance(raw_val, bool):
            return defaults[key]
        try:
            return max(1, int(raw_val))
        except (TypeError, ValueError, OverflowError):
            return defaults[key]

    raw_priority_keywords = raw_config.get(
        "priority_keywords",
        defaults["priority_keywords"],
    )
    if not isinstance(raw_priority_keywords, list):
        raw_priority_keywords = defaults["priority_keywords"].copy()
    priority_keywords = []
    for keyword in raw_priority_keywords:
        if not isinstance(keyword, str):
            continue
        cleaned_keyword = keyword.strip()
        if cleaned_keyword and cleaned_keyword not in priority_keywords:
            priority_keywords.append(cleaned_keyword)

    return {
        "enabled": _coerce_bool_config(
            raw_config.get("enabled", defaults["enabled"]), defaults["enabled"]
        ),
        "max_article_age_hours": read_int("max_article_age_hours"),
        "max_candidates_per_source": read_int("max_candidates_per_source"),
        "max_selected_articles": read_int("max_selected_articles"),
        "use_llm_scoring": _coerce_bool_config(
            raw_config.get("use_llm_scoring", defaults["use_llm_scoring"]),
            defaults["use_llm_scoring"],
        ),
        "sources": sources,
        "priority_keywords": priority_keywords,
        "scoring_weights": scoring_weights,
    }

def get_youtube_channel_config() -> dict:
    """Return YouTube channel settings from env first, then config.json.

    Public repositories should keep channel-specific identifiers out of source.
    Set these in .env/config.json for local upload automation:
    - YOUTUBE_CHANNEL_SLUG or youtube_channel.slug
    - YOUTUBE_CHANNEL_NAME or youtube_channel.name
    - YOUTUBE_CHANNEL_ID or youtube_channel.id
    """
    config = load_config()
    raw_config = config.get("youtube_channel", {})
    if not isinstance(raw_config, dict):
        raw_config = {}

    def read_setting(env_name: str, config_key: str, default: str = "") -> str:
        return (
            get_env_var(env_name, "").strip()
            or str(raw_config.get(config_key, "") or "").strip()
            or default
        )

    return {
        "slug": read_setting("YOUTUBE_CHANNEL_SLUG", "slug", "youtube-channel"),
        "name": read_setting("YOUTUBE_CHANNEL_NAME", "name", ""),
        "id": read_setting("YOUTUBE_CHANNEL_ID", "id", ""),
    }


def get_youtube_feedback_config() -> dict:
    """Return conservative bounds for 48-hour performance feedback weights."""
    raw = load_config().get("youtube_feedback", {})
    if not isinstance(raw, dict):
        raw = {}

    def number(key: str, default: float) -> float:
        raw_val = raw.get(key, default)
        if isinstance(raw_val, bool):
            return default
        try:
            parsed = float(raw_val)
        except (TypeError, ValueError):
            return default
        if not math.isfinite(parsed):
            return default
        return parsed

    minimum_sample = max(2, min(100, int(number("minimum_sample", 5))))
    shrinkage = max(1.0, min(100.0, number("shrinkage", 10.0)))
    min_weight = max(0.5, min(1.0, number("min_weight", 0.85)))
    max_weight = max(1.0, min(1.5, number("max_weight", 1.15)))
    return {
        "minimum_sample": minimum_sample,
        "shrinkage": shrinkage,
        "min_weight": min_weight,
        "max_weight": max_weight,
    }


def get_post_bridge_config() -> dict:
    """
    Gets the Post Bridge configuration with safe defaults.

    Returns:
        config (dict): Sanitized Post Bridge configuration
    """
    defaults = {
        "enabled": False,
        "api_key": "",
        "platforms": ["tiktok", "instagram"],
        "account_ids": [],
        "auto_crosspost": False,
    }
    supported_platforms = {"tiktok", "instagram"}

    config_json = load_config()
    raw_config = config_json.get("post_bridge", {})
    if not isinstance(raw_config, dict):
        raw_config = {}

    raw_platforms = raw_config.get("platforms")
    normalized_platforms = []
    seen_platforms = set()

    if raw_platforms is None:
        normalized_platforms = defaults["platforms"].copy()
    elif isinstance(raw_platforms, list):
        for platform in raw_platforms:
            normalized_platform = str(platform).strip().lower()
            if (
                normalized_platform in supported_platforms
                and normalized_platform not in seen_platforms
            ):
                normalized_platforms.append(normalized_platform)
                seen_platforms.add(normalized_platform)
    else:
        normalized_platforms = []

    raw_account_ids = raw_config.get("account_ids", defaults["account_ids"])
    normalized_account_ids = []
    if isinstance(raw_account_ids, list):
        for account_id in raw_account_ids:
            if isinstance(account_id, bool):
                continue
            try:
                normalized_account_ids.append(int(account_id))
            except (TypeError, ValueError, OverflowError):
                continue

    raw_api_key = raw_config.get("api_key")
    api_key = str(raw_api_key).strip() if raw_api_key is not None else ""
    if not api_key:
        api_key = get_env_var("POST_BRIDGE_API_KEY", "").strip()

    return {
        "enabled": _coerce_bool_config(
            raw_config.get("enabled", defaults["enabled"]), defaults["enabled"]
        ),
        "api_key": api_key,
        "platforms": normalized_platforms,
        "account_ids": normalized_account_ids,
        "auto_crosspost": _coerce_bool_config(
            raw_config.get("auto_crosspost", defaults["auto_crosspost"]),
            defaults["auto_crosspost"],
        ),
    }
