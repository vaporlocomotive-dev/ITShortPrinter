import email.message
import errno
import http.client
import ipaddress
import os
import random
import shutil
import socket
import stat
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
import platform
from collections.abc import Mapping, Sequence
from pathlib import Path, PureWindowsPath
from unittest.mock import NonCallableMock
from urllib.parse import urljoin, urlparse

from status import *
from config import *

try:
    import requests as _requests_module
    from requests.adapters import HTTPAdapter as _RequestsHTTPAdapter
    import urllib3 as _urllib3_module

    _REAL_REQUESTS_GET = _requests_module.get
    _REAL_REQUESTS_POST = _requests_module.post
    _REAL_REQUESTS_REQUEST = _requests_module.request
    _REAL_SESSION_CLASS = _requests_module.Session
    _REAL_SESSION_GET = _requests_module.Session.get
    _REAL_SESSION_POST = _requests_module.Session.post
    _REAL_SESSION_REQUEST = _requests_module.Session.request
    _REAL_SESSION_SEND = _requests_module.Session.send
    _REAL_RESPONSE_CLASS = _requests_module.Response
except ImportError:  # pragma: no cover
    _requests_module = None
    _RequestsHTTPAdapter = None
    _urllib3_module = None
    _REAL_REQUESTS_GET = None
    _REAL_REQUESTS_POST = None
    _REAL_REQUESTS_REQUEST = None
    _REAL_SESSION_CLASS = None
    _REAL_SESSION_GET = None
    _REAL_SESSION_POST = None
    _REAL_SESSION_REQUEST = None
    _REAL_SESSION_SEND = None
    _REAL_RESPONSE_CLASS = None

_REAL_URLOPEN = urllib.request.urlopen

AUDIO_EXTENSIONS = (".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac")
DEFAULT_SONG_ARCHIVE_URLS = []
DEFAULT_MAX_HTTP_BYTES = 25 * 1024 * 1024
DEFAULT_MAX_ARCHIVE_BYTES = 100 * 1024 * 1024
DEFAULT_MAX_REDIRECTS = 5
_HTTP_CHUNK_SIZE = 64 * 1024
_ZIP_COPY_CHUNK_SIZE = 64 * 1024
_REDIRECT_STATUS_CODES = frozenset({301, 302, 303, 307, 308})
_SENSITIVE_REDIRECT_HEADERS = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "cookie",
        "x-api-key",
        "x-goog-api-key",
    }
)
_WINDOWS_RESERVED_DEVICE_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)
_NAT64_WELL_KNOWN_PREFIX = ipaddress.IPv6Network("64:ff9b::/96")
_NAT64_LOCAL_PREFIX = ipaddress.IPv6Network("64:ff9b:1::/48")
_BLOCKED_METADATA_IPS = frozenset(
    {
        ipaddress.ip_address("169.254.169.254"),
        ipaddress.ip_address("fd00:ec2::254"),
    }
)
TEMP_MEDIA_EXTENSIONS = {
    ".aac",
    ".flac",
    ".jpeg",
    ".jpg",
    ".m4a",
    ".mp3",
    ".mp4",
    ".ogg",
    ".png",
    ".srt",
    ".wav",
    ".webp",
}


def close_running_selenium_instances() -> None:
    """
    Closes any running Selenium instances.

    Returns:
        None
    """
    try:
        info(" => Closing running Selenium instances...")

        # Kill all running Firefox instances
        if platform.system() == "Windows":
            os.system("taskkill /f /im firefox.exe")
        else:
            os.system("pkill firefox")

        success(" => Closed running Selenium instances.")

    except Exception as e:
        error(f"Error occurred while closing running Selenium instances: {str(e)}")


def build_url(youtube_video_id: str) -> str:
    """
    Builds the URL to the YouTube video.

    Args:
        youtube_video_id (str): The YouTube video ID.

    Returns:
        url (str): The URL to the YouTube video.
    """
    return f"https://www.youtube.com/watch?v={youtube_video_id}"


def rem_temp_files() -> None:
    """
    Removes top-level temporary media files in the `.mp` directory.

    Operational folders such as batch manifests, upload screenshots, script
    reviews, and queued Hermes images are kept intact.

    Returns:
        None
    """
    mp_dir = os.path.join(ROOT_DIR, ".mp")
    os.makedirs(mp_dir, exist_ok=True)

    with os.scandir(mp_dir) as entries:
        for entry in entries:
            try:
                is_file = entry.is_file()
            except OSError:
                continue
            if not is_file:
                continue
            if Path(entry.name).suffix.lower() in TEMP_MEDIA_EXTENSIONS:
                try:
                    os.remove(entry.path)
                except (FileNotFoundError, PermissionError):
                    continue


def validate_http_url(url: str) -> str:
    """Validate that a URL uses an http or https scheme with a valid host and no userinfo."""
    if not isinstance(url, str) or not url:
        raise ValueError(f"Unsupported URL (expected http or https with host): {url!r}")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in url):
        raise ValueError(f"Unsupported URL containing control characters: {url!r}")

    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or not parsed.hostname:
        raise ValueError(f"Unsupported URL (expected http or https with host): {url!r}")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise ValueError(f"Refusing URL with userinfo: {url!r}")
    if any(ch.isspace() for ch in parsed.netloc) or "\\" in parsed.netloc:
        raise ValueError(f"Unsupported URL host syntax: {url!r}")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"Invalid port in URL {url!r}: {exc}") from exc
    if port is not None and not (1 <= port <= 65535):
        raise ValueError(f"Invalid port in URL {url!r}: {port}")
    return url


def _parse_ip_literal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Parse standard and legacy numeric IP literals without invoking DNS."""
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        pass
    try:
        packed = socket.inet_aton(host)
    except OSError:
        return None
    return ipaddress.IPv4Address(packed)


def _normalize_hostname(raw_host: str, *, source: str = "") -> str:
    """Normalize a hostname using IDNA (for non-ASCII) and lowercase without trailing dots."""
    host = (raw_host or "").strip()
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    if not host or "%" in host:
        label = f": {source!r}" if source else ""
        raise ValueError(f"Unsupported URL host{label}")
    if not host.isascii():
        try:
            host = host.encode("idna").decode("ascii")
        except UnicodeError as exc:
            label = f" in URL {source!r}" if source else ""
            raise ValueError(f"Invalid IDNA hostname{label}: {exc}") from exc
    host = host.rstrip(".").lower()
    if not host or "%" in host:
        label = f": {source!r}" if source else ""
        raise ValueError(f"Unsupported URL host{label}")
    return host


def _validate_public_ip(
    ip: ipaddress.IPv4Address | ipaddress.IPv6Address,
    *,
    source: str = "",
) -> None:
    """Reject non-globally-routable, loopback, private, link-local, or metadata IPs."""
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            _validate_public_ip(ip.ipv4_mapped, source=source)
        if ip.sixtofour is not None:
            _validate_public_ip(ip.sixtofour, source=source)
        if ip.teredo is not None:
            for teredo_ip in ip.teredo:
                _validate_public_ip(teredo_ip, source=source)
        if ip in _NAT64_WELL_KNOWN_PREFIX or ip in _NAT64_LOCAL_PREFIX:
            embedded_ipv4 = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
            _validate_public_ip(embedded_ipv4, source=source)

    if (
        ip in _BLOCKED_METADATA_IPS
        or ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    ):
        label = f" ({source})" if source else ""
        raise ValueError(f"Refusing non-public IP address {ip}{label}")


def _resolve_host_ips(
    hostname: str,
    port: int,
) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """Resolve hostname to unique IP address objects via socket.getaddrinfo."""
    infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    ips: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    seen: set[ipaddress.IPv4Address | ipaddress.IPv6Address] = set()
    for _family, _socktype, _proto, _canonname, sockaddr in infos:
        raw_ip = str(sockaddr[0]).split("%", 1)[0]
        ip_obj = ipaddress.ip_address(raw_ip)
        if ip_obj not in seen:
            seen.add(ip_obj)
            ips.append(ip_obj)
    return ips


def _validate_and_resolve_public_url(
    url: str,
    *,
    resolve_dns: bool = True,
    allow_unresolved: bool = False,
) -> tuple[str, list[str]]:
    """Validate an http(s) URL against SSRF targets and return (url, resolved_ips)."""
    validate_http_url(url)
    parsed = urlparse(url)
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    host = _normalize_hostname(parsed.hostname or "", source=url)

    if (
        host == "localhost"
        or host.endswith(".localhost")
        or host == "local"
        or host.endswith(".local")
        or host == "metadata.google.internal"
        or host.endswith(".metadata.google.internal")
    ):
        raise ValueError(f"Refusing internal/metadata hostname in URL: {url!r}")

    literal_ip = _parse_ip_literal(host)
    if literal_ip is not None:
        _validate_public_ip(literal_ip, source=url)
        return url, [str(literal_ip)]

    if resolve_dns:
        try:
            resolved_ips = _resolve_host_ips(host, port)
        except socket.gaierror as exc:
            if allow_unresolved:
                return url, []
            raise ValueError(f"Could not resolve hostname {host!r} for URL {url!r}: {exc}") from exc
        if not resolved_ips:
            raise ValueError(f"Hostname {host!r} resolved to no IP addresses")
        for ip_obj in resolved_ips:
            _validate_public_ip(ip_obj, source=host)
        return url, [str(ip_obj) for ip_obj in resolved_ips]

    return url, []


def validate_public_http_url(
    url: str,
    *,
    resolve_dns: bool = True,
    allow_unresolved: bool = False,
) -> str:
    """Validate an http(s) URL against SSRF targets (localhost, metadata, private IPs)."""
    validated_url, _ = _validate_and_resolve_public_url(
        url,
        resolve_dns=resolve_dns,
        allow_unresolved=allow_unresolved,
    )
    return validated_url


def _url_origin(url: str) -> tuple[str, str, int]:
    """Return normalized (scheme, hostname, effective_port) for origin comparisons."""
    parsed = urlparse(url)
    scheme = (parsed.scheme or "").lower()
    host = _normalize_hostname(parsed.hostname or "", source=url)
    port = parsed.port or (443 if scheme == "https" else 80)
    return (scheme, host, port)


def _should_strip_sensitive_headers(
    initial_origin: tuple[str, str, int],
    target_origin: tuple[str, str, int],
) -> bool:
    """Strip credentials when a redirect changes host/port or downgrades https -> http."""
    init_scheme, init_host, init_port = initial_origin
    target_scheme, target_host, target_port = target_origin
    if target_host != init_host or target_port != init_port:
        return True
    if init_scheme == "https" and target_scheme == "http":
        return True
    return False


def _build_hop_headers(
    headers: Mapping[str, str] | None,
    session_headers,
    *,
    strip_sensitive: bool,
) -> dict[str, str | None] | None:
    if not strip_sensitive:
        return dict(headers) if headers is not None else None

    filtered: dict[str, str | None] = {}
    if headers is not None:
        for key, value in headers.items():
            if str(key).lower() not in _SENSITIVE_REDIRECT_HEADERS:
                filtered[key] = value

    if isinstance(session_headers, Mapping):
        for key in session_headers.keys():
            if str(key).lower() in _SENSITIVE_REDIRECT_HEADERS:
                filtered[key] = None

    if headers is None and not filtered:
        return None
    return filtered


def _host_matches_pinned(conn_host: str, expected_host: str, resolved_ips: Sequence[str]) -> bool:
    try:
        normalized = _normalize_hostname(conn_host)
    except ValueError:
        return False
    return normalized == expected_host or normalized in resolved_ips


def _connect_pinned_ips(
    resolved_ips: Sequence[str],
    port: int,
    timeout=None,
    *,
    source_address=None,
    socket_options=None,
) -> socket.socket:
    """Connect directly to one of the pre-validated IP addresses without re-resolving DNS."""
    if not resolved_ips:
        raise OSError("No pre-validated IP addresses available for pinned connection")

    last_err: OSError | None = None
    for raw_ip in resolved_ips:
        ip_obj = ipaddress.ip_address(str(raw_ip))
        family = socket.AF_INET6 if isinstance(ip_obj, ipaddress.IPv6Address) else socket.AF_INET
        sockaddr = (str(ip_obj), port, 0, 0) if family == socket.AF_INET6 else (str(ip_obj), port)
        sock = None
        try:
            sock = socket.socket(family, socket.SOCK_STREAM)
            if socket_options:
                for opt in socket_options:
                    sock.setsockopt(*opt)
            if (
                timeout is not None
                and timeout is not socket._GLOBAL_DEFAULT_TIMEOUT
                and isinstance(timeout, (int, float))
            ):
                sock.settimeout(timeout)
            if source_address:
                sock.bind(source_address)
            sock.connect(sockaddr)
            return sock
        except OSError as exc:
            last_err = exc
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
    assert last_err is not None
    raise last_err


def _is_real_requests_callable(fn) -> bool:
    return fn is _REAL_REQUESTS_GET or (
        getattr(fn, "__func__", None) is _REAL_SESSION_GET
        and _is_real_requests_session(getattr(fn, "__self__", None))
    )


def _is_real_requests_method_callable(fn) -> bool:
    if fn is None or _REAL_REQUESTS_REQUEST is None:
        return False
    if fn in (_REAL_REQUESTS_GET, _REAL_REQUESTS_POST, _REAL_REQUESTS_REQUEST):
        return True
    func = getattr(fn, "__func__", None)
    self_obj = getattr(fn, "__self__", None)
    if func in (_REAL_SESSION_GET, _REAL_SESSION_POST, _REAL_SESSION_REQUEST):
        return _is_real_requests_session(self_obj)
    return False


def _is_real_requests_session(session) -> bool:
    return (
        _REAL_SESSION_CLASS is not None
        and isinstance(session, _REAL_SESSION_CLASS)
        and getattr(type(session), "get", None) is _REAL_SESSION_GET
        and "get" not in getattr(session, "__dict__", {})
        and getattr(type(session), "post", None) is _REAL_SESSION_POST
        and "post" not in getattr(session, "__dict__", {})
        and getattr(type(session), "request", None) is _REAL_SESSION_REQUEST
        and "request" not in getattr(session, "__dict__", {})
        and getattr(type(session), "send", None) is _REAL_SESSION_SEND
        and "send" not in getattr(session, "__dict__", {})
    )


if _RequestsHTTPAdapter is not None and _urllib3_module is not None:

    class _NoProxyHTTPAdapter(_RequestsHTTPAdapter):
        """HTTPAdapter that disables proxy usage for SSRF-protected requests."""

        def proxy_manager_for(self, proxy, **proxy_kwargs):
            raise ValueError("Proxies are disabled for SSRF-protected requests")

    class _PinnedHTTPAdapter(_NoProxyHTTPAdapter):
        """HTTPAdapter that pins TCP connections to pre-validated IPs while keeping Host/SNI."""

        def __init__(
            self,
            expected_host: str,
            resolved_ips: tuple[str, ...],
            **kwargs,
        ) -> None:
            self._expected_host = expected_host
            self._resolved_ips = resolved_ips
            super().__init__(**kwargs)

        def init_poolmanager(self, connections, maxsize, block=False, **pool_kwargs):
            super().init_poolmanager(connections, maxsize, block=block, **pool_kwargs)
            expected_host = self._expected_host
            resolved_ips = self._resolved_ips

            def _pinned_new_conn(conn_self):
                if not _host_matches_pinned(conn_self.host, expected_host, resolved_ips):
                    raise _urllib3_module.exceptions.NewConnectionError(
                        conn_self,
                        f"Refusing connection to unpinned host {conn_self.host!r} (expected {expected_host!r})",
                    )
                try:
                    sock = _connect_pinned_ips(
                        resolved_ips,
                        conn_self.port,
                        timeout=conn_self.timeout,
                        source_address=conn_self.source_address,
                        socket_options=conn_self.socket_options,
                    )
                except TimeoutError as exc:
                    raise _urllib3_module.exceptions.ConnectTimeoutError(
                        conn_self,
                        f"Connection to {conn_self.host} timed out. (connect timeout={conn_self.timeout})",
                    ) from exc
                except OSError as exc:
                    raise _urllib3_module.exceptions.NewConnectionError(
                        conn_self,
                        f"Failed to establish a new connection: {exc}",
                    ) from exc
                sys.audit("http.client.connect", conn_self, conn_self.host, conn_self.port)
                return sock

            class _PinnedHTTPConnection(_urllib3_module.connection.HTTPConnection):
                _new_conn = _pinned_new_conn

            class _PinnedHTTPSConnection(_urllib3_module.connection.HTTPSConnection):
                _new_conn = _pinned_new_conn

            class _PinnedHTTPConnectionPool(_urllib3_module.HTTPConnectionPool):
                ConnectionCls = _PinnedHTTPConnection

            class _PinnedHTTPSConnectionPool(_urllib3_module.HTTPSConnectionPool):
                ConnectionCls = _PinnedHTTPSConnection

            self.poolmanager.pool_classes_by_scheme = {
                "http": _PinnedHTTPConnectionPool,
                "https": _PinnedHTTPSConnectionPool,
            }

else:  # pragma: no cover
    _NoProxyHTTPAdapter = None
    _PinnedHTTPAdapter = None


def _copy_base_session_config(
    target_session,
    base_session,
    *,
    strip_sensitive: bool = False,
) -> None:
    if base_session is None:
        return
    target_session.headers.clear()
    target_session.verify = base_session.verify
    target_session.cert = base_session.cert
    if not strip_sensitive:
        if isinstance(getattr(base_session, "headers", None), Mapping):
            for key, value in base_session.headers.items():
                target_session.headers[key] = value
        target_session.params = base_session.params
        target_session.hooks = base_session.hooks
        target_session.cookies.update(base_session.cookies)
        target_session.auth = base_session.auth


def _build_no_proxy_requests_session(*, base_session=None, strip_sensitive: bool = False):
    tmp_session = _REAL_SESSION_CLASS()
    adapter = _NoProxyHTTPAdapter()
    tmp_session.trust_env = False
    tmp_session.mount("http://", adapter)
    tmp_session.mount("https://", adapter)
    _copy_base_session_config(tmp_session, base_session, strip_sensitive=strip_sensitive)
    return tmp_session, adapter


def _build_pinned_requests_session(
    expected_host: str,
    resolved_ips: tuple[str, ...],
    *,
    base_session=None,
    strip_sensitive: bool = False,
):
    pinned_session = _REAL_SESSION_CLASS()
    adapter = _PinnedHTTPAdapter(expected_host, resolved_ips)
    pinned_session.trust_env = False
    pinned_session.mount("http://", adapter)
    pinned_session.mount("https://", adapter)
    _copy_base_session_config(pinned_session, base_session, strip_sensitive=strip_sensitive)
    return pinned_session, adapter


def _get_header_ci(headers, name: str) -> str | None:
    if headers is None or isinstance(headers, NonCallableMock):
        return None
    if isinstance(headers, email.message.Message):
        val = headers.get(name)
        return str(val) if val is not None else None
    if isinstance(headers, Mapping):
        target = name.lower()
        for key, value in headers.items():
            if str(key).lower() == target and value is not None:
                return str(value)
    return None


def _check_content_length_header(headers, max_bytes: int) -> None:
    raw_length = _get_header_ci(headers, "Content-Length")
    if raw_length is None:
        return
    try:
        declared_length = int(raw_length.strip())
    except ValueError:
        return
    if declared_length > max_bytes:
        raise ValueError(
            f"HTTP response Content-Length {declared_length} exceeds limit of {max_bytes} bytes"
        )


def _safe_close(obj) -> None:
    close_fn = getattr(obj, "close", None)
    if callable(close_fn):
        try:
            close_fn()
        except Exception:
            pass


def _consume_requests_response_bounded(response, max_bytes: int) -> None:
    """Enforce max_bytes on a requests-compatible Response via streaming or buffered size."""
    _check_content_length_header(getattr(response, "headers", None), max_bytes)

    if _REAL_RESPONSE_CLASS is not None and isinstance(response, _REAL_RESPONSE_CLASS):
        if response._content is False:
            chunks: list[bytes] = []
            total = 0
            try:
                for chunk in response.iter_content(chunk_size=_HTTP_CHUNK_SIZE):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > max_bytes:
                        raise ValueError(
                            f"HTTP response body exceeded maximum allowed size of {max_bytes} bytes"
                        )
                    chunks.append(chunk)
            finally:
                _safe_close(response)
            response._content = b"".join(chunks)
            response._content_consumed = True
        elif isinstance(response._content, (bytes, bytearray)) and len(response._content) > max_bytes:
            _safe_close(response)
            raise ValueError(
                f"HTTP response body size {len(response._content)} exceeds limit of {max_bytes} bytes"
            )
        return

    iter_fn = getattr(response, "iter_content", None)
    is_unconfigured_mock_iter = (
        isinstance(iter_fn, NonCallableMock)
        and getattr(iter_fn, "side_effect", None) is None
        and isinstance(getattr(iter_fn, "return_value", None), NonCallableMock)
    )
    if callable(iter_fn) and not is_unconfigured_mock_iter:
        chunks = []
        total = 0
        try:
            for chunk in iter_fn(chunk_size=_HTTP_CHUNK_SIZE):
                if not chunk:
                    continue
                if isinstance(chunk, str):
                    chunk_bytes = chunk.encode("utf-8")
                else:
                    chunk_bytes = bytes(chunk)
                total += len(chunk_bytes)
                if total > max_bytes:
                    raise ValueError(
                        f"HTTP response body exceeded maximum allowed size of {max_bytes} bytes"
                    )
                chunks.append(chunk_bytes)
        finally:
            _safe_close(response)
        body = b"".join(chunks)
        try:
            response.content = body
        except AttributeError:
            pass
        return

    raw_content = getattr(response, "content", None)
    if isinstance(raw_content, (bytes, bytearray)) and len(raw_content) > max_bytes:
        _safe_close(response)
        raise ValueError(
            f"HTTP response body size {len(raw_content)} exceeds limit of {max_bytes} bytes"
        )

    raw_text = getattr(response, "text", None)
    if isinstance(raw_text, str):
        encoded_size = len(raw_text.encode("utf-8"))
        if encoded_size > max_bytes:
            _safe_close(response)
            raise ValueError(
                f"HTTP response text size {encoded_size} exceeds limit of {max_bytes} bytes"
            )


def safe_http_request(
    method: str,
    url: str,
    *,
    session=None,
    requester=None,
    headers: Mapping[str, str] | None = None,
    params=None,
    data=None,
    json=None,
    timeout: int | float = 60,
    max_bytes: int = DEFAULT_MAX_HTTP_BYTES,
    resolve_dns: bool | None = None,
    allow_private: bool = False,
    strip_sensitive: bool = False,
    **kwargs,
):
    """Send an HTTP(S) request with SSRF validation, DNS pinning, no redirects, and bounded body reads."""
    extra_kwargs = dict(kwargs)
    extra_kwargs.pop("allow_redirects", None)
    extra_kwargs.pop("stream", None)

    req_mod = None
    if session is not None:
        use_real_transport = _is_real_requests_session(session)
        base_session = session if use_real_transport else None
    elif requester is not None:
        use_real_transport = _is_real_requests_method_callable(requester)
        maybe_self = getattr(requester, "__self__", None)
        base_session = (
            maybe_self
            if (use_real_transport and _is_real_requests_session(maybe_self))
            else None
        )
    else:
        import requests as req_mod

        use_real_transport = _is_real_requests_method_callable(req_mod.request)
        base_session = None

    common_kwargs: dict = dict(extra_kwargs)
    if headers is not None:
        common_kwargs["headers"] = headers
    if params is not None:
        common_kwargs["params"] = params
    if data is not None:
        common_kwargs["data"] = data
    if json is not None:
        common_kwargs["json"] = json
    if timeout is not None:
        common_kwargs["timeout"] = timeout
    common_kwargs["allow_redirects"] = False

    if use_real_transport:
        tmp_session = None
        adapter = None
        try:
            if allow_private:
                validated_url = validate_http_url(url)
                tmp_session, adapter = _build_no_proxy_requests_session(
                    base_session=base_session,
                    strip_sensitive=strip_sensitive,
                )
            else:
                effective_resolve_dns = True if resolve_dns is None else resolve_dns
                validated_url, resolved_ips = _validate_and_resolve_public_url(
                    url,
                    resolve_dns=effective_resolve_dns,
                )
                if resolved_ips:
                    expected_host = _url_origin(validated_url)[1]
                    tmp_session, adapter = _build_pinned_requests_session(
                        expected_host,
                        tuple(resolved_ips),
                        base_session=base_session,
                        strip_sensitive=strip_sensitive,
                    )
                else:
                    tmp_session, adapter = _build_no_proxy_requests_session(
                        base_session=base_session,
                        strip_sensitive=strip_sensitive,
                    )

            real_kwargs = dict(common_kwargs)
            real_kwargs["stream"] = True
            response = tmp_session.request(method, validated_url, **real_kwargs)
            status_code = getattr(response, "status_code", None)
            if isinstance(status_code, int) and 300 <= status_code < 400:
                _safe_close(response)
                return response
            try:
                _consume_requests_response_bounded(response, max_bytes)
            except Exception:
                _safe_close(response)
                raise
            return response
        finally:
            if tmp_session is not None:
                _safe_close(tmp_session)
            if adapter is not None:
                _safe_close(adapter)

    if allow_private:
        validated_url = validate_http_url(url)
    else:
        validated_url = validate_public_http_url(
            url,
            resolve_dns=(True if resolve_dns is None else resolve_dns),
            allow_unresolved=True,
        )

    if requester is not None:
        response = requester(validated_url, **common_kwargs)
    elif session is not None:
        response = session.request(method, validated_url, **common_kwargs)
    else:
        response = req_mod.request(method, validated_url, **common_kwargs)

    status_code = getattr(response, "status_code", None)
    if not (isinstance(status_code, int) and 300 <= status_code < 400):
        try:
            _consume_requests_response_bounded(response, max_bytes)
        except Exception:
            _safe_close(response)
            raise
    return response


def safe_http_get(
    url: str,
    *,
    timeout: int | float = 30,
    max_bytes: int = DEFAULT_MAX_HTTP_BYTES,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
    session=None,
    requester=None,
    headers: dict[str, str] | None = None,
):
    """Fetch an HTTP(S) URL with SSRF checks, DNS pinning, manual redirects, and bounded body reads."""
    if session is not None:
        base_session = session
        getter = session.get
        is_mocked = not _is_real_requests_session(session)
    elif requester is not None:
        base_session = getattr(requester, "__self__", None)
        getter = requester
        is_mocked = not _is_real_requests_callable(requester)
    else:
        import requests

        base_session = None
        getter = requests.get
        is_mocked = not _is_real_requests_callable(getter)

    session_headers = getattr(base_session, "headers", None) if base_session is not None else None
    current_url = url
    redirects_followed = 0
    initial_origin: tuple[str, str, int] | None = None
    strip_sensitive = False

    while True:
        current_url, resolved_ips = _validate_and_resolve_public_url(
            current_url,
            resolve_dns=True,
            allow_unresolved=is_mocked,
        )
        current_origin = _url_origin(current_url)
        if initial_origin is None:
            initial_origin = current_origin
        elif _should_strip_sensitive_headers(initial_origin, current_origin):
            strip_sensitive = True

        request_kwargs: dict = {
            "timeout": timeout,
            "allow_redirects": False,
            "stream": True,
        }
        hop_headers = _build_hop_headers(
            headers,
            session_headers,
            strip_sensitive=strip_sensitive,
        )
        if hop_headers is not None:
            request_kwargs["headers"] = hop_headers

        pinned_session = None
        adapter = None
        try:
            if not is_mocked:
                pinned_session, adapter = _build_pinned_requests_session(
                    expected_host=current_origin[1],
                    resolved_ips=tuple(resolved_ips),
                    base_session=base_session,
                    strip_sensitive=strip_sensitive,
                )
                response = pinned_session.get(current_url, **request_kwargs)
            else:
                response = getter(current_url, **request_kwargs)

            status_code = getattr(response, "status_code", None)
            if isinstance(status_code, int) and status_code in _REDIRECT_STATUS_CODES:
                location = _get_header_ci(getattr(response, "headers", None), "Location")
                _safe_close(response)
                if not location or not location.strip():
                    raise ValueError(f"Redirect response ({status_code}) missing Location header")
                if redirects_followed >= max_redirects:
                    raise ValueError(f"Exceeded maximum redirects ({max_redirects}) fetching {url!r}")
                current_url = urljoin(current_url, location.strip())
                redirects_followed += 1
                continue

            try:
                _consume_requests_response_bounded(response, max_bytes)
            except Exception:
                _safe_close(response)
                raise
            return response
        finally:
            if pinned_session is not None:
                _safe_close(pinned_session)
            if adapter is not None:
                _safe_close(adapter)


def safe_fetch_bytes(
    url: str,
    *,
    timeout: int | float = 30,
    max_bytes: int = DEFAULT_MAX_HTTP_BYTES,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
    session=None,
    requester=None,
    headers: dict[str, str] | None = None,
) -> bytes:
    """Fetch an HTTP(S) URL safely and return its validated response bytes."""
    response = safe_http_get(
        url,
        timeout=timeout,
        max_bytes=max_bytes,
        max_redirects=max_redirects,
        session=session,
        requester=requester,
        headers=headers,
    )
    response.raise_for_status()
    return response.content


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Prevent urllib from following redirects automatically without SSRF re-validation."""

    def http_error_301(self, req, fp, code, msg, headers):
        return fp

    http_error_302 = http_error_301
    http_error_303 = http_error_301
    http_error_307 = http_error_301
    http_error_308 = http_error_301


def _read_stream_bounded(response, max_bytes: int) -> bytes:
    read_fn = getattr(response, "read")
    if isinstance(read_fn, NonCallableMock) and getattr(read_fn, "side_effect", None) is None:
        data = read_fn(max_bytes + 1)
        if len(data) > max_bytes:
            raise ValueError(
                f"HTTP response body exceeded maximum allowed size of {max_bytes} bytes"
            )
        return data

    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = read_fn(_HTTP_CHUNK_SIZE)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise ValueError(
                f"HTTP response body exceeded maximum allowed size of {max_bytes} bytes"
            )
        chunks.append(chunk)
    return b"".join(chunks)


class _PinnedUrllibHTTPHandler(urllib.request.HTTPHandler):
    """HTTPHandler pinning TCP connections to pre-validated IPs while keeping Host header."""

    def __init__(self, expected_host: str, resolved_ips: tuple[str, ...]) -> None:
        super().__init__()
        self._expected_host = expected_host
        self._resolved_ips = resolved_ips

    def http_open(self, req):
        expected_host = self._expected_host
        resolved_ips = self._resolved_ips

        class _PinnedHTTPConnection(http.client.HTTPConnection):
            def connect(self):
                sys.audit("http.client.connect", self, self.host, self.port)
                if not _host_matches_pinned(self.host, expected_host, resolved_ips):
                    raise OSError(
                        f"Refusing connection to unpinned host {self.host!r} (expected {expected_host!r})"
                    )
                self.sock = _connect_pinned_ips(
                    resolved_ips,
                    self.port,
                    timeout=self.timeout,
                    source_address=self.source_address,
                )
                try:
                    try:
                        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    except OSError as exc:
                        if exc.errno != errno.ENOPROTOOPT:
                            raise
                    if self._tunnel_host:
                        self._tunnel()
                except BaseException:
                    sock = self.sock
                    self.sock = None
                    try:
                        sock.close()
                    except Exception:
                        pass
                    raise

        return self.do_open(_PinnedHTTPConnection, req)


class _PinnedUrllibHTTPSHandler(urllib.request.HTTPSHandler):
    """HTTPSHandler pinning TCP connections to pre-validated IPs while keeping Host/SNI."""

    def __init__(self, expected_host: str, resolved_ips: tuple[str, ...]) -> None:
        super().__init__()
        self._expected_host = expected_host
        self._resolved_ips = resolved_ips

    def https_open(self, req):
        expected_host = self._expected_host
        resolved_ips = self._resolved_ips

        class _PinnedHTTPSConnection(http.client.HTTPSConnection):
            def connect(self):
                sys.audit("http.client.connect", self, self.host, self.port)
                if not _host_matches_pinned(self.host, expected_host, resolved_ips):
                    raise OSError(
                        f"Refusing connection to unpinned host {self.host!r} (expected {expected_host!r})"
                    )
                self.sock = _connect_pinned_ips(
                    resolved_ips,
                    self.port,
                    timeout=self.timeout,
                    source_address=self.source_address,
                )
                try:
                    try:
                        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    except OSError as exc:
                        if exc.errno != errno.ENOPROTOOPT:
                            raise
                    if self._tunnel_host:
                        self._tunnel()
                        server_hostname = self._tunnel_host
                    else:
                        server_hostname = self.host
                    self.sock = self._context.wrap_socket(
                        self.sock,
                        server_hostname=server_hostname,
                    )
                except BaseException:
                    sock = self.sock
                    self.sock = None
                    try:
                        sock.close()
                    except Exception:
                        pass
                    raise

        return self.do_open(_PinnedHTTPSConnection, req, context=self._context)


def safe_urlopen_read(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: int | float = 20,
    max_bytes: int = DEFAULT_MAX_HTTP_BYTES,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
    opener=None,
) -> tuple[bytes, str]:
    """Fetch an HTTP(S) URL via urllib with SSRF validation, DNS pinning, manual redirects, and size cap."""
    urlopen_is_mocked = urllib.request.urlopen is not _REAL_URLOPEN
    use_custom_opener = opener is not None
    allow_unresolved = urlopen_is_mocked or use_custom_opener

    current_url = url
    redirects_followed = 0
    initial_origin: tuple[str, str, int] | None = None
    strip_sensitive = False

    while True:
        current_url, resolved_ips = _validate_and_resolve_public_url(
            current_url,
            resolve_dns=True,
            allow_unresolved=allow_unresolved,
        )
        current_origin = _url_origin(current_url)
        if initial_origin is None:
            initial_origin = current_origin
        elif _should_strip_sensitive_headers(initial_origin, current_origin):
            strip_sensitive = True

        hop_headers = (
            {
                key: value
                for key, value in (headers or {}).items()
                if str(key).lower() not in _SENSITIVE_REDIRECT_HEADERS
            }
            if strip_sensitive
            else dict(headers or {})
        )
        request = urllib.request.Request(current_url, headers=hop_headers)
        try:
            if use_custom_opener:
                resp_cm = opener.open(request, timeout=timeout)
            elif urlopen_is_mocked:
                resp_cm = urllib.request.urlopen(request, timeout=timeout)
            else:
                hop_opener = urllib.request.build_opener(
                    urllib.request.ProxyHandler({}),
                    _NoRedirectHandler,
                    _PinnedUrllibHTTPHandler(current_origin[1], tuple(resolved_ips)),
                    _PinnedUrllibHTTPSHandler(current_origin[1], tuple(resolved_ips)),
                )
                resp_cm = hop_opener.open(request, timeout=timeout)
        except urllib.error.HTTPError as err:
            if err.code in _REDIRECT_STATUS_CODES:
                location = _get_header_ci(err.headers, "Location")
                _safe_close(err)
                if not location or not location.strip():
                    raise ValueError(f"Redirect response ({err.code}) missing Location header") from err
                if redirects_followed >= max_redirects:
                    raise ValueError(
                        f"Exceeded maximum redirects ({max_redirects}) fetching {url!r}"
                    ) from err
                current_url = urljoin(current_url, location.strip())
                redirects_followed += 1
                continue
            raise

        with resp_cm as response:
            status = getattr(response, "status", None)
            if not isinstance(status, int):
                getcode_fn = getattr(response, "getcode", None)
                if callable(getcode_fn):
                    candidate_status = getcode_fn()
                    if isinstance(candidate_status, int):
                        status = candidate_status
            if isinstance(status, int) and status in _REDIRECT_STATUS_CODES:
                location = _get_header_ci(getattr(response, "headers", None), "Location")
                if not location or not location.strip():
                    raise ValueError(f"Redirect response ({status}) missing Location header")
                if redirects_followed >= max_redirects:
                    raise ValueError(
                        f"Exceeded maximum redirects ({max_redirects}) fetching {url!r}"
                    )
                current_url = urljoin(current_url, location.strip())
                redirects_followed += 1
                continue

            _check_content_length_header(getattr(response, "headers", None), max_bytes)
            return _read_stream_bounded(response, max_bytes), current_url


def _validate_zip_member(info: zipfile.ZipInfo, dest_root: Path) -> tuple[Path, bool]:
    """Validate a single ZipInfo entry against path traversal, reserved names, and symlink escapes."""
    name = info.filename
    if not name or not name.strip() or "\x00" in name:
        raise ValueError(f"Unsafe ZIP entry name: {name!r}")

    if stat.S_ISLNK(info.external_attr >> 16):
        raise ValueError(f"Refusing symlink in ZIP archive: {name!r}")

    if os.path.isabs(name) or name.startswith(("/", "\\")):
        raise ValueError(f"Refusing absolute path in ZIP archive: {name!r}")

    normalized = name.replace("\\", "/")
    raw_parts = normalized.split("/")
    if ".." in raw_parts:
        raise ValueError(f"Refusing path traversal in ZIP archive: {name!r}")

    is_dir = info.is_dir() or normalized.endswith("/")
    parts = [part for part in raw_parts if part not in ("", ".")]
    if not parts:
        if is_dir:
            return dest_root, True
        raise ValueError(f"Unsafe ZIP entry name: {name!r}")

    # Check host Path.drive, PureWindowsPath.drive, and ':' in any part (e.g. C:evil or NTFS ADS).
    if Path(name).drive or PureWindowsPath(name).drive or any(":" in part for part in parts):
        raise ValueError(f"Refusing drive-prefixed path in ZIP archive: {name!r}")

    for part in parts:
        if part.endswith((".", " ")):
            raise ValueError(
                f"Refusing trailing dot/space path component in ZIP archive: {name!r}"
            )
        stem = part.split(".", 1)[0].rstrip(" ").upper()
        if stem in _WINDOWS_RESERVED_DEVICE_NAMES:
            raise ValueError(
                f"Refusing Windows reserved device name in ZIP archive: {name!r}"
            )

    lexical_target = dest_root / Path(*parts)
    resolved_target = lexical_target.resolve()
    if not resolved_target.is_relative_to(dest_root):
        raise ValueError(f"ZIP entry escapes destination directory: {name!r}")

    if not is_dir and (lexical_target == dest_root or resolved_target == dest_root):
        raise ValueError(f"Unsafe ZIP entry target: {name!r}")

    return lexical_target, is_dir


def _check_dest_collisions(
    dest_root: Path,
    selected_dirs: Sequence[Path],
    target_paths: Sequence[Path],
) -> None:
    """Reject pre-existing symlink/junction and file/dir type collisions inside dest_root."""
    for dir_target in selected_dirs:
        if _is_reparse_or_symlink(dir_target):
            raise ValueError(f"ZIP directory entry collides with symlink or junction: {dir_target}")
        if dir_target.exists() and not dir_target.is_dir():
            raise ValueError(f"ZIP directory entry collides with existing file: {dir_target}")
        parent = dir_target.parent
        while parent != dest_root and parent != parent.parent:
            if _is_reparse_or_symlink(parent):
                raise ValueError(f"ZIP directory parent collides with symlink or junction: {parent}")
            if parent.exists() and not parent.is_dir():
                raise ValueError(f"ZIP directory parent collides with existing file: {parent}")
            parent = parent.parent

    for target_path in target_paths:
        if _is_reparse_or_symlink(target_path):
            raise ValueError(f"ZIP file entry collides with symlink or junction: {target_path}")
        if target_path.exists() and target_path.is_dir():
            raise ValueError(f"ZIP file entry collides with existing directory: {target_path}")
        parent = target_path.parent
        while parent != dest_root and parent != parent.parent:
            if _is_reparse_or_symlink(parent):
                raise ValueError(f"ZIP file parent collides with symlink or junction: {parent}")
            if parent.exists() and not parent.is_dir():
                raise ValueError(f"ZIP file parent collides with existing file: {parent}")
            parent = parent.parent


def safe_extract_zip(
    zf: zipfile.ZipFile,
    dest_dir: str | Path,
    allowed_extensions: tuple[str, ...] | None = None,
    max_entries: int = 500,
    max_member_bytes: int = 100 * 1024 * 1024,
    max_total_bytes: int = 250 * 1024 * 1024,
) -> list[Path]:
    """Validate all ZIP entries and extract via atomic staging so failures leave dest_dir untouched."""
    infolist = zf.infolist()
    if len(infolist) > max_entries:
        raise ValueError(
            f"ZIP archive entry count {len(infolist)} exceeds maximum allowed ({max_entries})"
        )

    dest_input = Path(dest_dir)
    if _is_reparse_or_symlink(dest_input):
        raise ValueError(f"Refusing to extract ZIP into symlink or junction directory: {dest_input}")
    dest_root = dest_input.resolve()
    validated = [
        (info, *_validate_zip_member(info, dest_root))
        for info in infolist
    ]

    selected_dirs: list[Path] = []
    seen_dir_keys: set[str] = set()
    selected_files: list[tuple[zipfile.ZipInfo, Path, Path]] = []
    archive_file_keys: set[str] = set()
    for info, target_path, is_dir in validated:
        if allowed_extensions is not None:
            if is_dir:
                continue
            if not target_path.name.lower().endswith(allowed_extensions):
                warning(f"Skipping non-audio file in archive: {info.filename}")
                continue
        elif is_dir:
            if target_path != dest_root:
                dir_key = os.path.normcase(str(target_path))
                if dir_key not in seen_dir_keys:
                    seen_dir_keys.add(dir_key)
                    selected_dirs.append(target_path)
            continue

        file_key = os.path.normcase(str(target_path))
        if file_key in archive_file_keys:
            raise ValueError(f"Duplicate ZIP file entry: {info.filename!r}")
        archive_file_keys.add(file_key)

        rel_path = target_path.relative_to(dest_root)
        selected_files.append((info, target_path, rel_path))

    archive_dir_keys: set[str] = set()
    for dir_target in selected_dirs:
        archive_dir_keys.add(os.path.normcase(str(dir_target)))
        parent = dir_target.parent
        while parent != dest_root and parent != parent.parent:
            archive_dir_keys.add(os.path.normcase(str(parent)))
            parent = parent.parent

    for _info, target_path, _rel_path in selected_files:
        parent = target_path.parent
        while parent != dest_root and parent != parent.parent:
            archive_dir_keys.add(os.path.normcase(str(parent)))
            parent = parent.parent

    if archive_file_keys & archive_dir_keys:
        raise ValueError("ZIP archive contains conflicting file and directory entries")

    declared_total = 0
    for info, _target_path, _rel_path in selected_files:
        if info.file_size > max_member_bytes:
            raise ValueError(
                f"ZIP entry {info.filename!r} exceeds max member size ({info.file_size} > {max_member_bytes})"
            )
        declared_total += info.file_size
        if declared_total > max_total_bytes:
            raise ValueError(
                f"ZIP archive exceeds max total extracted size ({max_total_bytes} bytes)"
            )

    if not selected_files and not selected_dirs:
        return []

    target_paths = [target_path for _info, target_path, _rel_path in selected_files]
    _check_dest_collisions(dest_root, selected_dirs, target_paths)

    dest_root.mkdir(parents=True, exist_ok=True)
    extracted: list[Path] = []
    with tempfile.TemporaryDirectory(prefix=".zip-stage-", dir=dest_root) as stage_dir:
        stage_root = Path(stage_dir)
        staged_targets: dict[Path, Path] = {}
        total_bytes = 0

        for info, target_path, rel_path in selected_files:
            staged_path = stage_root / rel_path
            staged_path.parent.mkdir(parents=True, exist_ok=True)
            member_bytes = 0
            with zf.open(info, "r") as src, open(staged_path, "wb") as dst:
                while True:
                    chunk = src.read(_ZIP_COPY_CHUNK_SIZE)
                    if not chunk:
                        break
                    member_bytes += len(chunk)
                    total_bytes += len(chunk)
                    if member_bytes > max_member_bytes:
                        raise ValueError(
                            f"ZIP entry {info.filename!r} decompressed past max member size ({max_member_bytes} bytes)"
                        )
                    if total_bytes > max_total_bytes:
                        raise ValueError(
                            f"ZIP archive decompressed past max total size ({max_total_bytes} bytes)"
                        )
                    dst.write(chunk)
            staged_targets[target_path] = staged_path

        _check_dest_collisions(dest_root, selected_dirs, list(staged_targets))

        for dir_target in selected_dirs:
            dir_target.mkdir(parents=True, exist_ok=True)

        for target_path, staged_path in staged_targets.items():
            target_path.parent.mkdir(parents=True, exist_ok=True)
            os.replace(staged_path, target_path)
            extracted.append(target_path)

    return extracted


def _is_reparse_or_symlink(path: Path) -> bool:
    try:
        if path.is_symlink():
            return True
    except OSError:
        return True
    is_junction_fn = getattr(path, "is_junction", None)
    if callable(is_junction_fn):
        try:
            if is_junction_fn():
                return True
        except OSError:
            return True
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    if reparse_flag:
        try:
            attrs = getattr(os.lstat(path), "st_file_attributes", 0)
            if attrs & reparse_flag:
                return True
        except FileNotFoundError:
            return False
        except OSError:
            return True
    return False


def _list_song_files(songs_dir: str | Path) -> list[str]:
    """Recursively list regular audio files in songs_dir, skipping symlinks and junctions."""
    root = Path(songs_dir)
    if not root.exists() or _is_reparse_or_symlink(root) or not root.is_dir():
        return []

    root_resolved = root.resolve()
    audio_files: list[str] = []
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            entries = sorted(os.scandir(current), key=lambda entry: entry.name)
        except OSError:
            continue
        for entry in entries:
            entry_path = Path(entry.path)
            if _is_reparse_or_symlink(entry_path):
                continue
            try:
                if entry.is_dir(follow_symlinks=False):
                    stack.append(entry_path)
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
            except OSError:
                continue
            if not entry.name.lower().endswith(AUDIO_EXTENSIONS):
                continue
            try:
                resolved = entry_path.resolve()
            except OSError:
                continue
            if not resolved.is_relative_to(root_resolved):
                continue
            audio_files.append(str(entry_path))
    return audio_files


def fetch_songs() -> None:
    """
    Downloads songs into songs/ directory to use with geneated videos.

    Returns:
        None
    """
    try:
        info(f" => Fetching songs...")

        files_dir = os.path.join(ROOT_DIR, "Songs")
        files_dir_path = Path(files_dir)
        if files_dir_path.exists() or files_dir_path.is_symlink():
            if _is_reparse_or_symlink(files_dir_path) or not files_dir_path.is_dir():
                raise ValueError(f"Refusing unsafe Songs directory: {files_dir}")
            existing_audio_files = _list_song_files(files_dir)
            if len(existing_audio_files) > 0:
                return
        else:
            os.mkdir(files_dir)
            if get_verbose():
                info(f" => Created directory: {files_dir}")

        configured_url = get_zip_url().strip()
        download_urls = [configured_url] if configured_url else []
        download_urls.extend(DEFAULT_SONG_ARCHIVE_URLS)

        downloaded = False

        for download_url in download_urls:
            archive_path: str | None = None
            try:
                import requests

                response = safe_http_get(
                    download_url,
                    timeout=60,
                    max_bytes=DEFAULT_MAX_ARCHIVE_BYTES,
                    requester=requests.get,
                )
                response.raise_for_status()

                with tempfile.NamedTemporaryFile(
                    dir=files_dir,
                    prefix=".songs.",
                    suffix=".zip",
                    delete=False,
                ) as tmp_file:
                    archive_path = tmp_file.name
                    tmp_file.write(response.content)

                with zipfile.ZipFile(archive_path, "r") as zf:
                    extracted = safe_extract_zip(
                        zf,
                        files_dir,
                        allowed_extensions=AUDIO_EXTENSIONS,
                    )
                if not extracted:
                    raise ValueError(
                        "Songs archive did not contain any supported audio files"
                    )

                downloaded = True
                break
            except Exception as err:
                warning(f"Failed to fetch songs from {download_url}: {err}")
            finally:
                if archive_path and os.path.exists(archive_path):
                    try:
                        os.remove(archive_path)
                    except OSError:
                        pass

        if not downloaded:
            raise RuntimeError(
                "Could not download a valid songs archive from any configured URL"
            )

        success(" => Downloaded Songs to ../Songs.")

    except Exception as e:
        error(f"Error occurred while fetching songs: {str(e)}")


def choose_random_song() -> str:
    """
    Chooses a random song from the songs/ directory.

    Returns:
        str: The path to the chosen song.
    """
    try:
        songs_dir = os.path.join(ROOT_DIR, "Songs")
        songs = _list_song_files(songs_dir)
        if len(songs) == 0:
            raise RuntimeError("No audio files found in Songs directory")
        song_path = random.choice(songs)
        success(f" => Chose song: {os.path.relpath(song_path, songs_dir)}")
        return song_path
    except Exception as e:
        error(f"Error occurred while choosing random song: {str(e)}")
        raise
