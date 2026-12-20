import base64
import http.server
import importlib
import io
import json
import os
import socket
import ssl
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.error
import urllib.request
import warnings
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

import requests
import urllib3

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


def _ensure_optional_stub(module_name: str, attrs: dict | None = None) -> None:
    try:
        importlib.import_module(module_name)
    except ModuleNotFoundError:
        stub = types.ModuleType(module_name)
        for key, value in (attrs or {}).items():
            setattr(stub, key, value)
        sys.modules.setdefault(module_name, stub)


_ensure_optional_stub("termcolor", {"colored": lambda text, *a, **kw: text})
_ensure_optional_stub("ollama", {"Client": object})
_ensure_optional_stub("kittentts", {"KittenTTS": object})

import cache
import config
import gemini_image
import llm_provider
import utils


def _build_zip_bytes(entries: list[tuple[str, bytes | None]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in entries:
            zf.writestr(zipfile.ZipInfo(name), b"" if data is None else data)
    return buf.getvalue()


def _serve_single_http_response(
    server_sock: socket.socket,
    raw_response: bytes,
    captured_requests: list[bytes],
) -> None:
    try:
        server_sock.settimeout(5.0)
        chunks: list[bytes] = []
        raw = b""
        while b"\r\n\r\n" not in raw:
            chunk = server_sock.recv(4096)
            if not chunk:
                break
            chunks.append(chunk)
            raw = b"".join(chunks)
        header_block, _, remainder = raw.partition(b"\r\n\r\n")
        content_length = 0
        for line in header_block.split(b"\r\n")[1:]:
            if line.lower().startswith(b"content-length:"):
                content_length = int(line.split(b":", 1)[1].strip())
                break
        body = remainder
        while len(body) < content_length:
            chunk = server_sock.recv(4096)
            if not chunk:
                break
            body += chunk
        captured_requests.append(header_block + b"\r\n\r\n" + body)
        server_sock.sendall(raw_response)
        try:
            server_sock.shutdown(socket.SHUT_WR)
        except OSError:
            pass
    finally:
        server_sock.close()


def _public_addrinfo(*_args, **_kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]


class _LocalTestHandler(http.server.BaseHTTPRequestHandler):
    received_hosts: list[str] = []

    def do_GET(self):
        self.__class__.received_hosts.append(self.headers.get("Host", ""))
        body = b"pinned-ok"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, _format, *_args):
        return


class UtilsSsrfIdnaNat64Tests(unittest.TestCase):
    def test_idna_normalization_blocks_unicode_loopback_and_homographs_without_dns(self) -> None:
        bad_urls = [
            "http://127。0。0。1/",
            "http://127。0。0。1:8080/admin",
            "http://ｌｏｃａｌｈｏｓｔ/admin",
            "http://ｌｏｃａｌｈｏｓｔ。/admin",
            "http://app.ｌｏｃａｌ/status",
            "http://ｍｅｔａｄａｔａ.google.internal/computeMetadata/v1/",
            "http://" + ("가" * 70) + ".example.com/",
        ]
        for bad_url in bad_urls:
            with self.subTest(url=bad_url):
                with self.assertRaises(ValueError):
                    utils.validate_public_http_url(bad_url, resolve_dns=False)

    def test_nat64_prefixes_validate_embedded_ipv4(self) -> None:
        blocked_cases = [
            ("http://[64:ff9b::127.0.0.1]/secret", "127.0.0.1"),
            ("http://[64:ff9b::169.254.169.254]/latest/meta-data/", "169.254.169.254"),
            ("http://[64:ff9b::10.0.0.1]/internal", "10.0.0.1"),
            ("http://[64:ff9b::192.168.1.1]/admin", "192.168.1.1"),
            ("http://[64:ff9b:1::127.0.0.1]/secret", "127.0.0.1"),
            ("http://[64:ff9b:1::93.184.216.34]/local-nat64", "64:ff9b:1::"),
        ]
        for bad_url, expected_fragment in blocked_cases:
            with self.subTest(url=bad_url):
                with self.assertRaises(ValueError) as ctx:
                    utils.validate_public_http_url(bad_url, resolve_dns=False)
                self.assertIn(expected_fragment, str(ctx.exception))

        # Standard globally routable IPv6 remains valid.
        self.assertEqual(
            utils.validate_public_http_url(
                "https://[2606:2800:220:1:248:1893:25c8:1946]/ok", resolve_dns=False
            ),
            "https://[2606:2800:220:1:248:1893:25c8:1946]/ok",
        )

    def test_validate_and_resolve_public_url_returns_tuple_and_wrapper_returns_str(self) -> None:
        url, ips = utils._validate_and_resolve_public_url("https://93.184.216.34/a")
        self.assertEqual(url, "https://93.184.216.34/a")
        self.assertEqual(ips, ["93.184.216.34"])

        with patch("utils.socket.getaddrinfo", side_effect=_public_addrinfo):
            url2, ips2 = utils._validate_and_resolve_public_url("https://example.com/feed")
            self.assertEqual(url2, "https://example.com/feed")
            self.assertEqual(ips2, ["93.184.216.34"])
            self.assertEqual(
                utils.validate_public_http_url("https://example.com/feed"),
                "https://example.com/feed",
            )


class UtilsDnsPinningAndProxyTests(unittest.TestCase):
    def setUp(self) -> None:
        _LocalTestHandler.received_hosts = []
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _LocalTestHandler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def test_safe_http_get_pins_dns_and_disables_env_proxies(self) -> None:
        calls = 0

        def rebinding_getaddrinfo(_host, port, *_args, **_kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]
            raise AssertionError("socket.getaddrinfo must not be called a second time (DNS rebinding TOCTOU)")

        url = f"http://rebind-test.example:{self.port}/hello"
        with patch.dict(
            os.environ,
            {"HTTP_PROXY": "http://127.0.0.1:1", "HTTPS_PROXY": "http://127.0.0.1:1"},
            clear=False,
        ), patch("utils.socket.getaddrinfo", side_effect=rebinding_getaddrinfo), patch(
            "utils._validate_public_ip"
        ):
            resp = utils.safe_http_get(url, timeout=5)

        self.assertEqual(calls, 1)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.content, b"pinned-ok")
        self.assertEqual(_LocalTestHandler.received_hosts, [f"rebind-test.example:{self.port}"])

    def test_safe_urlopen_read_pins_dns_and_disables_env_proxies(self) -> None:
        calls = 0

        def rebinding_getaddrinfo(_host, port, *_args, **_kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]
            raise AssertionError("socket.getaddrinfo must not be called a second time (DNS rebinding TOCTOU)")

        url = f"http://rebind-urllib.example:{self.port}/hello"
        with patch.dict(
            os.environ,
            {"HTTP_PROXY": "http://127.0.0.1:1", "HTTPS_PROXY": "http://127.0.0.1:1"},
            clear=False,
        ), patch("utils.socket.getaddrinfo", side_effect=rebinding_getaddrinfo), patch(
            "utils._validate_public_ip"
        ):
            body, final_url = utils.safe_urlopen_read(url, timeout=5)

        self.assertEqual(calls, 1)
        self.assertEqual(body, b"pinned-ok")
        self.assertEqual(final_url, url)
        self.assertEqual(_LocalTestHandler.received_hosts, [f"rebind-urllib.example:{self.port}"])

    def test_pinned_urllib_https_handler_preserves_sni_while_connecting_to_pinned_ip(self) -> None:
        handler = utils._PinnedUrllibHTTPSHandler("sni-target.example", ("93.184.216.34",))
        fake_sock = Mock()
        wrapped_sock = Mock()
        captured_sni: list[str] = []

        def fake_wrap(sock, server_hostname=None):
            captured_sni.append(server_hostname)
            return wrapped_sock

        handler._context = Mock()
        handler._context.wrap_socket.side_effect = fake_wrap

        captured_connect: list[tuple] = []

        def fake_connect(ips, port, **_kwargs):
            captured_connect.append((tuple(ips), port))
            return fake_sock

        with patch("utils._connect_pinned_ips", side_effect=fake_connect):
            # Build the pinned connection class via do_open interception.
            def inspect_do_open(http_class, _req, **http_conn_args):
                conn = http_class("sni-target.example", port=443, **http_conn_args)
                conn.connect()
                return conn

            with patch.object(handler, "do_open", side_effect=inspect_do_open):
                req = urllib.request.Request("https://sni-target.example/path")
                handler.https_open(req)

        self.assertEqual(captured_connect, [(("93.184.216.34",), 443)])
        self.assertEqual(captured_sni, ["sni-target.example"])

    def test_pinned_requests_https_adapter_verifies_sni_cert_reqs_host_ip_and_ignores_proxy(self) -> None:
        raw_http_ok = (
            b"HTTP/1.1 200 OK\r\n"
            b"Content-Type: text/plain\r\n"
            b"Content-Length: 8\r\n"
            b"Connection: close\r\n"
            b"\r\n"
            b"https-ok"
        )
        scenarios = [
            (
                "safe_http_get",
                lambda: utils.safe_http_get("https://secure.example.com/ok", timeout=5),
                b"GET /ok HTTP/1.1",
            ),
            (
                "safe_http_request_post",
                lambda: utils.safe_http_request(
                    "POST",
                    "https://secure.example.com/v1",
                    json={"ping": True},
                    timeout=5,
                ),
                b"POST /v1 HTTP/1.1",
            ),
        ]

        for label, invoker, expected_request_line in scenarios:
            with self.subTest(case=label):
                dns_calls = 0
                captured_connects: list[tuple[tuple[str, ...], int]] = []
                captured_tls: list[tuple[str | None, object]] = []
                captured_requests: list[bytes] = []
                server_threads: list[threading.Thread] = []

                def single_getaddrinfo(_host, port, *_args, **_kwargs):
                    nonlocal dns_calls
                    dns_calls += 1
                    if dns_calls > 1:
                        raise AssertionError("socket.getaddrinfo must be called only once")
                    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

                def fake_connect_pinned(resolved_ips, port, **_kwargs):
                    captured_connects.append((tuple(resolved_ips), port))
                    client_sock, server_sock = socket.socketpair()
                    thread = threading.Thread(
                        target=_serve_single_http_response,
                        args=(server_sock, raw_http_ok, captured_requests),
                        daemon=True,
                    )
                    thread.start()
                    server_threads.append(thread)
                    return client_sock

                def fake_ssl_wrap(*, sock, cert_reqs=None, server_hostname=None, **_kwargs):
                    captured_tls.append((server_hostname, cert_reqs))
                    return urllib3.connection._WrappedAndVerifiedSocket(
                        socket=sock,
                        is_verified=True,
                    )

                with patch.dict(
                    os.environ,
                    {"HTTP_PROXY": "http://127.0.0.1:1", "HTTPS_PROXY": "http://127.0.0.1:1"},
                    clear=False,
                ), patch("utils.socket.getaddrinfo", side_effect=single_getaddrinfo), patch(
                    "utils._connect_pinned_ips", side_effect=fake_connect_pinned
                ), patch(
                    "urllib3.connection._ssl_wrap_socket_and_match_hostname",
                    side_effect=fake_ssl_wrap,
                ):
                    resp = invoker()

                for thread in server_threads:
                    thread.join(timeout=2)

                self.assertEqual(dns_calls, 1)
                self.assertEqual(resp.status_code, 200)
                self.assertEqual(resp.content, b"https-ok")
                self.assertEqual(captured_connects, [(("93.184.216.34",), 443)])
                self.assertEqual(len(captured_tls), 1)
                seen_sni, seen_cert_reqs = captured_tls[0]
                self.assertEqual(seen_sni, "secure.example.com")
                self.assertEqual(
                    urllib3.util.ssl_.resolve_cert_reqs(seen_cert_reqs),
                    ssl.CERT_REQUIRED,
                )
                self.assertEqual(len(captured_requests), 1)
                raw_req = captured_requests[0]
                self.assertTrue(raw_req.startswith(expected_request_line + b"\r\n"))
                self.assertIn(b"\r\nhost: secure.example.com\r\n", raw_req.lower())


class UtilsRedirectHeaderStrippingTests(unittest.TestCase):
    def _sensitive_headers(self) -> dict[str, str]:
        return {
            "Authorization": "Bearer top-secret",
            "Proxy-Authorization": "Basic proxy-secret",
            "Cookie": "sid=abc123",
            "X-Api-Key": "api-secret",
            "x-goog-api-key": "google-secret",
            "User-Agent": "ITShortPrinter/1.0",
        }

    def test_safe_http_get_strips_sensitive_headers_on_cross_origin_port_and_downgrade(self) -> None:
        scenarios = [
            ("cross_host", "https://a.example/start", "https://b.example/end", True),
            ("cross_port", "https://a.example/start", "https://a.example:8443/end", True),
            ("downgrade", "https://a.example:8443/start", "http://a.example:8443/end", True),
            ("same_origin_explicit_port", "https://a.example/start", "https://A.EXAMPLE:443/end", False),
        ]
        for name, start_url, target_url, expect_stripped in scenarios:
            with self.subTest(scenario=name):
                seen_headers: list[dict] = []

                def fake_get(_url, **kwargs):
                    seen_headers.append(dict(kwargs.get("headers") or {}))
                    if len(seen_headers) == 1:
                        return Mock(status_code=302, headers={"Location": target_url})
                    return Mock(status_code=200, headers={}, content=b"ok", iter_content=Mock(side_effect=None))

                # Ensure fake final response does not trigger iter_content mock confusion
                def clean_get(_url, **kwargs):
                    seen_headers.append(dict(kwargs.get("headers") or {}))
                    if len(seen_headers) == 1:
                        return Mock(status_code=302, headers={"Location": target_url})
                    resp = requests.Response()
                    resp.status_code = 200
                    resp._content = b"ok"
                    return resp

                with patch("utils.socket.getaddrinfo", side_effect=_public_addrinfo):
                    utils.safe_http_get(start_url, requester=clean_get, headers=self._sensitive_headers())

                self.assertEqual(len(seen_headers), 2)
                self.assertEqual(seen_headers[0]["Authorization"], "Bearer top-secret")
                self.assertEqual(seen_headers[1]["User-Agent"], "ITShortPrinter/1.0")
                lowered = {k.lower() for k in seen_headers[1]}
                if expect_stripped:
                    for sensitive in ("authorization", "proxy-authorization", "cookie", "x-api-key", "x-goog-api-key"):
                        self.assertNotIn(sensitive, lowered)
                else:
                    self.assertIn("authorization", lowered)
                    self.assertIn("x-goog-api-key", lowered)

    def test_safe_http_get_suppresses_session_sensitive_headers_on_cross_origin_redirect(self) -> None:
        session = requests.Session()
        session.headers["Authorization"] = "Bearer session-secret"
        session.headers["X-Api-Key"] = "session-api-key"
        session.headers["User-Agent"] = "SessionAgent/1.0"

        captured_prepared: list[requests.PreparedRequest] = []

        def fake_send(prepared_req, **_kwargs):
            captured_prepared.append(prepared_req)
            resp = requests.Response()
            if len(captured_prepared) == 1:
                resp.status_code = 302
                resp.headers["Location"] = "https://other.example/dest"
            else:
                resp.status_code = 200
                resp._content = b"done"
            return resp

        session.send = fake_send
        with patch("utils.socket.getaddrinfo", side_effect=_public_addrinfo):
            resp = utils.safe_http_get("https://origin.example/start", session=session)

        self.assertEqual(resp.content, b"done")
        self.assertEqual(len(captured_prepared), 2)
        self.assertIn("Authorization", captured_prepared[0].headers)
        self.assertNotIn("Authorization", captured_prepared[1].headers)
        self.assertNotIn("X-Api-Key", captured_prepared[1].headers)
        self.assertEqual(captured_prepared[1].headers.get("User-Agent"), "SessionAgent/1.0")

    def test_safe_urlopen_read_strips_sensitive_headers_on_cross_origin_and_downgrade(self) -> None:
        seen_requests: list[urllib.request.Request] = []

        class FakeOpener:
            def open(self, req, timeout=None):
                seen_requests.append(req)
                if len(seen_requests) == 1:
                    raise urllib.error.HTTPError(
                        req.full_url,
                        302,
                        "Found",
                        {"Location": "http://origin.example/downgraded"},
                        io.BytesIO(b""),
                    )
                resp = Mock()
                resp.status = 200
                resp.headers = {}
                resp.read = io.BytesIO(b"urllib-ok").read
                cm = Mock()
                cm.__enter__ = Mock(return_value=resp)
                cm.__exit__ = Mock(return_value=False)
                return cm

        with patch("utils.socket.getaddrinfo", side_effect=_public_addrinfo):
            body, final_url = utils.safe_urlopen_read(
                "https://origin.example/start",
                headers=self._sensitive_headers(),
                opener=FakeOpener(),
            )

        self.assertEqual(body, b"urllib-ok")
        self.assertEqual(final_url, "http://origin.example/downgraded")
        self.assertEqual(len(seen_requests), 2)
        first_headers = {k.lower(): v for k, v in seen_requests[0].header_items()}
        second_headers = {k.lower(): v for k, v in seen_requests[1].header_items()}
        self.assertIn("authorization", first_headers)
        for sensitive in ("authorization", "proxy-authorization", "cookie", "x-api-key", "x-goog-api-key"):
            self.assertNotIn(sensitive, second_headers)
        self.assertEqual(second_headers.get("user-agent"), "ITShortPrinter/1.0")


class UtilsZipAndSongsSecurityTests(unittest.TestCase):
    def test_safe_extract_zip_rejects_colons_and_windows_reserved_device_names(self) -> None:
        bad_names = [
            "sub/track:ads.mp3",
            "dir:stream/track.mp3",
            "CON.mp3",
            "sub/nul.wav",
            "aux/song.mp3",
            "PRN",
            "COM1.mp3",
            "com9.flac",
            "LPT1.ogg",
            "lpt9.mp3",
            "con .mp3",
        ]
        for bad_name in bad_names:
            with self.subTest(name=bad_name), tempfile.TemporaryDirectory() as tmpdir:
                dest_dir = Path(tmpdir) / "dest"
                dest_dir.mkdir()
                raw_zip = _build_zip_bytes([("ok.mp3", b"ok"), (bad_name, b"x")])
                with zipfile.ZipFile(io.BytesIO(raw_zip), "r") as zf:
                    with self.assertRaises(ValueError):
                        utils.safe_extract_zip(zf, dest_dir)
                self.assertEqual(list(dest_dir.rglob("*")), [])

    def test_safe_extract_zip_atomic_staging_preserves_existing_files_and_leaves_no_empty_dirs(self) -> None:
        info1 = zipfile.ZipInfo("nested/existing.mp3")
        info1.file_size = 3
        info2 = zipfile.ZipInfo("newdir/spoofed.mp3")
        info2.file_size = 10  # Spoofed small size; actual stream exceeds limit

        class SpoofedZip:
            def infolist(self):
                return [info1, info2]

            def open(self, info, _mode="r"):
                if info is info1:
                    return io.BytesIO(b"NEW")
                return io.BytesIO(b"Z" * 2048)

        with tempfile.TemporaryDirectory() as tmpdir:
            dest_dir = Path(tmpdir) / "songs"
            existing = dest_dir / "nested" / "existing.mp3"
            existing.parent.mkdir(parents=True)
            existing.write_bytes(b"ORIGINAL")

            with self.assertRaises(ValueError):
                utils.safe_extract_zip(
                    SpoofedZip(),  # type: ignore[arg-type]
                    dest_dir,
                    max_member_bytes=256,
                )

            self.assertEqual(existing.read_bytes(), b"ORIGINAL")
            self.assertFalse((dest_dir / "newdir").exists())
            self.assertEqual([p for p in dest_dir.iterdir() if p.name.startswith(".zip-stage-")], [])

    def test_safe_extract_zip_rejects_type_collision_before_partial_commit(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            dest_dir = Path(tmpdir) / "songs"
            (dest_dir / "existing_dir").mkdir(parents=True)
            raw_zip = _build_zip_bytes([("alpha.mp3", b"a"), ("existing_dir", b"b")])
            with zipfile.ZipFile(io.BytesIO(raw_zip), "r") as zf:
                with self.assertRaises(ValueError):
                    utils.safe_extract_zip(zf, dest_dir)
            self.assertFalse((dest_dir / "alpha.mp3").exists())
            self.assertTrue((dest_dir / "existing_dir").is_dir())

            # File colliding with a directory ancestor also fails atomically
            dest_dir2 = Path(tmpdir) / "songs2"
            dest_dir2.mkdir()
            (dest_dir2 / "blocker").write_bytes(b"file")
            raw_zip2 = _build_zip_bytes([("alpha.mp3", b"a"), ("blocker/track.mp3", b"b")])
            with zipfile.ZipFile(io.BytesIO(raw_zip2), "r") as zf:
                with self.assertRaises(ValueError):
                    utils.safe_extract_zip(zf, dest_dir2)
            self.assertFalse((dest_dir2 / "alpha.mp3").exists())
            self.assertTrue((dest_dir2 / "blocker").is_file())

    def test_safe_extract_zip_rejects_intra_archive_collisions_duplicates_and_preexisting_symlinks(self) -> None:
        intra_cases = [
            ("dir_then_file_same_name", [("a.mp3", b"a"), ("sub/", None), ("sub", b"b")]),
            ("file_then_nested_child", [("a.mp3", b"a"), ("sub", b"b"), ("sub/child.mp3", b"c")]),
            ("duplicate_file_entry", [("a.mp3", b"1"), ("a.mp3", b"2")]),
        ]
        for label, entries in intra_cases:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as tmpdir:
                dest_dir = Path(tmpdir) / "nonexistent_dest"
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", UserWarning)
                    raw_zip = _build_zip_bytes(entries)
                with zipfile.ZipFile(io.BytesIO(raw_zip), "r") as zf:
                    with self.assertRaises(ValueError):
                        utils.safe_extract_zip(zf, dest_dir)
                self.assertFalse(dest_dir.exists())

                existing_dest = Path(tmpdir) / "existing_dest"
                existing_dest.mkdir()
                sentinel = existing_dest / "keep.txt"
                sentinel.write_bytes(b"keep")
                with zipfile.ZipFile(io.BytesIO(raw_zip), "r") as zf:
                    with self.assertRaises(ValueError):
                        utils.safe_extract_zip(zf, existing_dest)
                self.assertEqual([p.name for p in existing_dest.iterdir()], ["keep.txt"])
                self.assertEqual(sentinel.read_bytes(), b"keep")

        # Pre-existing symlink collision on target file or intermediate parent leaves dest_dir untouched
        with tempfile.TemporaryDirectory() as tmpdir:
            dest_dir = Path(tmpdir) / "symlink_dest"
            dest_dir.mkdir()
            fake_link_file = dest_dir / "link.mp3"
            fake_link_file.write_bytes(b"orig-link")
            fake_link_dir = dest_dir / "link_dir"
            fake_link_dir.mkdir()

            orig_is_symlink = Path.is_symlink

            def fake_is_symlink(self_path: Path) -> bool:
                if self_path.name in {"link.mp3", "link_dir"}:
                    return True
                return orig_is_symlink(self_path)

            file_collision_zip = _build_zip_bytes([("alpha.mp3", b"a"), ("link.mp3", b"overwrite")])
            parent_collision_zip = _build_zip_bytes([("alpha.mp3", b"a"), ("link_dir/track.mp3", b"nested")])

            with patch.object(Path, "is_symlink", autospec=True, side_effect=fake_is_symlink), patch.object(
                utils.tempfile,
                "TemporaryDirectory",
                side_effect=AssertionError("staging must not start on pre-existing symlink collision"),
            ):
                with zipfile.ZipFile(io.BytesIO(file_collision_zip), "r") as zf:
                    with self.assertRaises(ValueError):
                        utils.safe_extract_zip(zf, dest_dir)
                with zipfile.ZipFile(io.BytesIO(parent_collision_zip), "r") as zf:
                    with self.assertRaises(ValueError):
                        utils.safe_extract_zip(zf, dest_dir)
                # dest_dir itself being a symlink/junction must be rejected before resolve/mkdir
                with zipfile.ZipFile(io.BytesIO(file_collision_zip), "r") as zf:
                    with self.assertRaises(ValueError):
                        utils.safe_extract_zip(zf, fake_link_dir)

            self.assertFalse((dest_dir / "alpha.mp3").exists())
            self.assertEqual(fake_link_file.read_bytes(), b"orig-link")
            self.assertEqual(list(fake_link_dir.iterdir()), [])

    def test_list_song_files_recursive_flac_and_skips_symlinks_and_junctions(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            songs_dir = Path(tmpdir) / "Songs"
            nested = songs_dir / "pack" / "sub"
            nested.mkdir(parents=True)
            flac_file = nested / "track.flac"
            flac_file.write_bytes(b"flac-bytes")
            link_file = songs_dir / "fake_symlink.mp3"
            link_file.write_bytes(b"symlink-bytes")
            junc_dir = songs_dir / "fake_junction"
            junc_dir.mkdir()
            (junc_dir / "hidden.mp3").write_bytes(b"junction-bytes")

            orig_is_symlink = Path.is_symlink
            orig_is_junction = getattr(Path, "is_junction", None)

            def fake_is_symlink(self_path: Path) -> bool:
                if self_path.name == "fake_symlink.mp3":
                    return True
                return orig_is_symlink(self_path)

            def fake_is_junction(self_path: Path) -> bool:
                if self_path.name == "fake_junction":
                    return True
                return orig_is_junction(self_path) if orig_is_junction else False

            with patch.object(Path, "is_symlink", autospec=True, side_effect=fake_is_symlink), patch.object(
                Path, "is_junction", autospec=True, side_effect=fake_is_junction
            ), patch.object(utils, "ROOT_DIR", tmpdir), patch.object(utils, "success"):
                found = utils._list_song_files(songs_dir)
                chosen = utils.choose_random_song()

            self.assertEqual(found, [str(flac_file)])
            self.assertEqual(chosen, str(flac_file))

    def test_fetch_songs_zero_audio_triggers_fallback_url(self) -> None:
        empty_audio_zip = _build_zip_bytes([("README.txt", b"no songs here")])
        valid_audio_zip = _build_zip_bytes([("album/beat.flac", b"flac-data")])

        resp1 = Mock(status_code=200, headers={}, content=empty_audio_zip)
        resp1.raise_for_status = Mock()
        resp2 = Mock(status_code=200, headers={}, content=valid_audio_zip)
        resp2.raise_for_status = Mock()

        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.object(utils, "ROOT_DIR", tmpdir), patch.object(
                utils, "get_zip_url", return_value="https://first.example/empty.zip"
            ), patch.object(
                utils, "DEFAULT_SONG_ARCHIVE_URLS", ["https://second.example/good.zip"]
            ), patch.object(utils, "info"), patch.object(utils, "warning"), patch.object(
                utils, "success"
            ) as mock_success, patch.object(utils, "error") as mock_error, patch(
                "utils.socket.getaddrinfo", side_effect=_public_addrinfo
            ), patch("requests.get", side_effect=[resp1, resp2]) as mock_get:
                utils.fetch_songs()

            self.assertEqual(mock_get.call_count, 2)
            self.assertEqual(
                (Path(tmpdir) / "Songs" / "album" / "beat.flac").read_bytes(),
                b"flac-data",
            )
            mock_success.assert_called_once()
            mock_error.assert_not_called()


class LlmAndGeminiImageSecurityTests(unittest.TestCase):
    def test_gemini_text_validates_base_url_model_redirects_and_response_shapes(self) -> None:
        fake_requests = Mock()
        with patch.object(llm_provider, "requests", fake_requests), patch.object(
            llm_provider, "get_nanobanana2_api_key", return_value="secret-key"
        ):
            # Bad base_url rejected before HTTP call
            for bad_base in ("http://127.0.0.1:8080", "http://127。0。0。1/v1", "file:///etc/passwd"):
                with self.subTest(bad_base=bad_base):
                    with patch.object(llm_provider, "get_nanobanana2_api_base_url", return_value=bad_base):
                        with self.assertRaises(ValueError):
                            llm_provider._generate_text_with_gemini("hi", "gemini-2.5-flash")
            fake_requests.post.assert_not_called()

            # Bad model name rejected before HTTP call
            with patch.object(
                llm_provider,
                "get_nanobanana2_api_base_url",
                return_value="https://generativelanguage.googleapis.com/v1beta",
            ):
                for bad_model in ("", "..", "gemini..flash", "gemini/evil", "gemini?x=1", "gemini#frag", "gemini@host", "gemini flash"):
                    with self.subTest(bad_model=bad_model):
                        with self.assertRaises(ValueError):
                            llm_provider._generate_text_with_gemini("hi", bad_model)
                fake_requests.post.assert_not_called()

                # 3xx redirect rejected explicitly and allow_redirects=False passed
                redir_resp = Mock(status_code=302)
                fake_requests.post.return_value = redir_resp
                with self.assertRaises(RuntimeError):
                    llm_provider._generate_text_with_gemini("hi", "gemini-2.5-flash")
                self.assertIs(fake_requests.post.call_args.kwargs["allow_redirects"], False)
                redir_resp.json.assert_not_called()

                # {"text": null} does not become "None"
                null_text_resp = Mock(status_code=200)
                null_text_resp.raise_for_status.return_value = None
                null_text_resp.json.return_value = {
                    "candidates": [{"content": {"parts": [{"text": None}]}}]
                }
                fake_requests.post.return_value = null_text_resp
                with self.assertRaises(RuntimeError):
                    llm_provider._generate_text_with_gemini("hi", "gemini-2.5-flash")

                # Non-dict body / non-list candidates / non-list parts fail cleanly
                for malformed in (["list"], {"candidates": "bad"}, {"candidates": [{"content": {"parts": "bad"}}]}):
                    malformed_resp = Mock(status_code=200)
                    malformed_resp.raise_for_status.return_value = None
                    malformed_resp.json.return_value = malformed
                    fake_requests.post.return_value = malformed_resp
                    with self.assertRaises(RuntimeError):
                        llm_provider._generate_text_with_gemini("hi", "gemini-2.5-flash")

    def test_ollama_generate_text_guards_none_or_blank_content(self) -> None:
        fake_client = Mock()
        fake_client.chat.return_value = {"message": {"content": None}}
        with patch.object(llm_provider, "_client", return_value=fake_client):
            with self.assertRaises(RuntimeError):
                llm_provider.generate_text("hello", model_name="gemma4:e4b")

    def test_gemini_image_validates_base_url_model_redirects_and_malformed_parts(self) -> None:
        fake_requests = Mock()
        with patch.object(gemini_image, "requests", fake_requests):
            with self.assertRaises(ValueError):
                gemini_image.generate_gemini_image_bytes("p", "k", "http://127.0.0.1/v1", "gemini-img")
            with self.assertRaises(ValueError):
                gemini_image.generate_gemini_image_bytes("p", "k", "https://example.test/v1", "../evil")
            fake_requests.post.assert_not_called()

            redir_resp = Mock(status_code=307)
            fake_requests.post.return_value = redir_resp
            with self.assertRaises(RuntimeError):
                gemini_image.generate_gemini_image_bytes("p", "k", "https://example.test/v1", "gemini-img")
            self.assertIs(fake_requests.post.call_args.kwargs["allow_redirects"], False)
            redir_resp.json.assert_not_called()

        # Malformed candidates/parts, invalid base64 skipped, uppercase mimeType accepted
        valid_b64 = base64.b64encode(b"png-bytes").decode("ascii")
        self.assertIsNone(gemini_image.extract_gemini_image_bytes({"candidates": "not-a-list"}))
        self.assertIsNone(
            gemini_image.extract_gemini_image_bytes({"candidates": [{"content": {"parts": "not-a-list"}}]})
        )
        extracted = gemini_image.extract_gemini_image_bytes(
            {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {"inlineData": {"mimeType": "IMAGE/PNG", "data": 12345}},
                                {"inlineData": {"mimeType": "IMAGE/PNG", "data": "!!!not-base64!!!"}},
                                {"inlineData": {"mimeType": "IMAGE/PNG", "data": valid_b64}},
                            ]
                        }
                    }
                ]
            }
        )
        self.assertEqual(extracted, b"png-bytes")

    def test_gemini_text_and_image_real_requests_block_metadata_dns_ignore_proxy_and_enforce_max_bytes(self) -> None:
        metadata_addrinfo = lambda *_a, **_kw: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 443))
        ]

        # 1. Real requests.post + DNS resolving to 169.254.169.254 blocks before TCP connect
        with patch.object(llm_provider, "requests", requests), patch.object(
            gemini_image, "requests", requests
        ), patch.object(llm_provider, "get_nanobanana2_api_key", return_value="secret-key"), patch.object(
            llm_provider,
            "get_nanobanana2_api_base_url",
            return_value="https://generativelanguage.googleapis.com/v1beta",
        ), patch("utils.socket.getaddrinfo", side_effect=metadata_addrinfo), patch(
            "utils._connect_pinned_ips",
            side_effect=AssertionError("TCP connection must not be attempted for metadata IP"),
        ):
            with self.assertRaises(ValueError):
                llm_provider._generate_text_with_gemini("hi", "gemini-2.5-flash")
            with self.assertRaises(ValueError):
                gemini_image.generate_gemini_image_bytes(
                    "prompt",
                    "secret-key",
                    "https://generativelanguage.googleapis.com/v1beta",
                    "gemini-2.5-flash-image",
                )

        # 2. Real requests.post ignores HTTPS_PROXY and succeeds over pinned HTTPS transport
        text_body = json.dumps(
            {"candidates": [{"content": {"parts": [{"text": "pinned gemini reply"}]}}]}
        ).encode("utf-8")
        png_bytes = b"\x89PNG\r\n\x1a\npinned-img"
        image_body = json.dumps(
            {
                "candidates": [
                    {
                        "content": {
                            "parts": [
                                {
                                    "inlineData": {
                                        "mimeType": "image/png",
                                        "data": base64.b64encode(png_bytes).decode("ascii"),
                                    }
                                }
                            ]
                        }
                    }
                ]
            }
        ).encode("utf-8")
        oversized_body = b'{"candidates": [{"text": "' + (b"A" * 512) + b'"}]}'

        def _make_raw_response(body: bytes, *, include_content_length: bool = True) -> bytes:
            headers = [
                b"HTTP/1.1 200 OK",
                b"Content-Type: application/json",
                b"Connection: close",
            ]
            if include_content_length:
                headers.append(f"Content-Length: {len(body)}".encode("ascii"))
            return b"\r\n".join(headers) + b"\r\n\r\n" + body

        def _run_with_pinned_response(raw_response: bytes, fn):
            captured_requests: list[bytes] = []
            server_threads: list[threading.Thread] = []

            def fake_connect_pinned(_ips, _port, **_kwargs):
                client_sock, server_sock = socket.socketpair()
                thread = threading.Thread(
                    target=_serve_single_http_response,
                    args=(server_sock, raw_response, captured_requests),
                    daemon=True,
                )
                thread.start()
                server_threads.append(thread)
                return client_sock

            def fake_ssl_wrap(*, sock, **_kwargs):
                return urllib3.connection._WrappedAndVerifiedSocket(
                    socket=sock,
                    is_verified=True,
                )

            try:
                with patch.dict(
                    os.environ,
                    {"HTTP_PROXY": "http://127.0.0.1:1", "HTTPS_PROXY": "http://127.0.0.1:1"},
                    clear=False,
                ), patch.object(llm_provider, "requests", requests), patch.object(
                    gemini_image, "requests", requests
                ), patch.object(
                    llm_provider, "get_nanobanana2_api_key", return_value="secret-key"
                ), patch.object(
                    llm_provider,
                    "get_nanobanana2_api_base_url",
                    return_value="https://generativelanguage.googleapis.com/v1beta",
                ), patch("utils.socket.getaddrinfo", side_effect=_public_addrinfo), patch(
                    "utils._connect_pinned_ips", side_effect=fake_connect_pinned
                ), patch(
                    "urllib3.connection._ssl_wrap_socket_and_match_hostname",
                    side_effect=fake_ssl_wrap,
                ):
                    return fn(), captured_requests
            finally:
                for thread in server_threads:
                    thread.join(timeout=2)

        text_result, text_reqs = _run_with_pinned_response(
            _make_raw_response(text_body),
            lambda: llm_provider._generate_text_with_gemini("hi", "gemini-2.5-flash"),
        )
        self.assertEqual(text_result, "pinned gemini reply")
        self.assertEqual(len(text_reqs), 1)
        self.assertIn(b"host: generativelanguage.googleapis.com", text_reqs[0].lower())

        image_result, image_reqs = _run_with_pinned_response(
            _make_raw_response(image_body),
            lambda: gemini_image.generate_gemini_image_bytes(
                "prompt",
                "secret-key",
                "https://generativelanguage.googleapis.com/v1beta",
                "gemini-2.5-flash-image",
            ),
        )
        self.assertEqual(image_result, png_bytes)
        self.assertEqual(len(image_reqs), 1)
        self.assertIn(b"host: generativelanguage.googleapis.com", image_reqs[0].lower())

        # 3. Oversized response (> max_bytes) rejected on real requests.post path
        with patch.object(llm_provider, "DEFAULT_MAX_HTTP_BYTES", 128), patch.object(
            gemini_image, "DEFAULT_MAX_HTTP_BYTES", 128
        ):
            with self.assertRaises(ValueError):
                _run_with_pinned_response(
                    _make_raw_response(oversized_body, include_content_length=False),
                    lambda: llm_provider._generate_text_with_gemini("hi", "gemini-2.5-flash"),
                )
            with self.assertRaises(ValueError):
                _run_with_pinned_response(
                    _make_raw_response(oversized_body, include_content_length=False),
                    lambda: gemini_image.generate_gemini_image_bytes(
                        "prompt",
                        "secret-key",
                        "https://generativelanguage.googleapis.com/v1beta",
                        "gemini-2.5-flash-image",
                    ),
                )


class ConfigHardeningTests(unittest.TestCase):
    def test_load_config_returns_deepcopy_and_invalidates_on_size_change(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "config.json"
            cfg_path.write_text(json.dumps({"nested": {"items": [1, 2]}}), encoding="utf-8")
            with patch.object(config, "ROOT_DIR", tmpdir):
                config._config_cache = None
                first = config.load_config()
                first["nested"]["items"].append(999)
                second = config.load_config()
                self.assertEqual(second["nested"]["items"], [1, 2])

                # Keep identical mtime_ns but change file size
                st_before = os.stat(cfg_path)
                cfg_path.write_text(json.dumps({"nested": {"items": [1, 2, 3, 4]}}), encoding="utf-8")
                os.utime(cfg_path, ns=(st_before.st_atime_ns, st_before.st_mtime_ns))
                third = config.load_config()
                self.assertEqual(third["nested"]["items"], [1, 2, 3, 4])

    def test_null_string_getters_and_numeric_guards(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_path = Path(tmpdir) / "config.json"
            cfg_path.write_text(
                json.dumps(
                    {
                        "text_provider": None,
                        "hermes_model": None,
                        "hermes_provider": None,
                        "image_provider": None,
                        "post_bridge": {"api_key": None},
                        "threads": "bad",
                        "script_sentence_length": 0,
                        "background_music_volume": "NaN",
                        "background_music_fade_seconds": "inf",
                        "youtube_feedback": {
                            "minimum_sample": "NaN",
                            "shrinkage": "inf",
                            "min_weight": "-inf",
                            "max_weight": "nan",
                        },
                    }
                ),
                encoding="utf-8",
            )
            with patch.object(config, "ROOT_DIR", tmpdir), patch.dict(
                os.environ, {"POST_BRIDGE_API_KEY": "env-pb-key"}, clear=True
            ):
                config._config_cache = None
                self.assertEqual(config.get_text_provider(), "ollama")
                self.assertEqual(config.get_hermes_model(), "gpt-5.6-sol")
                self.assertEqual(config.get_hermes_provider(), "")
                self.assertEqual(config.get_image_provider(), "gemini")
                self.assertEqual(config.get_post_bridge_config()["api_key"], "env-pb-key")
                self.assertEqual(config.get_threads(), 2)
                self.assertEqual(config.get_script_sentence_length(), 1)
                self.assertEqual(config.get_background_music_volume(), 0.08)
                self.assertEqual(config.get_background_music_fade_seconds(), 0.75)
                fb = config.get_youtube_feedback_config()
                self.assertEqual(fb, {"minimum_sample": 5, "shrinkage": 10.0, "min_weight": 0.85, "max_weight": 1.15})

            # Non-positive threads clamps to >= 1
            cfg_path.write_text(json.dumps({"threads": -4}), encoding="utf-8")
            with patch.object(config, "ROOT_DIR", tmpdir):
                config._config_cache = None
                self.assertEqual(config.get_threads(), 1)

    def test_load_env_file_strips_only_one_matching_quote_pair(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            env_file = Path(tmpdir) / ".env"
            env_file.write_text(
                "SINGLE_NESTED=\"'inner'\"\n"
                "DOUBLE_NESTED='\"inner\"'\n"
                "MISMATCHED=\"abc'\n"
                "TRAILING=val\"\n"
                "NORMAL=\"plain\"\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {}, clear=True):
                config.load_env_file(str(env_file), override=True)
                self.assertEqual(os.environ["SINGLE_NESTED"], "'inner'")
                self.assertEqual(os.environ["DOUBLE_NESTED"], '"inner"')
                self.assertEqual(os.environ["MISMATCHED"], "\"abc'")
                self.assertEqual(os.environ["TRAILING"], 'val"')
                self.assertEqual(os.environ["NORMAL"], "plain")


class CacheAtomicityAndValidationTests(unittest.TestCase):
    def test_atomic_writer_preserves_file_on_serialization_and_replace_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.object(cache, "ROOT_DIR", tmpdir):
                cache.add_account("youtube", {"id": "acc-1", "nickname": "First"})
                yt_path = Path(cache.get_youtube_cache_path())
                original = yt_path.read_text(encoding="utf-8")

                # Non-serializable payload must not corrupt file or leave temp files
                with self.assertRaises(TypeError):
                    cache.add_account("youtube", {"id": "acc-bad", "bad": object()})
                self.assertEqual(yt_path.read_text(encoding="utf-8"), original)
                self.assertEqual(list(yt_path.parent.glob("*.tmp")), [])

                # Failure in os.replace cleans up temp file and preserves original
                with patch("cache.os.replace", side_effect=OSError("disk error")):
                    with self.assertRaises(OSError):
                        cache.add_account("youtube", {"id": "acc-2", "nickname": "Second"})
                self.assertEqual(yt_path.read_text(encoding="utf-8"), original)
                self.assertEqual(list(yt_path.parent.glob("*.tmp")), [])

    def test_news_cache_ignores_none_and_non_string_urls(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.object(cache, "ROOT_DIR", tmpdir):
                cache.mark_news_processed(None)  # type: ignore[arg-type]
                cache.mark_news_processed(12345)  # type: ignore[arg-type]
                cache.mark_news_processed("   ")
                cache.mark_news_processed("https://example.com/news-1")
                self.assertEqual(cache.get_processed_news_urls(), ["https://example.com/news-1"])

                # Corrupt entries in JSON are also filtered on read
                news_path = Path(cache.get_news_cache_path())
                news_path.write_text(
                    json.dumps({"processed_urls": [None, 42, "", " https://example.com/a "], "latest_candidates": []}),
                    encoding="utf-8",
                )
                self.assertEqual(cache.get_processed_news_urls(), ["https://example.com/a"])


class CronValidationAndCleanupTests(unittest.TestCase):
    def _import_cron(self):
        fake_modules = {
            "kittentts": types.ModuleType("kittentts"),
            "ollama": types.ModuleType("ollama"),
            "llm_provider": types.SimpleNamespace(select_model=lambda _m: None),
            "classes.Tts": types.SimpleNamespace(TTS=object),
            "classes.Twitter": types.SimpleNamespace(Twitter=object),
            "classes.YouTube": types.SimpleNamespace(YouTube=object),
        }
        sys.modules.pop("cron", None)
        with patch.dict(sys.modules, fake_modules):
            import cron
        return cron

    def test_cron_validates_args_and_account_before_initializing_tts_or_twitter(self) -> None:
        cron = self._import_cron()
        try:
            for argv, accounts in (
                (["cron.py"], []),
                (["cron.py", "youtube"], []),
                (["cron.py", "youtube", "   "], []),
                (["cron.py", "youtube", "missing-id"], [{"id": "other"}, "not-a-dict"]),
                (["cron.py", "twitter", "missing-id"], [{"id": "tw-1"}]),
            ):
                with self.subTest(argv=argv):
                    with patch.object(sys, "argv", argv), patch.object(
                        cron, "get_accounts", return_value=accounts
                    ), patch.object(cron, "TTS") as tts_mock, patch.object(
                        cron, "Twitter"
                    ) as twitter_mock, patch.object(cron, "error"):
                        with self.assertRaises(SystemExit) as ctx:
                            cron.main()
                    self.assertEqual(ctx.exception.code, 1)
                    tts_mock.assert_not_called()
                    twitter_mock.assert_not_called()
        finally:
            sys.modules.pop("cron", None)

    def test_cron_closes_twitter_browser_in_finally_on_error(self) -> None:
        cron = self._import_cron()
        try:
            # 1. Calls twitter.quit() when present
            tw_with_quit = types.SimpleNamespace(
                post=Mock(side_effect=RuntimeError("post failed")),
                quit=Mock(),
                browser=types.SimpleNamespace(quit=Mock()),
            )
            with patch.object(sys, "argv", ["cron.py", "twitter", "tw-1", "gemma4:e4b"]), patch.object(
                cron,
                "get_accounts",
                return_value=[{"id": "tw-1", "nickname": "n", "firefox_profile": "/p", "topic": "t"}],
            ), patch.object(cron, "Twitter", return_value=tw_with_quit), patch.object(
                cron, "select_model"
            ), patch.object(cron, "get_verbose", return_value=False):
                with self.assertRaises(RuntimeError):
                    cron.main()
            tw_with_quit.quit.assert_called_once()
            tw_with_quit.browser.quit.assert_not_called()

            # 2. Falls back to twitter.browser.quit() when twitter.quit is absent
            tw_browser_only = types.SimpleNamespace(
                post=Mock(side_effect=RuntimeError("post failed")),
                browser=types.SimpleNamespace(quit=Mock()),
            )
            with patch.object(sys, "argv", ["cron.py", "twitter", "tw-1", "gemma4:e4b"]), patch.object(
                cron,
                "get_accounts",
                return_value=[{"id": "tw-1", "nickname": "n", "firefox_profile": "/p", "topic": "t"}],
            ), patch.object(cron, "Twitter", return_value=tw_browser_only), patch.object(
                cron, "select_model"
            ), patch.object(cron, "get_verbose", return_value=False):
                with self.assertRaises(RuntimeError):
                    cron.main()
            tw_browser_only.browser.quit.assert_called_once()
        finally:
            sys.modules.pop("cron", None)


class MainCliFixesTests(unittest.TestCase):
    def _import_main(self):
        fake_schedule = types.SimpleNamespace(
            every=Mock(),
            run_pending=Mock(),
        )
        fake_prettytable = types.SimpleNamespace(PrettyTable=Mock)
        fake_modules = {
            "schedule": fake_schedule,
            "prettytable": fake_prettytable,
            "art": types.SimpleNamespace(print_banner=lambda: None),
            "classes.Tts": types.SimpleNamespace(TTS=Mock()),
            "classes.Twitter": types.SimpleNamespace(Twitter=Mock()),
            "classes.YouTube": types.SimpleNamespace(YouTube=Mock()),
            "classes.Outreach": types.SimpleNamespace(Outreach=Mock()),
            "classes.AFM": types.SimpleNamespace(AffiliateMarketing=Mock()),
            "news.collector": types.SimpleNamespace(get_top_news=Mock()),
            "post_bridge_integration": types.SimpleNamespace(maybe_crosspost_youtube_short=Mock()),
        }
        sys.modules.pop("main", None)
        with patch.dict(sys.modules, fake_modules):
            import main as main_mod
        return main_mod

    def test_youtube_option_uses_for_api_upload_and_supports_thrice_daily_cron(self) -> None:
        main_mod = self._import_main()
        try:
            account = {
                "id": "yt-uuid-1",
                "nickname": "Chan",
                "firefox_profile": "",
                "niche": "tech",
                "language": "Korean",
            }
            scheduled_times: list[str] = []

            class FakeDay:
                def at(self, time_str: str):
                    scheduled_times.append(time_str)
                    return self

                def do(self, _job):
                    return None

            class FakeEvery:
                day = FakeDay()

            with patch.object(
                main_mod,
                "prompt_numbered_option",
                side_effect=[1, 4, 3, 5],
            ), patch.object(main_mod, "get_accounts", return_value=[account]), patch.object(
                main_mod, "question", return_value="1"
            ), patch.object(main_mod, "rem_temp_files"), patch.object(
                main_mod, "get_active_model", return_value="gemma4:e4b"
            ), patch.object(main_mod, "get_verbose", return_value=False), patch.object(
                main_mod, "info"
            ), patch.object(main_mod, "success"), patch.object(
                main_mod.schedule, "every", return_value=FakeEvery()
            ), patch.object(main_mod, "_ensure_scheduler_running") as ensure_sched, patch.object(
                main_mod, "YouTube"
            ) as yt_cls:
                main_mod.main()

            yt_cls.assert_not_called()
            yt_cls.for_api_upload.assert_called_once_with(
                account_uuid="yt-uuid-1",
                account_nickname="Chan",
                niche="tech",
                language="Korean",
            )
            self.assertEqual(scheduled_times, ["08:00", "12:00", "18:00"])
            ensure_sched.assert_called_once()
        finally:
            sys.modules.pop("main", None)

    def test_scheduler_thread_is_singleton_daemon_and_runs_pending(self) -> None:
        main_mod = self._import_main()
        ran = threading.Event()
        main_mod.schedule.run_pending = Mock(side_effect=lambda: ran.set())
        try:
            t1 = main_mod._ensure_scheduler_running(poll_interval=0.01)
            t2 = main_mod._ensure_scheduler_running(poll_interval=0.01)
            self.assertIs(t1, t2)
            self.assertTrue(t1.daemon)
            self.assertTrue(ran.wait(timeout=1.0))
        finally:
            main_mod._scheduler_stop_event.set()
            if main_mod._scheduler_thread is not None:
                main_mod._scheduler_thread.join(timeout=1.0)
            sys.modules.pop("main", None)

    def test_afm_missing_twitter_account_returns_before_add_product_and_afm_init(self) -> None:
        main_mod = self._import_main()
        try:
            # New product path
            with patch.object(main_mod, "prompt_numbered_option", return_value=3), patch.object(
                main_mod, "get_products", return_value=[]
            ), patch.object(
                main_mod, "question", side_effect=["yes", "https://example.com/item", "missing-tw"]
            ), patch.object(main_mod, "get_accounts", return_value=[]), patch.object(
                main_mod, "add_product"
            ) as add_prod, patch.object(main_mod, "AffiliateMarketing") as afm_cls, patch.object(
                main_mod, "error"
            ) as err_mock, patch.object(main_mod, "info"), patch.object(main_mod, "warning"):
                main_mod.main()

            add_prod.assert_not_called()
            afm_cls.assert_not_called()
            err_mock.assert_called_once()

            # Existing product path
            with patch.object(main_mod, "prompt_numbered_option", return_value=3), patch.object(
                main_mod,
                "get_products",
                return_value=[{"id": "p1", "affiliate_link": "https://example.com/item", "twitter_uuid": "missing-tw"}],
            ), patch.object(main_mod, "question", return_value="1"), patch.object(
                main_mod, "get_accounts", return_value=[]
            ), patch.object(main_mod, "AffiliateMarketing") as afm_cls2, patch.object(
                main_mod, "error"
            ) as err_mock2, patch.object(main_mod, "info"):
                main_mod.main()

            afm_cls2.assert_not_called()
            err_mock2.assert_called_once()
        finally:
            sys.modules.pop("main", None)

    def test_invalid_account_selection_returns_without_recursion(self) -> None:
        main_mod = self._import_main()
        try:
            with patch.object(main_mod, "prompt_numbered_option", return_value=1) as prompt_mock, patch.object(
                main_mod,
                "get_accounts",
                return_value=[{"id": "yt-1", "nickname": "A", "niche": "tech", "language": "ko"}],
            ), patch.object(main_mod, "question", return_value="99"), patch.object(
                main_mod, "info"
            ), patch.object(main_mod, "error") as err_mock:
                main_mod.main()

            prompt_mock.assert_called_once()
            err_mock.assert_called_once()
        finally:
            sys.modules.pop("main", None)


if __name__ == "__main__":
    unittest.main()
