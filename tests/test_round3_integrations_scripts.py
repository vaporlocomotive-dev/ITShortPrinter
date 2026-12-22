from __future__ import annotations

import http.server
import importlib
import importlib.util
import io
import json
import os
import socket
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"
SCRIPTS_DIR = ROOT / "scripts"
for _p in (str(SRC_DIR), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def _ensure_stub(module_name: str, attrs: dict | None = None) -> None:
    try:
        importlib.import_module(module_name)
    except ModuleNotFoundError:
        stub = types.ModuleType(module_name)
        for k, v in (attrs or {}).items():
            setattr(stub, k, v)
        sys.modules.setdefault(module_name, stub)


_ensure_stub("termcolor", {"colored": lambda text, *a, **kw: text})
_ensure_stub("yagmail", {"SMTP": Mock})
_ensure_stub("selenium_firefox", {})
_ensure_stub("webdriver_manager", {})
_ensure_stub("webdriver_manager.firefox", {"GeckoDriverManager": Mock})


class _FakeBy:
    CSS_SELECTOR = "css selector"
    ID = "id"
    NAME = "name"
    TAG_NAME = "tag name"
    XPATH = "xpath"


class _FakeKeys:
    BACKSPACE = "BACKSPACE"
    CONTROL = "CONTROL"
    ESCAPE = "ESCAPE"


class _FakeOptions:
    def __init__(self):
        self.arguments = []

    def add_argument(self, arg):
        self.arguments.append(arg)


class _FakeService:
    def __init__(self, *args, **kwargs):
        self.args = args
        self.kwargs = kwargs


class _FakeWebDriverWait:
    def __init__(self, *_args, **_kwargs):
        pass

    def until(self, condition):
        return condition


class _FakeActionChains:
    def __init__(self, _driver):
        pass

    def move_to_element(self, _el):
        return self

    def perform(self):
        return None


_ensure_stub("selenium", {})
_ensure_stub("selenium.webdriver", {"Firefox": Mock})
_ensure_stub("selenium.webdriver.common", {})
_ensure_stub("selenium.webdriver.common.by", {"By": _FakeBy})
_ensure_stub("selenium.webdriver.common.keys", {"Keys": _FakeKeys})
_ensure_stub("selenium.webdriver.common.action_chains", {"ActionChains": _FakeActionChains})
_ensure_stub("selenium.webdriver.firefox", {})
_ensure_stub("selenium.webdriver.firefox.service", {"Service": _FakeService})
_ensure_stub("selenium.webdriver.firefox.options", {"Options": _FakeOptions})
_ensure_stub("selenium.webdriver.support", {})
_ensure_stub("selenium.webdriver.support.ui", {"WebDriverWait": _FakeWebDriverWait})
_ensure_stub(
    "selenium.webdriver.support.expected_conditions",
    {
        "element_to_be_clickable": lambda locator: locator,
        "presence_of_element_located": lambda locator: locator,
    },
)
if hasattr(sys.modules["selenium"], "webdriver") is False:
    sys.modules["selenium"].webdriver = sys.modules["selenium.webdriver"]


def _load_script_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _MockResponse:
    def __init__(self, status_code: int, json_data=None, text: str = "", chunks: list[bytes] | None = None):
        self.status_code = status_code
        self._json_data = json_data
        self.text = text
        self._chunks = chunks if chunks is not None else [text.encode("utf-8")]
        self.closed = False

    def json(self):
        if isinstance(self._json_data, Exception):
            raise self._json_data
        return self._json_data

    def iter_content(self, chunk_size: int = 65536):
        yield from self._chunks

    def close(self):
        self.closed = True


class PostBridgeRound3Tests(unittest.TestCase):
    def test_request_disables_redirects_and_rejects_3xx(self) -> None:
        from classes.PostBridge import PostBridge, PostBridgeClientError

        session = Mock()
        session.request.return_value = _MockResponse(302, text="Moved")
        client = PostBridge("secret-token", session=session, max_retries=1)

        with self.assertRaises(PostBridgeClientError) as ctx:
            client._request("GET", "https://api.post-bridge.com/v1/social-accounts")

        self.assertEqual(ctx.exception.status_code, 302)
        self.assertFalse(session.request.call_args.kwargs["allow_redirects"])

    def test_list_social_accounts_resolves_relative_next_and_blocks_cross_origin(self) -> None:
        from classes.PostBridge import PostBridge, PostBridgeClientError

        # 1. Relative next resolves safely to same origin
        session = Mock()
        session.request.side_effect = [
            _MockResponse(
                200,
                {
                    "data": [{"id": 1, "platform": "tiktok"}],
                    "meta": {"next": "?offset=1"},
                },
            ),
            _MockResponse(
                200,
                {
                    "data": [{"id": 2, "platform": "instagram"}],
                    "meta": {"next": None},
                },
            ),
        ]
        client = PostBridge("secret-token", session=session)
        accounts = client.list_social_accounts()
        self.assertEqual([a["id"] for a in accounts], [1, 2])
        self.assertEqual(
            session.request.call_args_list[1].args[1],
            "https://api.post-bridge.com/v1/social-accounts?offset=1",
        )

        # 2. Cross-origin / downgrade / non-default port next URL is rejected BEFORE sending Bearer auth
        for bad_next in (
            "https://evil.example/v1/social-accounts?offset=2",
            "http://api.post-bridge.com/v1/social-accounts?offset=2",
            "https://api.post-bridge.com:8443/v1/social-accounts?offset=2",
            "https://user:pass@api.post-bridge.com/v1/social-accounts?offset=2",
        ):
            with self.subTest(bad_next=bad_next):
                bad_session = Mock()
                bad_session.request.return_value = _MockResponse(
                    200,
                    {"data": [{"id": 1}], "meta": {"next": bad_next}},
                )
                bad_client = PostBridge("secret-token", session=bad_session)
                with self.assertRaises(PostBridgeClientError):
                    bad_client.list_social_accounts()
                self.assertEqual(bad_session.request.call_count, 1)

    def test_list_social_accounts_blocks_cycle_and_max_pages(self) -> None:
        from classes.PostBridge import PostBridge, PostBridgeClientError

        # Cycle detection
        cycle_session = Mock()
        cycle_session.request.side_effect = [
            _MockResponse(
                200,
                {
                    "data": [{"id": 1}],
                    "meta": {"next": "https://api.post-bridge.com/v1/social-accounts"},
                },
            )
        ]
        with self.assertRaises(PostBridgeClientError):
            PostBridge("secret", session=cycle_session).list_social_accounts()
        self.assertEqual(cycle_session.request.call_count, 1)

        # Max pages cap (100)
        counter = {"n": 0}

        def next_page(*_args, **_kwargs):
            counter["n"] += 1
            return _MockResponse(
                200,
                {
                    "data": [{"id": counter["n"]}],
                    "meta": {
                        "next": f"https://api.post-bridge.com/v1/social-accounts?page={counter['n'] + 1}"
                    },
                },
            )

        many_session = Mock()
        many_session.request.side_effect = next_page
        with self.assertRaises(PostBridgeClientError):
            PostBridge("secret", session=many_session).list_social_accounts()
        self.assertEqual(many_session.request.call_count, 100)

    def test_upload_media_requires_regular_file_and_public_upload_url(self) -> None:
        from classes.PostBridge import PostBridge, PostBridgeClientError

        with tempfile.TemporaryDirectory() as tmpdir:
            # Directory must be rejected
            dir_client = PostBridge("secret", session=Mock())
            with self.assertRaises(PostBridgeClientError):
                dir_client.upload_media(tmpdir)

            # Unsafe private/metadata upload_url must be rejected before PUT
            media_file = Path(tmpdir) / "clip.mp4"
            media_file.write_bytes(b"video-bytes")
            session = Mock()
            session.request.return_value = _MockResponse(
                200,
                {
                    "media_id": "m-1",
                    "upload_url": "http://169.254.169.254/latest/meta-data/",
                },
            )
            client = PostBridge("secret", session=session)
            with self.assertRaises(PostBridgeClientError):
                client.upload_media(str(media_file))
            self.assertEqual(session.request.call_count, 1)

    def test_default_session_disables_trust_env_and_api_request_rejects_oversized_response(self) -> None:
        import utils
        from classes.PostBridge import PostBridge, PostBridgeClientError

        default_client = PostBridge("secret")
        self.assertIsInstance(default_client._session, requests.Session)
        self.assertFalse(default_client._session.trust_env)

        # Oversized API response on mock session (streaming chunks > DEFAULT_MAX_HTTP_BYTES)
        big_chunk = b"a" * (1024 * 1024)
        oversized_resp = _MockResponse(200, chunks=[big_chunk] * 26)
        mock_session = Mock()
        mock_session.request.return_value = oversized_resp
        with self.assertRaises(PostBridgeClientError) as ctx:
            PostBridge("secret", session=mock_session, max_retries=1).list_social_accounts()
        self.assertIn("exceeded maximum", str(ctx.exception))
        self.assertTrue(oversized_resp.closed)

        # Oversized API response on real requests.Session (Content-Length > DEFAULT_MAX_HTTP_BYTES)
        seen_stream_flags: list[bool] = []

        class _OversizedApiAdapter(requests.adapters.BaseAdapter):
            def send(self, request, stream=False, timeout=None, verify=True, cert=None, proxies=None):
                seen_stream_flags.append(bool(stream))
                resp = requests.Response()
                resp.status_code = 200
                resp.url = request.url
                resp.headers["Content-Length"] = str(utils.DEFAULT_MAX_HTTP_BYTES + 1)
                resp.raw = io.BytesIO(b"small")
                return resp

            def close(self):
                pass

        real_session = requests.Session()
        real_session.trust_env = False
        real_session.mount("https://api.post-bridge.com/", _OversizedApiAdapter())
        with self.assertRaises(PostBridgeClientError) as ctx_real:
            PostBridge("secret", session=real_session, max_retries=1).list_social_accounts()
        self.assertIn("exceed", str(ctx_real.exception))
        self.assertEqual(seen_stream_flags, [True])

        # Mid-stream RequestException on pin_public_dns=False retries and wraps in PostBridgeClientError
        stream_err_attempts = {"count": 0}

        class _FlakyStreamResponse:
            status_code = 200
            headers: dict[str, str] = {}
            closed = False

            def iter_content(self, chunk_size=65536):
                stream_err_attempts["count"] += 1
                raise requests.exceptions.ChunkedEncodingError("stream dropped")

            def close(self):
                self.closed = True

        flaky_session = Mock()
        flaky_resp1 = _FlakyStreamResponse()
        flaky_resp2 = _MockResponse(200, {"data": [{"id": 7}], "meta": {"next": None}})
        flaky_session.request.side_effect = [flaky_resp1, flaky_resp2]
        with patch("classes.PostBridge.time.sleep") as sleep_mock:
            accounts = PostBridge("secret", session=flaky_session, max_retries=2).list_social_accounts()
        self.assertEqual([a["id"] for a in accounts], [7])
        self.assertEqual(stream_err_attempts["count"], 1)
        self.assertTrue(flaky_resp1.closed)
        sleep_mock.assert_called_once()

        # Exhausted mid-stream RequestException wraps into PostBridgeClientError
        always_fail_resp = _FlakyStreamResponse()
        fail_session = Mock()
        fail_session.request.return_value = always_fail_resp
        with patch("classes.PostBridge.time.sleep"):
            with self.assertRaises(PostBridgeClientError) as fail_ctx:
                PostBridge("secret", session=fail_session, max_retries=2).list_social_accounts()
        self.assertIn("stream dropped", str(fail_ctx.exception))
        self.assertTrue(always_fail_resp.closed)
        self.assertIn("Content-Length", str(ctx_real.exception))

    def test_upload_media_real_session_blocks_private_dns_before_connect(self) -> None:
        import utils
        from classes.PostBridge import PostBridge, PostBridgeClientError

        class _CreateUploadUrlAdapter(requests.adapters.BaseAdapter):
            def __init__(self, upload_url: str) -> None:
                self._upload_url = upload_url

            def send(self, request, stream=False, timeout=None, verify=True, cert=None, proxies=None):
                payload = json.dumps(
                    {"media_id": "m-dns", "upload_url": self._upload_url}
                ).encode("utf-8")
                resp = requests.Response()
                resp.status_code = 200
                resp.url = request.url
                resp.headers["Content-Type"] = "application/json"
                resp.headers["Content-Length"] = str(len(payload))
                resp.raw = io.BytesIO(payload)
                return resp

            def close(self):
                pass

        with tempfile.TemporaryDirectory() as tmpdir:
            media_file = Path(tmpdir) / "clip.mp4"
            media_file.write_bytes(b"video-bytes")

            session = requests.Session()
            session.trust_env = False
            session.mount(
                "https://api.post-bridge.com/",
                _CreateUploadUrlAdapter("https://169-254.example/upload"),
            )
            client = PostBridge("secret", session=session, max_retries=1)

            def private_getaddrinfo(_host, port, *_args, **_kwargs):
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", port))]

            with patch.object(utils.socket, "getaddrinfo", side_effect=private_getaddrinfo), patch.object(
                utils,
                "_connect_pinned_ips",
                side_effect=AssertionError("must not connect to private IP"),
            ), patch.object(
                socket,
                "socket",
                side_effect=AssertionError("must not open raw socket"),
            ):
                with self.assertRaises(PostBridgeClientError) as ctx:
                    client.upload_media(str(media_file))

            self.assertIn("169.254.169.254", str(ctx.exception))

    def test_upload_media_real_session_uses_pinned_adapter_sni_ignores_proxy_and_caps_response(self) -> None:
        import utils
        from classes.PostBridge import PostBridge, PostBridgeClientError

        class _CreateUploadUrlAdapter(requests.adapters.BaseAdapter):
            def __init__(self, upload_url: str) -> None:
                self._upload_url = upload_url

            def send(self, request, stream=False, timeout=None, verify=True, cert=None, proxies=None):
                payload = json.dumps(
                    {"media_id": "m-pinned", "upload_url": self._upload_url}
                ).encode("utf-8")
                resp = requests.Response()
                resp.status_code = 200
                resp.url = request.url
                resp.headers["Content-Type"] = "application/json"
                resp.headers["Content-Length"] = str(len(payload))
                resp.raw = io.BytesIO(payload)
                return resp

            def close(self):
                pass

        class _FakeTLSSocket:
            def __init__(self, raw_sock: socket.socket) -> None:
                self._raw_sock = raw_sock

            def selected_alpn_protocol(self):
                return "http/1.1"

            def version(self):
                return "TLSv1.3"

            def getpeercert(self, binary_form: bool = False):
                return b"" if binary_form else {}

            def __getattr__(self, name: str):
                return getattr(self._raw_sock, name)

        server_state = {"oversized": False, "hosts": [], "bodies": []}

        class _UploadHandler(http.server.BaseHTTPRequestHandler):
            def do_PUT(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                server_state["hosts"].append(self.headers.get("Host", ""))
                server_state["bodies"].append(body)
                if server_state["oversized"]:
                    self.send_response(200)
                    self.send_header("Content-Length", str(utils.DEFAULT_MAX_HTTP_BYTES + 1024))
                    self.end_headers()
                    return
                resp_body = b"uploaded"
                self.send_response(200)
                self.send_header("Content-Length", str(len(resp_body)))
                self.end_headers()
                self.wfile.write(resp_body)

            def log_message(self, _format, *_args):
                return

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _UploadHandler)
        server_port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                media_file = Path(tmpdir) / "clip.mp4"
                media_file.write_bytes(b"video-bytes")

                session = requests.Session()
                session.trust_env = False
                session.mount(
                    "https://api.post-bridge.com/",
                    _CreateUploadUrlAdapter("https://uploads.example.com/put"),
                )
                client = PostBridge("secret", session=session, max_retries=1)

                dns_calls = {"count": 0}
                pinned_connects: list[tuple[tuple[str, ...], int]] = []
                captured_sni: list[str | None] = []
                pinned_adapter_inits: list[tuple[str, tuple[str, ...]]] = []

                orig_adapter_init = utils._PinnedHTTPAdapter.__init__

                def spy_adapter_init(adapter_self, expected_host, resolved_ips, **kw):
                    pinned_adapter_inits.append((expected_host, tuple(resolved_ips)))
                    return orig_adapter_init(adapter_self, expected_host, resolved_ips, **kw)

                def single_lookup_getaddrinfo(host, port, *_args, **_kwargs):
                    dns_calls["count"] += 1
                    if dns_calls["count"] > 1:
                        raise AssertionError("socket.getaddrinfo must only be called once per upload")
                    self.assertEqual(host, "uploads.example.com")
                    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

                def redirect_pinned_connect(resolved_ips, port, timeout=None, **_kwargs):
                    pinned_connects.append((tuple(resolved_ips), port))
                    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                    sock.settimeout(5)
                    sock.connect(("127.0.0.1", server_port))
                    return sock

                def fake_wrap_socket(_ctx, sock, server_hostname=None, **_kwargs):
                    captured_sni.append(server_hostname)
                    return _FakeTLSSocket(sock)

                # 1. Successful pinned upload ignoring HTTPS_PROXY with single DNS lookup & SNI preserved
                with patch.dict(
                    os.environ,
                    {"HTTPS_PROXY": "http://127.0.0.1:1", "HTTP_PROXY": "http://127.0.0.1:1"},
                    clear=False,
                ), patch.object(
                    utils._PinnedHTTPAdapter, "__init__", spy_adapter_init
                ), patch.object(
                    utils.socket, "getaddrinfo", side_effect=single_lookup_getaddrinfo
                ), patch.object(
                    utils, "_connect_pinned_ips", side_effect=redirect_pinned_connect
                ), patch.object(
                    ssl.SSLContext, "wrap_socket", fake_wrap_socket
                ):
                    media_id = client.upload_media(str(media_file))

                self.assertEqual(media_id, "m-pinned")
                self.assertEqual(dns_calls["count"], 1)
                self.assertEqual(pinned_adapter_inits, [("uploads.example.com", ("93.184.216.34",))])
                self.assertEqual(pinned_connects, [(("93.184.216.34",), 443)])
                self.assertEqual(captured_sni, ["uploads.example.com"])
                self.assertEqual(server_state["hosts"], ["uploads.example.com"])
                self.assertEqual(server_state["bodies"], [b"video-bytes"])

                # 2. Oversized upload response body is rejected with PostBridgeClientError
                server_state["oversized"] = True
                dns_calls["count"] = 0
                with patch.dict(
                    os.environ,
                    {"HTTPS_PROXY": "http://127.0.0.1:1", "HTTP_PROXY": "http://127.0.0.1:1"},
                    clear=False,
                ), patch.object(
                    utils.socket, "getaddrinfo", side_effect=single_lookup_getaddrinfo
                ), patch.object(
                    utils, "_connect_pinned_ips", side_effect=redirect_pinned_connect
                ), patch.object(
                    ssl.SSLContext, "wrap_socket", fake_wrap_socket
                ):
                    with self.assertRaises(PostBridgeClientError) as ctx_big:
                        client.upload_media(str(media_file))
                self.assertIn("Content-Length", str(ctx_big.exception))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_post_bridge_integration_handles_none_title_none_warnings_and_malformed_account(self) -> None:
        import post_bridge_integration as pbi
        from classes.PostBridge import PostBridgeClientError

        self.assertEqual(pbi.build_platform_configurations(None), {})

        # Malformed account missing 'id' raises PostBridgeClientError
        bad_client = Mock()
        bad_client.list_social_accounts.return_value = [
            {"platform": "tiktok", "username": "broken"}
        ]
        with self.assertRaises(PostBridgeClientError):
            pbi.resolve_social_account_ids(
                client=bad_client,
                configured_account_ids=[],
                platforms=["tiktok"],
                interactive=False,
            )

        # None title + warnings=None succeed cleanly
        with tempfile.NamedTemporaryFile(suffix=".mp4") as media_file:
            with patch.object(
                pbi,
                "get_post_bridge_config",
                return_value={
                    "enabled": True,
                    "api_key": "token",
                    "platforms": ["tiktok"],
                    "account_ids": [99],
                    "auto_crosspost": True,
                },
            ), patch.object(pbi, "PostBridge") as pb_cls:
                client = pb_cls.return_value.__enter__.return_value
                client.upload_media.return_value = "m-99"
                client.create_post.return_value = {"id": "p-99", "warnings": None}
                ok = pbi.maybe_crosspost_youtube_short(
                    video_path=media_file.name,
                    title=None,  # type: ignore[arg-type]
                    interactive=False,
                )

        self.assertTrue(ok)
        client.create_post.assert_called_once()
        self.assertEqual(client.create_post.call_args.kwargs["platform_configurations"], {})


class YouTubeAuthAndEnvRound3Tests(unittest.TestCase):
    def test_auth_preserves_persisted_superset_scopes_and_fails_closed_on_missing_scopes(self) -> None:
        from youtube_api import auth

        class FakeCreds:
            def __init__(self, scopes, valid=False, expired=True, refresh_token="rt"):
                self.scopes = list(scopes)
                self.valid = valid
                self.expired = expired
                self.refresh_token = refresh_token
                self.refreshed = False

            def has_scopes(self, required):
                return set(required).issubset(set(self.scopes))

            def refresh(self, _req):
                self.refreshed = True
                self.valid = True
                self.expired = False

            def to_json(self):
                return json.dumps({"scopes": self.scopes, "token": "fresh"})

        with tempfile.TemporaryDirectory() as tmpdir:
            token_path = Path(tmpdir) / "token.json"
            token_path.write_text("{}", encoding="utf-8")
            superset = FakeCreds(auth.DEFAULT_SCOPES, valid=False, expired=True)
            recorded_calls = []

            def fake_from_file(path, scopes=None):
                recorded_calls.append((path, scopes))
                return superset

            fake_creds_cls = SimpleNamespace(from_authorized_user_file=fake_from_file)

            with patch.object(auth, "TOKEN_PATH", token_path), patch.object(
                auth, "SECRETS_DIR", Path(tmpdir)
            ), patch.object(auth, "Credentials", fake_creds_cls), patch.object(
                auth, "Request", object
            ), patch.object(auth, "InstalledAppFlow", object), patch.object(
                auth, "build", object
            ):
                creds = auth.get_credentials(scopes=auth.UPLOAD_SCOPES, interactive=False)

            # Must load with scopes=None and persist full superset scopes after refresh
            self.assertEqual(recorded_calls, [(str(token_path), None)])
            self.assertTrue(superset.refreshed)
            self.assertEqual(creds.scopes, auth.DEFAULT_SCOPES)
            saved = json.loads(token_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["scopes"], auth.DEFAULT_SCOPES)

            # Narrow token missing required scopes must fail closed when interactive=False
            narrow = FakeCreds(auth.UPLOAD_SCOPES, valid=True, expired=False)
            narrow_cls = SimpleNamespace(from_authorized_user_file=lambda p, scopes=None: narrow)
            with patch.object(auth, "TOKEN_PATH", token_path), patch.object(
                auth, "SECRETS_DIR", Path(tmpdir)
            ), patch.object(auth, "Credentials", narrow_cls), patch.object(
                auth, "Request", object
            ), patch.object(auth, "InstalledAppFlow", object), patch.object(
                auth, "build", object
            ):
                with self.assertRaises(RuntimeError):
                    auth.get_credentials(scopes=auth.DEFAULT_SCOPES, interactive=False)

    def test_save_credentials_uses_atomic_exclusive_temp_and_unlinks_on_error(self) -> None:
        from youtube_api import auth

        class FailingCreds:
            def to_json(self):
                raise RuntimeError("serialization boom")

        with tempfile.TemporaryDirectory() as tmpdir:
            token_path = Path(tmpdir) / "token.json"
            with patch.object(auth, "TOKEN_PATH", token_path), patch.object(
                auth, "SECRETS_DIR", Path(tmpdir)
            ), patch.object(auth, "Credentials", object), patch.object(
                auth, "Request", object
            ), patch.object(auth, "InstalledAppFlow", object), patch.object(
                auth, "build", object
            ):
                with self.assertRaises(RuntimeError):
                    auth.save_credentials(FailingCreds())  # type: ignore[arg-type]

            self.assertEqual(list(Path(tmpdir).iterdir()), [])

    def test_setup_youtube_oauth_unlinks_token_on_channel_mismatch(self) -> None:
        setup_oauth = _load_script_module(
            "setup_youtube_oauth_test", SCRIPTS_DIR / "setup_youtube_oauth.py"
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            secret = Path(tmpdir) / "client_secret.json"
            token = Path(tmpdir) / "token.json"
            secret.write_text("{}", encoding="utf-8")
            token.write_text('{"token":"wrong-channel"}', encoding="utf-8")

            fake_youtube = Mock()
            fake_youtube.channels.return_value.list.return_value.execute.return_value = {
                "items": [{"id": "UC_WRONG", "snippet": {"title": "Wrong", "customUrl": "@wrong"}}]
            }

            with patch.object(setup_oauth, "CLIENT_SECRET_PATH", secret), patch.object(
                setup_oauth, "TOKEN_PATH", token
            ), patch.object(setup_oauth, "get_credentials", return_value=object()), patch.object(
                setup_oauth, "youtube_data_service", return_value=fake_youtube
            ), patch.object(
                setup_oauth,
                "get_youtube_channel_config",
                return_value={"id": "UC_EXPECTED", "name": "Expected"},
            ):
                rc = setup_oauth.main()

            self.assertEqual(rc, 3)
            self.assertFalse(token.exists())

    def test_set_env_keys_rejects_crlf_merges_existing_and_writes_atomically(self) -> None:
        set_env = _load_script_module("set_env_keys_test", SCRIPTS_DIR / "set_env_keys.py")

        for bad in ("abc\nINJECTED=1", "abc\rINJECTED=1"):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    set_env.validate_secret_value("GOOGLE_API_KEY", bad)

        with tempfile.TemporaryDirectory() as tmpdir:
            env_file = Path(tmpdir) / ".env"
            env_file.write_text(
                "# keep comment\nUNRELATED_KEY=keep_me\nGOOGLE_API_KEY=old\nOPENAI_API_KEY=keep_openai\n",
                encoding="utf-8",
            )
            set_env.update_env_file(
                {"GOOGLE_API_KEY": "new_google", "GEMINI_API_KEY": "new_gem", "OPENAI_API_KEY": ""},
                env_path=env_file,
                defaults={"IMAGE_PROVIDER": "gemini"},
            )
            content = env_file.read_text(encoding="utf-8")
            self.assertIn("UNRELATED_KEY=keep_me", content)
            self.assertIn("GOOGLE_API_KEY=new_google", content)
            self.assertIn("OPENAI_API_KEY=keep_openai", content)
            self.assertIn("GEMINI_API_KEY=new_gem", content)
            self.assertIn("IMAGE_PROVIDER=gemini", content)


class BatchUploadAndStudioRound3Tests(unittest.TestCase):
    def test_batch_upload_refuses_unreviewed_bypass_for_public_and_resolves_channel_fallback(self) -> None:
        import youtube_api_batch_upload as batch

        with patch.dict(os.environ, {"ALLOW_UNREVIEWED_UPLOADS": "1"}, clear=True):
            self.assertFalse(batch._quality_failed({}, visibility="unlisted"))
            self.assertTrue(batch._quality_failed({}, visibility="public"))
            self.assertFalse(batch._quality_failed({"overall_quality_pass": True}, visibility="unlisted"))

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            video = tmp / "v.mp4"
            video.write_bytes(b"mp4")
            manifest = tmp / "manifest.json"
            output = tmp / "out.json"
            history = tmp / "history.json"
            lock = tmp / "history.lock"
            manifest.write_text(
                json.dumps(
                    [
                        {
                            "rank": 1,
                            "video_path": str(video),
                            "article_title": "Good public short",
                            "article_url": "https://example.com/public-ok",
                            "metadata": {"title": "검수 통과 쇼츠"},
                            "review_quality_pass": True,
                            "structure_quality_pass": True,
                            "overall_quality_pass": True,
                        },
                        {
                            "rank": 2,
                            "video_path": str(video),
                            "article_title": "Unreviewed public short",
                            "article_url": "https://example.com/public-unreviewed",
                            "metadata": {"title": "미검수 쇼츠"},
                        },
                    ]
                ),
                encoding="utf-8",
            )

            with patch.dict(
                os.environ,
                {
                    "ALLOW_PUBLIC_UPLOAD": "1",
                    "ALLOW_UNREVIEWED_UPLOADS": "1",
                    "EXPECTED_YOUTUBE_CHANNEL_ID": "   ",
                },
                clear=True,
            ), patch.object(batch, "UPLOAD_HISTORY", history), patch.object(
                batch, "UPLOAD_HISTORY_LOCK", lock
            ), patch.object(
                batch,
                "get_youtube_channel_config",
                return_value={"id": "UC_FALLBACK", "name": "Ch", "slug": "ch"},
            ), patch.object(
                batch,
                "upload_video",
                return_value={
                    "title": "검수 통과 쇼츠",
                    "description": "",
                    "visibility": "public",
                    "video_id": "vid1",
                    "uploaded_url": "https://youtu.be/vid1",
                },
            ) as mock_upload:
                results = batch.upload_manifest_with_api(
                    source_manifest=manifest,
                    output_manifest=output,
                    visibility="public",
                    update_history=False,
                    update_archive=False,
                    start_label="S",
                    done_label="D",
                )

            self.assertEqual(mock_upload.call_count, 1)
            self.assertEqual(mock_upload.call_args.kwargs["expected_channel_id"], "UC_FALLBACK")
            self.assertTrue(results[1]["skipped"])
            self.assertEqual(results[1]["skip_reason"], "quality_fields_missing")

    def test_youtube_studio_hardening(self) -> None:
        import youtube_studio as ys

        # 1. click_publish_or_done must NOT force-click disabled buttons
        disabled_btn = Mock()
        disabled_btn.is_displayed.return_value = True
        disabled_btn.text = "Publish"
        disabled_btn.get_attribute.side_effect = lambda k: "true" if k == "aria-disabled" else None

        driver = Mock()
        driver.find_elements.side_effect = [[disabled_btn], []]
        self.assertFalse(ys.click_publish_or_done(driver, "PUB", attempts=1))
        driver.execute_script.assert_not_called()

        # 2. verify_expected_studio_channel fails closed when both empty
        body_el = Mock(text="My Channel")
        d = Mock()
        d.find_element.return_value = body_el
        d.current_url = "https://studio.youtube.com/channel/UC123/videos/short"
        with self.assertRaises(RuntimeError):
            ys.verify_expected_studio_channel(d, "", "")

        # Rejects wrong host, query spoof, and prefix spoof
        for bad_url in (
            "https://evil.example/channel/UC123/videos/short",
            "https://studio.youtube.com/videos?next=/channel/UC123",
            "https://studio.youtube.com/channel/UC12345/videos/short",
        ):
            with self.subTest(bad_url=bad_url):
                d.current_url = bad_url
                with self.assertRaises(RuntimeError):
                    ys.verify_expected_studio_channel(d, "UC123", "My Channel")

        # Accepts exact host + segment
        d.current_url = "https://studio.youtube.com/channel/UC123/videos/short"
        ys.verify_expected_studio_channel(d, "UC123", "My Channel")

        # 3. select_visibility returns False when no radios exist after click
        vis_driver = Mock()
        vis_driver.find_elements.return_value = []
        with patch.object(ys, "click_if_text", return_value=True), patch.object(ys.time, "sleep"):
            self.assertFalse(ys.select_visibility(vis_driver, "public"))

        # Verifies aria-checked == "true"
        unchecked_radio = Mock()
        unchecked_radio.get_attribute.return_value = "false"
        vis_driver2 = Mock()
        vis_driver2.find_elements.side_effect = [[], [unchecked_radio]]
        with patch.object(ys, "click_if_text", return_value=True), patch.object(ys.time, "sleep"):
            self.assertFalse(ys.select_visibility(vis_driver2, "public"))

    def test_publish_draft_scripts_and_fix_rank1_metadata_guards(self) -> None:
        pub_public = _load_script_module(
            "publish_draft_public_test", SCRIPTS_DIR / "publish_draft_public_shorts.py"
        )
        pub_unlisted = _load_script_module(
            "publish_draft_unlisted_test", SCRIPTS_DIR / "publish_draft_shorts.py"
        )
        fix_meta = _load_script_module(
            "fix_rank1_metadata_test", SCRIPTS_DIR / "fix_rank1_metadata.py"
        )

        # Reviewed manifest gating for public draft publishing
        with tempfile.TemporaryDirectory() as tmpdir:
            manifest = Path(tmpdir) / "manifest.json"
            manifest.write_text(
                json.dumps(
                    [
                        {
                            "metadata": {"title": "승인된 쇼츠 제목"},
                            "review_quality_pass": True,
                            "structure_quality_pass": True,
                            "overall_quality_pass": True,
                        },
                        {"metadata": {"title": "미승인 쇼츠 제목"}, "overall_quality_pass": False},
                    ],
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            approved = pub_public.load_reviewed_draft_titles(manifest)
            self.assertEqual(approved, {"승인된 쇼츠 제목"})
            self.assertEqual(
                pub_public.validate_draft_for_public_publish("승인된 쇼츠 제목", approved),
                "승인된 쇼츠 제목",
            )
            with self.assertRaises(RuntimeError):
                pub_public.validate_draft_for_public_publish("미승인 쇼츠 제목", approved)
            with self.assertRaises(RuntimeError):
                pub_public.validate_draft_for_public_publish(
                    "726602c6-9c2a-4a39-b94a-0715d2bcc695", approved
                )

        # Unlisted draft publish fails when click_publish_or_done returns False
        fake_driver = Mock()
        with patch.object(pub_unlisted, "go_to_visibility_step", return_value=True), patch.object(
            pub_unlisted, "capture_video_url", return_value="https://youtube.com/shorts/abc123"
        ), patch.object(pub_unlisted, "select_visibility_radio", return_value=True), patch.object(
            pub_unlisted, "click_publish_or_done", return_value=False
        ), patch.object(pub_unlisted.time, "sleep"):
            with self.assertRaises(RuntimeError):
                pub_unlisted.publish_opened_draft(fake_driver, 1, "정상 제목")

        # fix_rank1_metadata requires explicit video ID (no hardcoded default) and rejects UUID titles
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(ValueError):
                fix_meta.resolve_video_id(None)
        with patch.dict(os.environ, {"VIDEO_ID": "abcDEF12345"}, clear=True):
            self.assertEqual(fix_meta.resolve_video_id(None), "abcDEF12345")
        self.assertNotIn("eZTR8c8wuIc", (SCRIPTS_DIR / "fix_rank1_metadata.py").read_text(encoding="utf-8"))

        with tempfile.TemporaryDirectory() as tmpdir:
            bad_manifest = Path(tmpdir) / "manifest.json"
            bad_manifest.write_text(
                json.dumps([{"metadata": {"title": "726602c6-9c2a-4a39-b94a-0715d2bcc695"}}]),
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                fix_meta.load_safe_metadata(bad_manifest)


class PerformanceAndTwoHourJobRound3Tests(unittest.TestCase):
    def test_collect_48h_performance_channel_fallback_and_bounded_analytics_queries(self) -> None:
        collector = _load_script_module(
            "collect_48h_test", SCRIPTS_DIR / "collect_youtube_48h_performance.py"
        )
        now = datetime(2026, 6, 10, 12, 0, tzinfo=timezone.utc)
        eligible_pub = (now - timedelta(hours=50)).isoformat()
        too_new_pub = (now - timedelta(hours=10)).isoformat()
        too_old_pending_pub = (now - timedelta(hours=90)).isoformat()
        already_captured_pub = (now - timedelta(hours=55)).isoformat()

        fake_youtube = Mock()
        fake_youtube.channels.return_value.list.return_value.execute.return_value = {
            "items": [
                {"id": "UC_OTHER", "contentDetails": {"relatedPlaylists": {"uploads": "UU_OTHER"}}},
                {"id": "UC_TARGET", "contentDetails": {"relatedPlaylists": {"uploads": "UU_TARGET"}}},
            ]
        }
        fake_youtube.playlistItems.return_value.list.return_value.execute.return_value = {
            "items": [
                {"contentDetails": {"videoId": "v_eligible"}},
                {"contentDetails": {"videoId": "v_new"}},
                {"contentDetails": {"videoId": "v_pending"}},
                {"contentDetails": {"videoId": "v_captured"}},
                {"contentDetails": {"videoId": "v_bad_date"}},
            ]
        }
        fake_youtube.videos.return_value.list.return_value.execute.return_value = {
            "items": [
                {"id": "v_eligible", "snippet": {"title": "GPU news", "publishedAt": eligible_pub}, "statistics": {"viewCount": "100"}},
                {"id": "v_new", "snippet": {"title": "New video", "publishedAt": too_new_pub}, "statistics": {"viewCount": "50"}},
                {"id": "v_pending", "snippet": {"title": "Pending retry", "publishedAt": too_old_pending_pub}, "statistics": {"viewCount": "200"}},
                {"id": "v_captured", "snippet": {"title": "Already done", "publishedAt": already_captured_pub}, "statistics": {"viewCount": "300"}},
                {"id": "v_bad_date", "snippet": {"title": "Broken date", "publishedAt": "not-a-date"}, "statistics": {}},
            ]
        }

        queried_filters: list[str] = []

        def fake_query(**kwargs):
            queried_filters.append(kwargs["filters"])
            req = Mock()
            req.execute.return_value = {
                "columnHeaders": [{"name": "averageViewDuration"}, {"name": "averageViewPercentage"}],
                "rows": [[25.0, 80.0]],
            }
            return req

        fake_analytics = Mock()
        fake_analytics.reports.return_value.query.side_effect = fake_query

        existing = [
            {"video_id": "v_pending", "status": "analytics_pending"},
            {"video_id": "v_captured", "status": "captured"},
        ]

        with patch.dict(os.environ, {}, clear=True), patch.object(
            collector, "get_youtube_channel_config", return_value={"id": "UC_TARGET"}
        ), patch("youtube_api.auth.get_credentials", return_value=object()), patch(
            "youtube_api.auth.youtube_data_service", return_value=fake_youtube
        ), patch("youtube_api.auth.youtube_analytics_service", return_value=fake_analytics):
            videos, analytics = collector._live_inputs(10, existing=existing, now=now)

        # v_bad_date skipped; only v_eligible and v_pending queried in Analytics
        self.assertEqual([v["video_id"] for v in videos], ["v_eligible", "v_new", "v_pending", "v_captured"])
        self.assertEqual(queried_filters, ["video==v_eligible", "video==v_pending"])
        self.assertEqual(set(analytics.keys()), {"v_eligible", "v_pending"})

        # Missing uploads playlist returns empty cleanly
        fake_youtube.channels.return_value.list.return_value.execute.return_value = {
            "items": [{"id": "UC_TARGET", "contentDetails": {"relatedPlaylists": {}}}]
        }
        with patch.dict(os.environ, {}, clear=True), patch.object(
            collector, "get_youtube_channel_config", return_value={"id": "UC_TARGET"}
        ), patch("youtube_api.auth.get_credentials", return_value=object()), patch(
            "youtube_api.auth.youtube_data_service", return_value=fake_youtube
        ), patch("youtube_api.auth.youtube_analytics_service", return_value=fake_analytics):
            self.assertEqual(collector._live_inputs(10, existing=[], now=now), ([], {}))

        # Naive --now timestamp is parsed as UTC (not local timezone)
        with tempfile.TemporaryDirectory() as tmpdir:
            fixture_path = Path(tmpdir) / "fixture.json"
            out_path = Path(tmpdir) / "out.json"
            fixture_path.write_text(json.dumps({"videos": [], "analytics": {}}), encoding="utf-8")
            with patch.object(collector, "merge_48h_snapshots", return_value=[]) as merge_mock, patch.object(
                collector, "write_json_atomic"
            ):
                rc = collector.main(
                    ["--fixture", str(fixture_path), "--output", str(out_path), "--now", "2026-06-10T12:00:00"]
                )
            self.assertEqual(rc, 0)
            passed_now = merge_mock.call_args.kwargs["now"]
            self.assertEqual(passed_now, datetime(2026, 6, 10, 12, 0, tzinfo=timezone.utc))

    def test_performance_topic_word_boundaries_consumer_ai_and_missing_uploads_playlist(self) -> None:
        from youtube_api import performance

        # "taiwan" / "daily" / "rapid" must NOT match "ai" or "api"
        res = performance.classify_topic("Taiwan daily rapid supply update")
        self.assertNotIn("ai/software", res["topic_categories"])
        self.assertTrue(res["fits_current_channel_scope"])

        # Consumer AI story mentioning coding/benchmark stays in scope (uses has_hardware_or_consumer_ai)
        consumer_ai = performance.classify_topic("ChatGPT 음성 코딩 기능 업데이트")
        self.assertIn("ai/software", consumer_ai["topic_categories"])
        self.assertTrue(consumer_ai["fits_current_channel_scope"])

        # Missing uploads playlist handled safely
        self.assertEqual(performance.list_recent_upload_video_ids(Mock(), None), [])

    def test_two_hour_job_uses_project_root_and_excludes_needs_review_from_live_rss(self) -> None:
        job = _load_script_module(
            "run_two_hour_short_job_round3_test", SCRIPTS_DIR / "run_two_hour_short_job.py"
        )
        source = (SCRIPTS_DIR / "run_two_hour_short_job.py").read_text(encoding="utf-8")
        self.assertIn("ROOT = project_root()", source)

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "archive.sqlite3"
            con = sqlite3.connect(db_path)
            con.execute(
                """
                CREATE TABLE articles (
                    id TEXT PRIMARY KEY,
                    payload_json TEXT,
                    title TEXT,
                    url TEXT,
                    canonical_url TEXT,
                    source_name TEXT,
                    shorts_score INTEGER,
                    event_type TEXT,
                    topic_bucket TEXT,
                    published_at TEXT,
                    fetched_at TEXT,
                    archived_at TEXT,
                    shorts_video_status TEXT
                )
                """
            )
            con.execute(
                "INSERT INTO articles VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    "bad-1",
                    "{}",
                    "Failed quality GPU article",
                    "https://example.com/failed-gpu?utm_source=rss",
                    "https://example.com/failed-gpu",
                    "src",
                    99,
                    "component_tech",
                    "ai_infra",
                    "2026-06-09T00:00:00Z",
                    "2026-06-09T00:00:00Z",
                    "2026-06-09T00:00:00Z",
                    "needs_review",
                ),
            )
            con.commit()
            con.close()

            live = [
                {
                    "id": "bad-1",
                    "title": "Failed quality GPU article",
                    "url": "https://example.com/failed-gpu",
                    "shorts_score": 99,
                },
                {
                    "id": "good-2",
                    "title": "Fresh AMD CPU launch",
                    "url": "https://example.com/fresh-cpu",
                    "shorts_score": 70,
                },
            ]
            with patch.object(job, "ARCHIVE_DB", db_path), patch.object(
                job, "collect_ranked_news", return_value=live
            ), patch.object(job, "load_upload_history", return_value=[]):
                selected = job.select_next_article(10)

        self.assertEqual(selected["url"], "https://example.com/fresh-cpu")


class AfmTwitterOutreachRound3Tests(unittest.TestCase):
    def test_afm_validates_url_before_firefox_extracts_text_and_cleans_browsers(self) -> None:
        from classes import AFM
        import utils

        public_addr = [(utils.socket.AF_INET, utils.socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]

        with tempfile.TemporaryDirectory() as profile_dir:
            with patch.object(AFM.webdriver, "Firefox") as ff_mock, patch.object(
                AFM, "GeckoDriverManager"
            ) as gdm_mock:
                with self.assertRaises(ValueError):
                    AFM.AffiliateMarketing(
                        "http://127.0.0.1/internal", profile_dir, "u1", "nick", "tech"
                    )
                ff_mock.assert_not_called()
                gdm_mock.assert_not_called()

            # Post-launch scrape error must quit browser
            failing_browser = Mock()
            failing_browser.get.side_effect = RuntimeError("page load error")
            with patch.object(utils.socket, "getaddrinfo", return_value=public_addr), patch.object(
                AFM, "Service", return_value=object()
            ), patch.object(
                AFM, "GeckoDriverManager"
            ) as gdm, patch.object(AFM.webdriver, "Firefox", return_value=failing_browser):
                gdm.return_value.install.return_value = "gecko"
                with self.assertRaises(RuntimeError):
                    AFM.AffiliateMarketing(
                        "https://example.com/product", profile_dir, "u1", "nick", "tech"
                    )
            failing_browser.quit.assert_called_once()

            # Normal scrape extracts .text.strip() and share_pitch quits both browsers
            ok_browser = Mock()
            ok_browser.find_element.return_value = SimpleNamespace(text="  Cool Laptop  ")
            ok_browser.find_elements.return_value = [
                SimpleNamespace(text="  Fast SSD  "),
                SimpleNamespace(text="   "),
                SimpleNamespace(text="Long battery\n"),
            ]
            with patch.object(utils.socket, "getaddrinfo", return_value=public_addr), patch.object(
                AFM, "Service", return_value=object()
            ), patch.object(
                AFM, "GeckoDriverManager"
            ) as gdm, patch.object(AFM.webdriver, "Firefox", return_value=ok_browser):
                gdm.return_value.install.return_value = "gecko"
                afm = AFM.AffiliateMarketing(
                    "https://example.com/product", profile_dir, "u1", "nick", "tech"
                )

            self.assertEqual(afm.product_title, "Cool Laptop")
            self.assertEqual(afm.features, ["Fast SSD", "Long battery"])
            afm.pitch = "Buy now!"

            fake_twitter = Mock()
            fake_twitter_browser = Mock()
            fake_twitter.browser = fake_twitter_browser
            fake_twitter.post.side_effect = RuntimeError("post boom")
            with patch.object(AFM, "Twitter", return_value=fake_twitter):
                with self.assertRaises(RuntimeError):
                    afm.share_pitch("twitter")

            ok_browser.quit.assert_called_once()
            fake_twitter_browser.quit.assert_called_once()
            self.assertIsNone(fake_twitter.browser)

    def test_twitter_typed_clicked_flags_atomic_add_post_and_quit(self) -> None:
        from classes import Twitter as twitter_mod

        tw = twitter_mod.Twitter.__new__(twitter_mod.Twitter)
        tw.account_uuid = "acc-1"
        tw.browser = Mock()
        tw.wait = Mock()

        # If send_keys fails on every selector, must raise (typed stays False)
        bad_box = Mock()
        bad_box.send_keys.side_effect = RuntimeError("cannot type")
        tw.wait.until.return_value = bad_box
        with patch.object(twitter_mod, "get_verbose", return_value=False):
            with self.assertRaises(RuntimeError):
                tw.post("hello")

        # add_post creates .mp dir, coerces posts=None -> [], writes UTF-8 atomically
        with tempfile.TemporaryDirectory() as tmpdir:
            cache_path = Path(tmpdir) / ".mp" / "twitter.json"
            cache_path.parent.mkdir(parents=True)
            cache_path.write_text(
                json.dumps({"accounts": [{"id": "acc-1", "posts": None}]}),
                encoding="utf-8",
            )
            with patch.object(twitter_mod, "get_twitter_cache_path", return_value=str(cache_path)):
                tw.add_post({"content": "한국어 트윗", "date": "01/01/2026"})
            saved = json.loads(cache_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["accounts"][0]["posts"][0]["content"], "한국어 트윗")

        # quit() closes browser safely
        browser_mock = tw.browser
        tw.quit()
        browser_mock.quit.assert_called_once()
        self.assertIsNone(tw.browser)

    def test_outreach_go_check_csv_parsing_email_regex_and_finally_cleanup(self) -> None:
        from classes import Outreach as outreach_mod

        outreach = outreach_mod.Outreach.__new__(outreach_mod.Outreach)

        with patch.object(
            outreach_mod.subprocess,
            "run",
            return_value=subprocess.CompletedProcess(["go", "version"], returncode=1),
        ):
            self.assertFalse(outreach.is_go_installed())

        with patch.object(
            outreach_mod.subprocess,
            "run",
            return_value=subprocess.CompletedProcess(["go", "version"], returncode=0),
        ):
            self.assertTrue(outreach.is_go_installed())

        # CSV parsing handles quoted commas + fallback email regex + single body read + yag.close + niche.txt unlink
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            csv_path = tmp / "results.csv"
            csv_path.write_text(
                'company,website,email\n'
                '"Acme, Inc.",https://example.com,valid@acme.example\n'
                '"Bad Mail Co",https://example.org,not@invalid\n',
                encoding="utf-8",
            )
            body_path = tmp / "body.txt"
            body_path.write_text("Hello {{COMPANY_NAME}}!", encoding="utf-8")

            outreach.niche = "tech"
            outreach.email_creds = {
                "username": "u",
                "password": "p",
                "smtp_server": "smtp.example.com",
                "smtp_port": 587,
            }
            fake_yag = Mock()
            ok_resp = _MockResponse(200, text="<html>no email here</html>")

            prev_cwd = os.getcwd()
            os.chdir(tmpdir)
            try:
                with patch.object(outreach, "is_go_installed", return_value=True), patch.object(
                    outreach, "unzip_file"
                ), patch.object(outreach, "build_scraper"), patch.object(
                    outreach, "run_scraper_with_args_for_30_seconds"
                ), patch.object(
                    outreach_mod, "get_google_maps_scraper_zip_url", return_value="https://example.com/z.zip"
                ), patch.object(
                    outreach_mod, "get_results_cache_path", return_value=str(csv_path)
                ), patch.object(
                    outreach_mod, "get_outreach_message_subject", return_value="Hi {{COMPANY_NAME}}"
                ), patch.object(
                    outreach_mod, "get_outreach_message_body_file", return_value=str(body_path)
                ), patch.object(
                    outreach_mod, "get_scraper_timeout", return_value=30
                ), patch.object(
                    outreach_mod, "safe_http_get", return_value=ok_resp
                ), patch.object(
                    outreach_mod.yagmail, "SMTP", return_value=fake_yag
                ), patch.object(outreach_mod.time, "sleep"):
                    outreach.start()
            finally:
                os.chdir(prev_cwd)

            fake_yag.send.assert_called_once_with(
                to="valid@acme.example",
                subject="Hi Acme, Inc.",
                contents="Hello Acme, Inc.!",
            )
            fake_yag.close.assert_called_once()
            self.assertFalse((tmp / "niche.txt").exists())


class ScriptsHardeningRound3Tests(unittest.TestCase):
    def test_preflight_url_validation_stream_cap_and_gemini_text_key_check(self) -> None:
        preflight = _load_script_module("preflight_round3_test", SCRIPTS_DIR / "preflight_local.py")

        # Public check rejects loopback/metadata
        ok_flag, _detail = preflight.check_url("http://127.0.0.1:8080/health", allow_private=False)
        self.assertFalse(ok_flag)

        # Local Ollama check allows localhost, passes allow_redirects=False, enforces 1MB stream cap
        huge_resp = _MockResponse(200, chunks=[b"x" * (600 * 1024), b"y" * (600 * 1024)])
        with patch.object(preflight.requests, "get", return_value=huge_resp) as mock_get:
            ok_flag, detail = preflight.check_url("http://127.0.0.1:11434/api/tags", allow_private=True)
        self.assertFalse(ok_flag)
        self.assertIn("exceeded maximum", detail)
        self.assertFalse(mock_get.call_args.kwargs["allow_redirects"])
        self.assertTrue(huge_resp.closed)

        # text_provider == "gemini" requires non-empty Gemini API key
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "config.json"
            cfg_path.write_text(json.dumps({"text_provider": "gemini"}), encoding="utf-8")
            with patch.object(preflight, "CONFIG_PATH", str(cfg_path)), patch.object(
                preflight, "load_env_file"
            ), patch.object(preflight, "get_stt_provider", return_value="other"), patch.object(
                preflight, "get_image_provider", return_value="placeholder"
            ), patch.object(preflight, "get_text_provider", return_value="gemini"), patch.object(
                preflight, "get_ollama_model", return_value="llama3.2:3b"
            ), patch.object(preflight, "get_nanobanana2_api_key", return_value=""):
                rc = preflight.main()
            self.assertEqual(rc, 1)

    def test_preflight_fetch_bounded_response_real_requests_blocks_private_dns_and_ignores_proxies(self) -> None:
        import utils

        preflight = _load_script_module("preflight_real_dns_test", SCRIPTS_DIR / "preflight_local.py")

        # 1. Real requests.get with allow_private=False fails closed when DNS resolves to 127.0.0.1
        #    before any socket connection, even with HTTP_PROXY/HTTPS_PROXY set.
        def loopback_getaddrinfo(_host, port, *_args, **_kwargs):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]

        with patch.dict(
            os.environ,
            {"HTTP_PROXY": "http://127.0.0.1:1", "HTTPS_PROXY": "http://127.0.0.1:1"},
            clear=False,
        ), patch.object(utils.socket, "getaddrinfo", side_effect=loopback_getaddrinfo), patch.object(
            utils,
            "_connect_pinned_ips",
            side_effect=AssertionError("must not open pinned connection for 127.0.0.1"),
        ), patch.object(
            requests.adapters.HTTPAdapter,
            "send",
            side_effect=AssertionError("must not send HTTP request for 127.0.0.1"),
        ):
            with self.assertRaises(ValueError) as ctx:
                preflight._fetch_bounded_response(
                    "https://rebind-local.example/health",
                    timeout=3,
                    allow_private=False,
                )
            self.assertIn("127.0.0.1", str(ctx.exception))

            ok_flag, detail = preflight.check_url(
                "https://rebind-local.example/health",
                timeout=3,
                allow_private=False,
            )
            self.assertFalse(ok_flag)
            self.assertIn("127.0.0.1", detail)

        # 2. Real requests.get with public-pinned host ignores HTTP_PROXY/HTTPS_PROXY,
        #    resolves DNS once, succeeds on 200, and rejects 3xx redirects.
        received_hosts: list[str] = []

        class _PreflightHandler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                received_hosts.append(self.headers.get("Host", ""))
                if self.path == "/redir":
                    self.send_response(302)
                    self.send_header("Location", "http://127.0.0.1/secret")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                body = b"healthy"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, _format, *_args):
                return

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _PreflightHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            calls = {"n": 0}

            def single_dns(_host, req_port, *_args, **_kwargs):
                calls["n"] += 1
                if calls["n"] > 1:
                    raise AssertionError("socket.getaddrinfo must not be called twice")
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", req_port))]

            with patch.dict(
                os.environ,
                {"HTTP_PROXY": "http://127.0.0.1:1", "HTTPS_PROXY": "http://127.0.0.1:1"},
                clear=False,
            ), patch.object(utils.socket, "getaddrinfo", side_effect=single_dns), patch.object(
                utils, "_validate_public_ip"
            ):
                status, body = preflight._fetch_bounded_response(
                    f"http://public-health.example:{port}/ok",
                    timeout=5,
                    allow_private=False,
                )
            self.assertEqual(calls["n"], 1)
            self.assertEqual((status, body), (200, b"healthy"))
            self.assertEqual(received_hosts[-1], f"public-health.example:{port}")

            calls["n"] = 0
            with patch.dict(
                os.environ,
                {"HTTP_PROXY": "http://127.0.0.1:1", "HTTPS_PROXY": "http://127.0.0.1:1"},
                clear=False,
            ), patch.object(utils.socket, "getaddrinfo", side_effect=single_dns), patch.object(
                utils, "_validate_public_ip"
            ):
                with self.assertRaises(ValueError) as redir_ctx:
                    preflight._fetch_bounded_response(
                        f"http://public-health.example:{port}/redir",
                        timeout=5,
                        allow_private=False,
                    )
            self.assertIn("redirect", str(redir_ctx.exception).lower())
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_archive_scripts_init_db_and_close_connections_safely(self) -> None:
        daily2 = _load_script_module(
            "daily2_round3_test", SCRIPTS_DIR / "generate_daily2_from_archive.py"
        )
        yt_top5 = _load_script_module(
            "yt_top5_round3_test", SCRIPTS_DIR / "generate_yesterday_today_top5_from_archive.py"
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            db1 = tmp / "empty1.sqlite3"
            db2 = tmp / "empty2.sqlite3"
            hist = tmp / "upload_history.json"
            run_info = tmp / "run_info.json"

            with patch.object(daily2, "DB_PATH", db1), patch.object(daily2, "UPLOAD_HISTORY", hist):
                self.assertEqual(daily2.select_daily_articles(per_day=2), [])
            self.assertTrue(db1.exists())

            with patch.object(yt_top5, "DB_PATH", db2), patch.object(
                yt_top5, "UPLOAD_HISTORY", hist
            ), patch.object(yt_top5, "RUN_INFO", run_info):
                self.assertEqual(yt_top5.select_articles(per_day=5), [])
            self.assertTrue(db2.exists())

    def test_generate_top5_shorts_safe_env_int_and_duplicate_guard(self) -> None:
        top5 = _load_script_module("top5_round3_test", SCRIPTS_DIR / "generate_top5_shorts.py")

        with patch.dict(os.environ, {"NEWS_LIMIT": "not-an-int"}, clear=True):
            self.assertEqual(top5._read_positive_int_env("NEWS_LIMIT", 50), 50)
        with patch.dict(os.environ, {"NEWS_LIMIT": "0"}, clear=True):
            self.assertEqual(top5._read_positive_int_env("NEWS_LIMIT", 50), 50)
        with patch.dict(os.environ, {"NEWS_LIMIT": "25"}, clear=True):
            self.assertEqual(top5._read_positive_int_env("NEWS_LIMIT", 50), 25)

        history = [
            {
                "article_url": "https://example.com/already?utm_source=x",
                "article_title": "Already covered story",
            }
        ]
        articles = [
            {"title": "Already covered story", "url": "https://example.com/already"},
            {"title": "Brand new chip", "url": "https://example.com/new-chip"},
        ]
        selected = top5.select_candidates(articles, history, [])
        self.assertEqual([a["url"] for a in selected], ["https://example.com/new-chip"])

    def test_render_cached_korean_short_date_guard_and_delegates_to_generate_video_from_news(self) -> None:
        render = _load_script_module(
            "render_cached_round3_test", SCRIPTS_DIR / "render_cached_korean_short.py"
        )
        self.assertEqual(render.format_korean_date("2026-06-09T10:00:00Z"), "2026년 6월 9일")
        self.assertEqual(render.format_korean_date("2026-xx-yy"), "최근")
        self.assertEqual(render.format_korean_date("2026-13-45"), "최근")
        self.assertNotIn(
            "프레임워크 랩톱 13 프로",
            (SCRIPTS_DIR / "render_cached_korean_short.py").read_text(encoding="utf-8"),
        )

        fake_yt = Mock()
        fake_yt.generate_video_from_news.return_value = "out.mp4"
        fake_yt.metadata = {"title": "생성된 제목"}
        sample_article = {
            "source": "src",
            "title": "New GPU",
            "url": "https://example.com/gpu",
            "published_at": "2026-06-09T00:00:00Z",
            "summary": "Summary",
            "content": "Detailed content about the new GPU launch.",
            "score": 85,
        }
        with patch.object(render, "get_latest_news_candidates", return_value=[sample_article]), patch.object(
            render.YouTube, "for_local_generation", return_value=fake_yt
        ), patch.object(render, "TTS", return_value="tts-obj"), patch.object(
            render, "mark_news_processed"
        ) as mark_mock:
            rc = render.main(["--article-index", "1"])

        self.assertEqual(rc, 0)
        fake_yt.generate_video_from_news.assert_called_once()
        self.assertEqual(fake_yt.generate_video_from_news.call_args.args[0], "tts-obj")
        mark_mock.assert_called_once_with("https://example.com/gpu")

    def test_shell_and_powershell_scripts_hardening(self) -> None:
        upload_sh = (SCRIPTS_DIR / "upload_video.sh").read_text(encoding="utf-8")
        self.assertIn("set -euo pipefail", upload_sh)
        self.assertIn('ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"', upload_sh)
        self.assertIn('cd "$ROOT_DIR"', upload_sh)
        self.assertIn('[[ -n "$id" ]] && grep -Fxq -- "$id" <<< "$youtube_ids"', upload_sh)
        self.assertIn('read -r -p', upload_sh)
        self.assertIn('"$PYTHON" src/cron.py youtube "$id"', upload_sh)

        setup_sh = (SCRIPTS_DIR / "setup_local.sh").read_text(encoding="utf-8")
        self.assertIn("chmod 600 .env", setup_sh)
        self.assertNotIn("OLLAMA_MODELS_JSON=", setup_sh)
        self.assertIn("--connect-timeout", setup_sh)
        self.assertIn("--max-time", setup_sh)
        self.assertIn('not ollama_model.lower().startswith("gemini")', setup_sh)
        self.assertIn("and ollama_model not in installed", setup_sh)

        setup_ps1 = (SCRIPTS_DIR / "setup_local_windows.ps1").read_text(encoding="utf-8")
        self.assertIn("[System.IO.File]::ReadAllText($ConfigPath, [System.Text.Encoding]::UTF8)", setup_ps1)
        self.assertIn('Add-Member -NotePropertyName "imagemagick_path"', setup_ps1)
        self.assertIn('Add-Member -NotePropertyName "firefox_profile"', setup_ps1)
        self.assertIn('Add-Member -NotePropertyName "ollama_base_url"', setup_ps1)
        self.assertGreaterEqual(setup_ps1.count("if ($LASTEXITCODE -ne 0)"), 3)

        job_ps1 = (SCRIPTS_DIR / "run_two_hour_short_job_windows.ps1").read_text(encoding="utf-8")
        self.assertIn('$ErrorActionPreference = "Continue"', job_ps1)
        self.assertIn("finally {", job_ps1)
        self.assertIn("exit $jobExit", job_ps1)


if __name__ == "__main__":
    unittest.main()
