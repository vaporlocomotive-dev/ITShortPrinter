import json
import os
import tempfile
import time

from typing import List
from config import ROOT_DIR


def _write_json_atomic(path: str, payload: dict) -> None:
    """Serialize payload to JSON and atomically replace path via a unique sibling temp file."""
    serialized = json.dumps(payload, indent=4, ensure_ascii=False)
    target_dir = os.path.dirname(os.path.abspath(path))
    os.makedirs(target_dir, exist_ok=True)
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target_dir,
            prefix=f".{os.path.basename(path)}.",
            suffix=".tmp",
            delete=False,
        ) as tmp_file:
            tmp_path = tmp_file.name
            tmp_file.write(serialized)
            tmp_file.flush()
            os.fsync(tmp_file.fileno())
        for attempt in range(8):
            try:
                os.replace(tmp_path, path)
                tmp_path = None
                break
            except PermissionError:
                if attempt == 7:
                    raise
                time.sleep(0.01 * (attempt + 1))
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

def get_cache_path() -> str:
    """
    Gets the path to the cache file.

    Returns:
        path (str): The path to the cache folder
    """
    return os.path.join(ROOT_DIR, '.mp')

def get_afm_cache_path() -> str:
    """
    Gets the path to the Affiliate Marketing cache file.

    Returns:
        path (str): The path to the AFM cache folder
    """
    return os.path.join(get_cache_path(), 'afm.json')

def get_twitter_cache_path() -> str:
    """
    Gets the path to the Twitter cache file.

    Returns:
        path (str): The path to the Twitter cache folder
    """
    return os.path.join(get_cache_path(), 'twitter.json')

def get_youtube_cache_path() -> str:
    """
    Gets the path to the YouTube cache file.

    Returns:
        path (str): The path to the YouTube cache folder
    """
    return os.path.join(get_cache_path(), 'youtube.json')

def get_provider_cache_path(provider: str) -> str:
    """
    Gets the cache path for a supported account provider.

    Args:
        provider (str): The provider name ("twitter" or "youtube")

    Returns:
        path (str): The provider-specific cache path

    Raises:
        ValueError: If the provider is unsupported
    """
    if provider == "twitter":
        return get_twitter_cache_path()
    if provider == "youtube":
        return get_youtube_cache_path()

    raise ValueError(f"Unsupported provider '{provider}'. Expected 'twitter' or 'youtube'.")

def _read_json_dict(path: str, *, strict: bool = False, raise_on_os_error: bool = False) -> dict:
    """Read a JSON object cache file.

    When ``strict=True``, return ``{}`` only if the file does not exist and
    propagate read/parse/type errors so mutators never wipe existing state.
    When ``raise_on_os_error=True``, propagate ``OSError`` (e.g. Windows lock)
    while still allowing recovery from empty/corrupt JSON files.
    """
    if not os.path.exists(path):
        return {}
    try:
        with open(path, 'r', encoding='utf-8') as file:
            parsed = json.load(file)
    except OSError:
        if strict or raise_on_os_error:
            raise
        return {}
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        if strict:
            raise
        return {}
    if not isinstance(parsed, dict):
        if strict:
            raise ValueError(f"Cache file must contain a JSON object: {path}")
        return {}
    return parsed


def get_accounts(provider: str) -> List[dict]:
    """
    Gets the accounts from the cache.

    Args:
        provider (str): The provider to get the accounts for

    Returns:
        account (List[dict]): The accounts
    """
    cache_path = get_provider_cache_path(provider)
    os.makedirs(get_cache_path(), exist_ok=True)

    if not os.path.exists(cache_path):
        # Create the cache file
        _write_json_atomic(cache_path, {"accounts": []})

    parsed = _read_json_dict(cache_path)
    accounts = parsed.get('accounts', [])
    if not isinstance(accounts, list):
        return []
    return [account for account in accounts if isinstance(account, dict)]

def add_account(provider: str, account: dict) -> None:
    """
    Adds an account to the cache.

    Args:
        provider (str): The provider to add the account to ("twitter" or "youtube")
        account (dict): The account to add

    Returns:
        None
    """
    cache_path = get_provider_cache_path(provider)
    os.makedirs(get_cache_path(), exist_ok=True)
    parsed = _read_json_dict(cache_path, strict=True)
    raw_accounts = parsed.get('accounts', [])
    if not isinstance(raw_accounts, list):
        raise ValueError(f"Cache accounts field must be a list: {cache_path}")
    accounts = [item for item in raw_accounts if isinstance(item, dict)]
    accounts.append(account)
    parsed['accounts'] = accounts
    _write_json_atomic(cache_path, parsed)

def remove_account(provider: str, account_id: str) -> None:
    """
    Removes an account from the cache.

    Args:
        provider (str): The provider to remove the account from ("twitter" or "youtube")
        account_id (str): The ID of the account to remove

    Returns:
        None
    """
    cache_path = get_provider_cache_path(provider)
    os.makedirs(get_cache_path(), exist_ok=True)
    parsed = _read_json_dict(cache_path, strict=True)
    raw_accounts = parsed.get('accounts', [])
    if not isinstance(raw_accounts, list):
        raise ValueError(f"Cache accounts field must be a list: {cache_path}")
    parsed['accounts'] = [
        account
        for account in raw_accounts
        if isinstance(account, dict) and account.get('id') != account_id
    ]
    _write_json_atomic(cache_path, parsed)

def get_products() -> List[dict]:
    """
    Gets the products from the cache.

    Returns:
        products (List[dict]): The products
    """
    os.makedirs(get_cache_path(), exist_ok=True)
    if not os.path.exists(get_afm_cache_path()):
        # Create the cache file
        _write_json_atomic(get_afm_cache_path(), {"products": []})

    parsed = _read_json_dict(get_afm_cache_path())
    products = parsed.get("products", [])
    if not isinstance(products, list):
        return []
    return [product for product in products if isinstance(product, dict)]
    
def add_product(product: dict) -> None:
    """
    Adds a product to the cache.

    Args:
        product (dict): The product to add

    Returns:
        None
    """
    cache_path = get_afm_cache_path()
    os.makedirs(get_cache_path(), exist_ok=True)
    parsed = _read_json_dict(cache_path, strict=True)
    raw_products = parsed.get("products", [])
    if not isinstance(raw_products, list):
        raise ValueError(f"Cache products field must be a list: {cache_path}")
    products = [item for item in raw_products if isinstance(item, dict)]
    products.append(product)
    parsed["products"] = products
    _write_json_atomic(cache_path, parsed)
    
def get_results_cache_path() -> str:
    """
    Gets the path to the results cache file.

    Returns:
        path (str): The path to the results cache folder
    """
    return os.path.join(get_cache_path(), 'scraper_results.csv')

def get_news_cache_path() -> str:
    """
    Gets the path to the collected news cache file.

    Returns:
        path (str): The path to the news cache file
    """
    return os.path.join(get_cache_path(), 'news.json')

def _ensure_news_cache() -> None:
    cache_path = get_news_cache_path()
    os.makedirs(get_cache_path(), exist_ok=True)
    if not os.path.exists(cache_path):
        _write_json_atomic(cache_path, {"processed_urls": [], "latest_candidates": []})

def get_processed_news_urls() -> List[str]:
    """
    Gets previously processed news article URLs.

    Returns:
        urls (List[str]): List of processed URLs
    """
    _ensure_news_cache()

    parsed = _read_json_dict(get_news_cache_path())

    urls = parsed.get("processed_urls", [])
    if not isinstance(urls, list):
        return []

    return [url.strip() for url in urls if isinstance(url, str) and url.strip()]

def mark_news_processed(url: str) -> None:
    """
    Marks a news URL as processed.

    Args:
        url (str): Article URL

    Returns:
        None
    """
    if not isinstance(url, str):
        return
    normalized_url = url.strip()
    if not normalized_url:
        return

    _ensure_news_cache()

    parsed = _read_json_dict(get_news_cache_path(), raise_on_os_error=True)

    raw_urls = parsed.get("processed_urls", [])
    if not isinstance(raw_urls, list):
        processed_urls = []
    else:
        processed_urls = [u.strip() for u in raw_urls if isinstance(u, str) and u.strip()]

    if normalized_url not in processed_urls:
        processed_urls.append(normalized_url)

    parsed["processed_urls"] = processed_urls[-500:]

    _write_json_atomic(get_news_cache_path(), parsed)

def save_latest_news_candidates(candidates: List[dict]) -> None:
    """
    Saves the latest ranked news candidates for later inspection.

    Args:
        candidates (List[dict]): Ranked candidates

    Returns:
        None
    """
    _ensure_news_cache()

    parsed = _read_json_dict(get_news_cache_path(), raise_on_os_error=True)

    parsed["latest_candidates"] = candidates

    _write_json_atomic(get_news_cache_path(), parsed)

def get_latest_news_candidates() -> List[dict]:
    """
    Gets the latest ranked news candidates.

    Returns:
        candidates (List[dict]): Latest candidates
    """
    _ensure_news_cache()

    parsed = _read_json_dict(get_news_cache_path())

    candidates = parsed.get("latest_candidates", [])
    if not isinstance(candidates, list):
        return []

    return [candidate for candidate in candidates if isinstance(candidate, dict)]
