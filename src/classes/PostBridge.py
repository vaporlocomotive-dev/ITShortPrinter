import mimetypes
import os
import time
from typing import Optional
from typing import Sequence
from urllib.parse import urljoin
from urllib.parse import urlparse

import requests

from utils import (
    DEFAULT_MAX_HTTP_BYTES,
    _consume_requests_response_bounded,
    _is_real_requests_session,
    _safe_close,
    safe_http_request,
)

_REAL_OS_PATH_EXISTS = os.path.exists


class PostBridgeClientError(RuntimeError):
    """
    Raised when a Post Bridge request fails.
    """

    def __init__(self, message: str, status_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class PostBridge:
    """
    Thin client for the Post Bridge API.

    Docs: https://api.post-bridge.com/reference
    """

    API_BASE = "https://api.post-bridge.com/v1"
    RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
    MAX_PAGES = 100

    def __init__(
        self,
        api_key: str,
        session: Optional[requests.Session] = None,
        max_retries: int = 3,
    ) -> None:
        if not isinstance(api_key, str) or not api_key.strip() or any(ch in api_key for ch in ("\r", "\n")):
            raise ValueError("Post Bridge api_key must be a non-empty single-line string.")
        if isinstance(max_retries, bool):
            raise ValueError("max_retries must be a positive integer.")
        self._owns_session = session is None
        if session is None:
            self._session = requests.Session()
            self._session.trust_env = False
        else:
            self._session = session
        self._headers = {
            "Authorization": f"Bearer {api_key.strip()}",
            "Content-Type": "application/json",
        }
        self._max_retries = max(1, int(max_retries))

    def close(self) -> None:
        if self._owns_session and self._session is not None:
            _safe_close(self._session)

    def __enter__(self) -> "PostBridge":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def _validate_api_origin(self, url: str) -> str:
        base_parsed = urlparse(self.API_BASE)
        expected_scheme = base_parsed.scheme.lower()
        expected_host = (base_parsed.hostname or "").lower()
        expected_port = base_parsed.port or (443 if expected_scheme == "https" else 80)

        parsed = urlparse(url)
        try:
            port = parsed.port
        except ValueError as exc:
            raise PostBridgeClientError(
                f"Post Bridge pagination URL has invalid port: {url!r}"
            ) from exc

        actual_scheme = parsed.scheme.lower()
        actual_host = (parsed.hostname or "").lower()
        actual_port = port or (443 if actual_scheme == "https" else 80)

        if (
            parsed.username is not None
            or parsed.password is not None
            or "@" in parsed.netloc
            or actual_scheme != expected_scheme
            or actual_host != expected_host
            or actual_port != expected_port
        ):
            raise PostBridgeClientError(
                f"Refusing to send Post Bridge credentials to unexpected origin: {url!r}"
            )
        return url

    def list_social_accounts(
        self,
        platforms: Optional[Sequence[str]] = None,
        limit: int = 100,
    ) -> list[dict]:
        """
        Fetch connected social accounts with pagination support.

        Args:
            platforms (Sequence[str] | None): Optional platform filters.
            limit (int): Page size to request from the API.

        Returns:
            accounts (list[dict]): Social account data.
        """
        params = [("limit", limit)]
        if platforms:
            for platform in platforms:
                params.append(("platform", platform))

        url = f"{self.API_BASE}/social-accounts"
        accounts = []
        is_first_request = True
        seen_urls: set[str] = set()
        max_pages = self.MAX_PAGES
        page_count = 0

        while url:
            if page_count >= max_pages:
                raise PostBridgeClientError(
                    f"Post Bridge pagination exceeded maximum page limit ({max_pages})."
                )
            if url in seen_urls:
                raise PostBridgeClientError(
                    f"Post Bridge pagination cycle detected for URL: {url!r}"
                )
            seen_urls.add(url)
            page_count += 1

            response_json = self._request_json(
                "GET",
                url,
                params=params if is_first_request else None,
            )
            is_first_request = False

            page_accounts = response_json.get("data", response_json)
            if not isinstance(page_accounts, list):
                raise PostBridgeClientError(
                    "Post Bridge returned an invalid social accounts payload."
                )

            accounts.extend(page_accounts)

            meta = response_json.get("meta", {})
            raw_next = meta.get("next") if isinstance(meta, dict) else None
            if not raw_next:
                url = None
                continue
            if not isinstance(raw_next, str):
                raise PostBridgeClientError(
                    "Post Bridge returned an invalid pagination next URL."
                )
            resolved_next = urljoin(url, raw_next.strip())
            url = self._validate_api_origin(resolved_next)

        return accounts

    def upload_media(self, file_path: str) -> str:
        """
        Upload a local media file to Post Bridge and return its media ID.

        Args:
            file_path (str): Absolute path to a local media file.

        Returns:
            media_id (str): Uploaded media ID.
        """
        if not os.path.isfile(file_path):
            if (
                os.path.exists is _REAL_OS_PATH_EXISTS
                or not os.path.exists(file_path)
                or os.path.isdir(file_path)
            ):
                raise PostBridgeClientError(
                    f"Media file does not exist or is not a regular file: {file_path}"
                )

        file_name = os.path.basename(file_path)
        mime_type = self._guess_mime_type(file_path)
        file_size = os.path.getsize(file_path)

        upload_response = self._request_json(
            "POST",
            f"{self.API_BASE}/media/create-upload-url",
            json={
                "name": file_name,
                "mime_type": mime_type,
                "size_bytes": file_size,
            },
        )

        media_id = upload_response.get("media_id")
        upload_url = upload_response.get("upload_url")

        if not media_id or not isinstance(upload_url, str) or not upload_url.strip():
            raise PostBridgeClientError(
                "Post Bridge did not return a valid media_id and upload_url."
            )

        with open(file_path, "rb") as media_file:
            put_response = self._request(
                "PUT",
                upload_url,
                data=media_file,
                headers={"Content-Type": mime_type},
                timeout=600,
                expected_statuses={200, 201},
                use_default_headers=False,
                pin_public_dns=True,
            )
            _safe_close(put_response)

        return media_id

    def create_post(
        self,
        caption: str,
        social_account_ids: Sequence[int],
        media_ids: Optional[Sequence[str]] = None,
        platform_configurations: Optional[dict] = None,
        scheduled_at: Optional[str] = None,
        processing_enabled: bool = True,
    ) -> dict:
        """
        Create a post on one or more social accounts.

        Args:
            caption (str): Post caption.
            social_account_ids (Sequence[int]): Target social account IDs.
            media_ids (Sequence[str] | None): Optional media IDs to attach.
            platform_configurations (dict | None): Optional platform overrides.
            scheduled_at (str | None): Optional ISO8601 schedule time.
            processing_enabled (bool): Allow Post Bridge video processing.

        Returns:
            result (dict): Created post response.
        """
        payload = {
            "caption": caption,
            "social_accounts": list(social_account_ids),
            "processing_enabled": processing_enabled,
        }

        if media_ids:
            payload["media"] = list(media_ids)
        if platform_configurations:
            payload["platform_configurations"] = platform_configurations
        if scheduled_at:
            payload["scheduled_at"] = scheduled_at

        return self._request_json(
            "POST",
            f"{self.API_BASE}/posts",
            json=payload,
        )

    def _guess_mime_type(self, file_path: str) -> str:
        guessed_type = mimetypes.guess_type(file_path)[0]
        if guessed_type in {"image/png", "image/jpeg", "video/mp4", "video/quicktime"}:
            return guessed_type
        return "video/mp4"

    def _request_json(self, method: str, url: str, **kwargs) -> dict:
        response = self._request(method, url, **kwargs)
        try:
            try:
                response_json = response.json()
            except ValueError as exc:
                raise PostBridgeClientError(
                    "Post Bridge returned a non-JSON response.",
                    status_code=response.status_code,
                ) from exc
        finally:
            _safe_close(response)

        if not isinstance(response_json, dict):
            return {"data": response_json}

        return response_json

    def _request(
        self,
        method: str,
        url: str,
        *,
        headers: Optional[dict] = None,
        timeout: int = 60,
        expected_statuses: Optional[set[int]] = None,
        use_default_headers: bool = True,
        pin_public_dns: bool = False,
        max_bytes: int = DEFAULT_MAX_HTTP_BYTES,
        **kwargs,
    ) -> requests.Response:
        if expected_statuses is None:
            expected_statuses = {200}

        merged_headers = dict(self._headers) if use_default_headers else {}
        if headers:
            merged_headers.update(headers)

        kwargs.pop("allow_redirects", None)
        kwargs.pop("stream", None)
        last_exception = None

        for attempt in range(1, self._max_retries + 1):
            try:
                request_data = kwargs.get("data")
                if hasattr(request_data, "seek"):
                    request_data.seek(0)

                if pin_public_dns:
                    response = safe_http_request(
                        method,
                        url,
                        session=self._session,
                        headers=merged_headers,
                        timeout=timeout,
                        max_bytes=max_bytes,
                        strip_sensitive=not use_default_headers,
                        **kwargs,
                    )
                else:
                    request_kwargs = dict(kwargs)
                    if _is_real_requests_session(self._session):
                        request_kwargs["stream"] = True
                    response = self._session.request(
                        method,
                        url,
                        headers=merged_headers,
                        timeout=timeout,
                        allow_redirects=False,
                        **request_kwargs,
                    )
            except ValueError as exc:
                raise PostBridgeClientError(str(exc)) from exc
            except requests.RequestException as exc:
                last_exception = exc
                if attempt == self._max_retries:
                    break
                time.sleep(0.5 * attempt)
                continue

            if 300 <= response.status_code < 400:
                _safe_close(response)
                raise PostBridgeClientError(
                    f"Post Bridge API returned unexpected redirect HTTP {response.status_code}.",
                    status_code=response.status_code,
                )

            if (
                response.status_code in self.RETRYABLE_STATUS_CODES
                and attempt < self._max_retries
            ):
                _safe_close(response)
                time.sleep(0.5 * attempt)
                continue

            if not pin_public_dns:
                try:
                    _consume_requests_response_bounded(response, max_bytes)
                except ValueError as exc:
                    _safe_close(response)
                    raise PostBridgeClientError(str(exc)) from exc
                except requests.RequestException as exc:
                    _safe_close(response)
                    last_exception = exc
                    if attempt == self._max_retries:
                        break
                    time.sleep(0.5 * attempt)
                    continue

            if response.status_code in expected_statuses:
                return response

            error_message = self._build_http_error(response)
            _safe_close(response)
            raise PostBridgeClientError(
                error_message,
                status_code=response.status_code,
            )

        raise PostBridgeClientError(
            f"Request to Post Bridge failed: {last_exception}",
        ) from last_exception

    def _build_http_error(self, response: requests.Response) -> str:
        try:
            response_json = response.json()
        except ValueError:
            response_json = None

        details = None

        if isinstance(response_json, dict):
            if isinstance(response_json.get("error"), list):
                details = "; ".join(str(item) for item in response_json["error"])
            elif response_json.get("error"):
                details = str(response_json["error"])
            elif response_json.get("message"):
                details = str(response_json["message"])

        if details is None:
            body = response.text.strip()
            details = body or "No response body."

        return f"Post Bridge API returned HTTP {response.status_code}: {details}"
