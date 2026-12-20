import importlib
import io
import os
import shlex
import socket
import stat
import subprocess
import sys
import tempfile
import types
import unittest
import urllib.error
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

import requests
from PIL import Image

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


_ensure_optional_stub("srt_equalizer", {"equalize_srt_file": lambda *a, **kw: None})
_ensure_optional_stub("termcolor", {"colored": lambda text, *a, **kw: text})
_ensure_optional_stub("ollama", {"Client": object})
_ensure_optional_stub("yagmail", {"SMTP": object})

import news_pipeline
import utils
from classes import youtube_visuals
from classes.Outreach import Outreach
from news.fetcher import fetch_rss
from news_pipeline import NewsPipeline


def _build_zip_bytes(entries: list[tuple[str, bytes, int | None]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data, external_attr in entries:
            info = zipfile.ZipInfo(name)
            if external_attr is not None:
                info.external_attr = external_attr
            zf.writestr(info, data)
    return buf.getvalue()


class NewsPipelineSecurityTests(unittest.TestCase):
    def _build_pipeline(self, sources: list[str] | None = None) -> NewsPipeline:
        config = {
            "enabled": True,
            "max_article_age_hours": 9999,
            "max_candidates_per_source": 3,
            "max_selected_articles": 3,
            "use_llm_scoring": False,
            "sources": sources or ["theverge"],
            "priority_keywords": ["ai"],
            "scoring_weights": {
                "public_interest": 0.35,
                "realism": 0.30,
                "llm": 0.25,
                "keyword": 0.10,
            },
        }
        pipeline = NewsPipeline(session=Mock(), config=config)
        pipeline.processed_urls = set()
        return pipeline

    def test_get_propagates_ssl_error_without_disabling_verification(self) -> None:
        pipeline = self._build_pipeline()
        pipeline.session.get.side_effect = requests.exceptions.SSLError("bad cert")

        with patch.object(
            requests.packages.urllib3, "disable_warnings"
        ) as mock_disable_warnings:
            with self.assertRaises(requests.exceptions.SSLError):
                pipeline._get("https://example.com/feed.xml")

        pipeline.session.get.assert_called_once_with(
            "https://example.com/feed.xml",
            timeout=20,
            allow_redirects=False,
            stream=True,
        )
        mock_disable_warnings.assert_not_called()

    def test_get_rejects_non_http_or_missing_host_urls(self) -> None:
        pipeline = self._build_pipeline()
        invalid_urls = [
            "file:///etc/passwd",
            "ftp://example.com/feed.xml",
            "javascript:alert(1)",
            "https://",
            "",
            None,
        ]

        for bad_url in invalid_urls:
            with self.subTest(url=bad_url):
                with self.assertRaises(ValueError):
                    pipeline._get(bad_url)  # type: ignore[arg-type]

        pipeline.session.get.assert_not_called()

    def test_collect_ranked_articles_logs_and_skips_ssl_failure_without_retry(self) -> None:
        pipeline = self._build_pipeline(sources=["theverge"])
        pipeline.session.get.side_effect = requests.exceptions.SSLError("expired cert")

        with patch.object(news_pipeline, "warning") as mock_warning, patch.object(
            news_pipeline, "save_latest_news_candidates"
        ) as mock_save:
            articles = pipeline.collect_ranked_articles()

        expected_urls = [
            NewsPipeline.SOURCE_CONFIG["theverge"]["rss"],
            NewsPipeline.SOURCE_CONFIG["theverge"]["homepage"],
        ]
        called_urls = [call.args[0] for call in pipeline.session.get.call_args_list]
        self.assertEqual(articles, [])
        self.assertEqual(called_urls, expected_urls)
        for call in pipeline.session.get.call_args_list:
            self.assertNotIn("verify", call.kwargs)
        self.assertEqual(mock_warning.call_count, len(expected_urls))
        mock_save.assert_called_once_with([])


class RssFetcherSecurityTests(unittest.TestCase):
    def test_fetch_rss_rejects_non_http_and_file_urls_before_urlopen(self) -> None:
        invalid_urls = [
            "file:///etc/passwd",
            "ftp://example.com/rss.xml",
            "data:text/xml,<rss/>",
            "http://",
            "",
            123,
        ]

        with patch("urllib.request.urlopen") as mock_urlopen:
            for bad_url in invalid_urls:
                with self.subTest(url=bad_url):
                    with self.assertRaises(ValueError):
                        fetch_rss(
                            bad_url,  # type: ignore[arg-type]
                            source_id="s",
                            source_name="S",
                            source_tier="tier",
                        )
            mock_urlopen.assert_not_called()

    def test_fetch_rss_allows_http_and_https_urls(self) -> None:
        rss_xml = b"""<?xml version="1.0"?>
        <rss><channel>
          <item>
            <title>Test Title</title>
            <link>https://example.com/post</link>
            <description>Summary</description>
          </item>
        </channel></rss>"""

        for url in ("https://example.com/rss.xml", "http://example.com/rss.xml"):
            mock_response = Mock()
            mock_response.read.return_value = rss_xml
            mock_cm = Mock()
            mock_cm.__enter__ = Mock(return_value=mock_response)
            mock_cm.__exit__ = Mock(return_value=False)

            with self.subTest(url=url):
                with patch("urllib.request.urlopen", return_value=mock_cm) as mock_urlopen, patch(
                    "news.fetcher.time.sleep"
                ):
                    articles = fetch_rss(
                        url,
                        source_id="src",
                        source_name="Source",
                        source_tier="official_primary",
                    )

                self.assertEqual(len(articles), 1)
                self.assertEqual(articles[0]["url"], "https://example.com/post")
                mock_urlopen.assert_called_once()


class SafeZipAndDownloadSecurityTests(unittest.TestCase):
    def test_safe_extract_zip_rejects_malicious_entries_fail_closed(self) -> None:
        symlink_attr = (stat.S_IFLNK | 0o777) << 16
        malicious_entries = [
            ("", b"x", None),
            ("../evil.mp3", b"x", None),
            ("..\\evil.mp3", b"x", None),
            ("sub/../../evil.mp3", b"x", None),
            ("/abs/evil.mp3", b"x", None),
            ("\\abs\\evil.mp3", b"x", None),
            ("C:evil.mp3", b"x", None),
            ("C:\\evil.mp3", b"x", None),
            ("symlink.mp3", b"/etc/passwd", symlink_attr),
        ]

        for entry_name, data, ext_attr in malicious_entries:
            with self.subTest(entry=entry_name):
                with tempfile.TemporaryDirectory() as tmpdir:
                    dest_dir = Path(tmpdir) / "dest"
                    dest_dir.mkdir()
                    raw_zip = _build_zip_bytes(
                        [
                            ("good.mp3", b"valid-audio", None),
                            (entry_name, data, ext_attr),
                        ]
                    )
                    with zipfile.ZipFile(io.BytesIO(raw_zip), "r") as zf:
                        with self.assertRaises(ValueError):
                            utils.safe_extract_zip(zf, dest_dir)

                    # Fail-closed: valid entry before the malicious one must not be written.
                    self.assertEqual(list(dest_dir.rglob("*")), [])

    def test_safe_extract_zip_extracts_valid_entries_and_respects_extension_filter(self) -> None:
        raw_zip = _build_zip_bytes(
            [
                ("pack/", b"", None),
                ("pack/track.mp3", b"mp3data", None),
                ("pack/README.txt", b"readme", None),
            ]
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            dest_dir = Path(tmpdir) / "songs"
            dest_dir.mkdir()
            with zipfile.ZipFile(io.BytesIO(raw_zip), "r") as zf, patch.object(
                utils, "warning"
            ) as mock_warning:
                extracted = utils.safe_extract_zip(
                    zf, dest_dir, allowed_extensions=(".mp3",)
                )

            self.assertEqual(extracted, [(dest_dir / "pack" / "track.mp3").resolve()])
            self.assertEqual((dest_dir / "pack" / "track.mp3").read_bytes(), b"mp3data")
            self.assertFalse((dest_dir / "pack" / "README.txt").exists())
            mock_warning.assert_called_once()

    def test_fetch_songs_rejects_non_http_url_before_requests_get(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.object(utils, "ROOT_DIR", tmpdir), patch.object(
                utils, "get_zip_url", return_value="file:///tmp/songs.zip"
            ), patch.object(utils, "DEFAULT_SONG_ARCHIVE_URLS", []), patch.object(
                utils, "info"
            ), patch.object(utils, "warning") as mock_warning, patch.object(
                utils, "error"
            ) as mock_error, patch("requests.get") as mock_get:
                utils.fetch_songs()

            mock_get.assert_not_called()
            mock_warning.assert_called()
            mock_error.assert_called()

    def test_fetch_songs_rejects_poisoned_zip_and_cleans_up_archive(self) -> None:
        raw_zip = _build_zip_bytes(
            [
                ("good.mp3", b"audio", None),
                ("..\\escape.mp3", b"evil", None),
            ]
        )
        mock_response = Mock()
        mock_response.content = raw_zip
        mock_response.raise_for_status = Mock()

        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.object(utils, "ROOT_DIR", tmpdir), patch.object(
                utils, "get_zip_url", return_value="https://example.com/songs.zip"
            ), patch.object(utils, "DEFAULT_SONG_ARCHIVE_URLS", []), patch.object(
                utils, "info"
            ), patch.object(utils, "warning"), patch.object(
                utils, "error"
            ) as mock_error, patch("requests.get", return_value=mock_response):
                utils.fetch_songs()

            songs_dir = Path(tmpdir) / "Songs"
            self.assertEqual(list(songs_dir.rglob("*")), [])
            self.assertFalse((Path(tmpdir) / "escape.mp3").exists())
            mock_error.assert_called_once()

    def test_fetch_songs_extracts_safe_audio_only(self) -> None:
        raw_zip = _build_zip_bytes(
            [
                ("song.mp3", b"audio-bytes", None),
                ("notes.txt", b"ignore", None),
            ]
        )
        mock_response = Mock()
        mock_response.content = raw_zip
        mock_response.raise_for_status = Mock()

        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.object(utils, "ROOT_DIR", tmpdir), patch.object(
                utils, "get_zip_url", return_value="https://example.com/songs.zip"
            ), patch.object(utils, "DEFAULT_SONG_ARCHIVE_URLS", []), patch.object(
                utils, "info"
            ), patch.object(utils, "warning"), patch.object(
                utils, "success"
            ) as mock_success, patch.object(utils, "error") as mock_error, patch(
                "requests.get", return_value=mock_response
            ):
                utils.fetch_songs()

            songs_dir = Path(tmpdir) / "Songs"
            self.assertEqual((songs_dir / "song.mp3").read_bytes(), b"audio-bytes")
            self.assertFalse((songs_dir / "notes.txt").exists())
            self.assertFalse((songs_dir / "songs.zip").exists())
            mock_success.assert_called_once()
            mock_error.assert_not_called()

    def test_outreach_unzip_file_validates_url_http_status_and_zip_entries(self) -> None:
        outreach = Outreach.__new__(Outreach)

        # 1. Reject non-http(s) URL before making network call
        with patch("classes.Outreach.requests.get") as mock_get:
            with self.assertRaises(ValueError):
                outreach.unzip_file("file:///tmp/scraper.zip")
            mock_get.assert_not_called()

        # 2. Propagate HTTP error from raise_for_status()
        bad_resp = Mock()
        bad_resp.raise_for_status.side_effect = requests.HTTPError("404 Not Found")
        with patch("classes.Outreach.requests.get", return_value=bad_resp):
            with self.assertRaises(requests.HTTPError):
                outreach.unzip_file("https://example.com/scraper.zip")
        bad_resp.raise_for_status.assert_called_once()

        # 3. Reject traversal/drive/absolute/symlink entries and extract valid archive
        symlink_attr = (stat.S_IFLNK | 0o777) << 16
        for bad_entry, ext_attr in (
            ("../evil", None),
            ("..\\evil", None),
            ("/abs/evil", None),
            ("\\abs\\evil", None),
            ("C:evil", None),
            ("link", symlink_attr),
        ):
            with self.subTest(bad_entry=bad_entry):
                malicious_resp = Mock()
                malicious_resp.content = _build_zip_bytes(
                    [("google-maps-scraper-1/go.mod", b"module test\n", None), (bad_entry, b"x", ext_attr)]
                )
                malicious_resp.raise_for_status = Mock()

                with tempfile.TemporaryDirectory() as tmpdir:
                    prev_cwd = os.getcwd()
                    os.chdir(tmpdir)
                    try:
                        with patch("classes.Outreach.requests.get", return_value=malicious_resp):
                            with self.assertRaises(ValueError):
                                outreach.unzip_file("https://example.com/scraper.zip")
                        self.assertEqual(list(Path(tmpdir).rglob("*")), [])
                    finally:
                        os.chdir(prev_cwd)

        valid_resp = Mock()
        valid_resp.content = _build_zip_bytes(
            [("google-maps-scraper-1/go.mod", b"module scraper\n", None)]
        )
        valid_resp.raise_for_status = Mock()
        with tempfile.TemporaryDirectory() as tmpdir:
            prev_cwd = os.getcwd()
            os.chdir(tmpdir)
            try:
                with patch("classes.Outreach.requests.get", return_value=valid_resp):
                    outreach.unzip_file("https://example.com/scraper.zip")
                self.assertEqual(
                    (Path(tmpdir) / "google-maps-scraper-1" / "go.mod").read_text(encoding="utf-8"),
                    "module scraper\n",
                )
            finally:
                os.chdir(prev_cwd)


class OutreachScraperArgvTests(unittest.TestCase):
    def test_run_scraper_passes_list_and_tuple_directly_without_shlex_split(self) -> None:
        outreach = Outreach.__new__(Outreach)
        weird_output = r'C:\tmp\my "quoted" path\out & results.csv'
        completed = subprocess.CompletedProcess(args=[], returncode=0)

        with patch("classes.Outreach.info"), patch(
            "classes.Outreach.shlex.split",
            side_effect=AssertionError("shlex.split should not be called for sequence args"),
        ), patch("classes.Outreach.subprocess.run", return_value=completed) as mock_run:
            outreach.run_scraper_with_args_for_30_seconds(
                ["-input", "niche.txt", "-results", weird_output], timeout=45
            )
            outreach.run_scraper_with_args_for_30_seconds(
                ("-input", "niche.txt", "-results", weird_output), timeout=45
            )

        self.assertEqual(mock_run.call_count, 2)
        for call in mock_run.call_args_list:
            cmd = call.args[0]
            self.assertEqual(cmd[1:], ["-input", "niche.txt", "-results", weird_output])
            self.assertEqual(call.kwargs["timeout"], 45.0)

    def test_run_scraper_preserves_shlex_split_for_string_args(self) -> None:
        outreach = Outreach.__new__(Outreach)
        completed = subprocess.CompletedProcess(args=[], returncode=0)

        with patch("classes.Outreach.info"), patch(
            "classes.Outreach.shlex.split", wraps=shlex.split
        ) as mock_split, patch(
            "classes.Outreach.subprocess.run", return_value=completed
        ) as mock_run:
            outreach.run_scraper_with_args_for_30_seconds(
                '-input niche.txt -results "out dir/results.csv"', timeout=30
            )

        mock_split.assert_called_once()
        cmd = mock_run.call_args.args[0]
        self.assertEqual(cmd[1:], ["-input", "niche.txt", "-results", "out dir/results.csv"])

    def test_outreach_start_passes_output_path_with_spaces_and_quotes_as_fixed_argv(self) -> None:
        outreach = Outreach.__new__(Outreach)
        outreach.niche = "coffee shops"
        outreach.email_creds = {}
        completed = subprocess.CompletedProcess(args=[], returncode=0)

        with tempfile.TemporaryDirectory() as tmpdir:
            tricky_output = str(Path(tmpdir) / 'sub "dir" \'quoted\'' / "results.csv")
            prev_cwd = os.getcwd()
            os.chdir(tmpdir)
            try:
                with patch.object(outreach, "is_go_installed", return_value=True), patch.object(
                    outreach, "unzip_file"
                ), patch.object(outreach, "build_scraper"), patch(
                    "classes.Outreach.get_google_maps_scraper_zip_url",
                    return_value="https://example.com/scraper.zip",
                ), patch(
                    "classes.Outreach.get_results_cache_path", return_value=tricky_output
                ), patch(
                    "classes.Outreach.get_outreach_message_subject", return_value="Hello"
                ), patch(
                    "classes.Outreach.get_outreach_message_body_file", return_value="body.txt"
                ), patch(
                    "classes.Outreach.get_scraper_timeout", return_value=120
                ), patch(
                    "classes.Outreach.info"
                ), patch(
                    "classes.Outreach.error"
                ), patch(
                    "classes.Outreach.shlex.split",
                    side_effect=AssertionError("Outreach.start must pass fixed argv list"),
                ), patch(
                    "classes.Outreach.subprocess.run", return_value=completed
                ) as mock_run:
                    outreach.start()
            finally:
                os.chdir(prev_cwd)

        mock_run.assert_called_once()
        cmd = mock_run.call_args.args[0]
        self.assertEqual(cmd[1:], ["-input", "niche.txt", "-results", tricky_output])
        self.assertEqual(mock_run.call_args.kwargs["timeout"], 120.0)


def _png_bytes(width: int = 600, height: int = 400) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color=(25, 90, 160)).save(buf, format="PNG")
    return buf.getvalue()


def _public_addrinfo(*_args, **_kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]


def _private_addrinfo(ip_str: str):
    family = socket.AF_INET6 if ":" in ip_str else socket.AF_INET
    def _resolver(*_args, **_kwargs):
        return [(family, socket.SOCK_STREAM, 6, "", (ip_str, 443))]
    return _resolver


class HermesImageBoundarySecurityTests(unittest.TestCase):
    def _save_png(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (1080, 1920), color=(15, 35, 65)).save(path, format="PNG")
        return path

    def test_generate_hermes_cli_image_rejects_outside_paths_traversal_and_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            root_dir = base / "repo"
            mp_dir = root_dir / ".mp"
            mp_dir.mkdir(parents=True)
            allowed_tmp = base / "allowed_tmp"
            allowed_tmp.mkdir()
            outside_file = self._save_png(base / "outside" / "secret.png")

            evil_outputs = [
                str(outside_file),
                ".mp/../../outside/secret.png",
                "../outside/secret.png",
            ]
            for output_line in evil_outputs:
                with self.subTest(output_line=output_line):
                    images: list[str] = []
                    completed = subprocess.CompletedProcess(
                        args=[], returncode=0, stdout=f"{output_line}\n", stderr=""
                    )
                    with patch.object(youtube_visuals, "ROOT_DIR", str(root_dir)), patch(
                        "classes.youtube_visuals.tempfile.gettempdir",
                        return_value=str(allowed_tmp),
                    ), patch.dict(
                        os.environ,
                        {"HERMES_ENABLE_CLI_IMAGE_GENERATION": "1"},
                        clear=False,
                    ), patch(
                        "classes.youtube_visuals.subprocess.run",
                        return_value=completed,
                    ), patch("classes.youtube_visuals.warning") as mock_warn:
                        result = youtube_visuals.generate_hermes_cli_image("프롬프트", images)

                    self.assertIsNone(result)
                    self.assertEqual(images, [])
                    mock_warn.assert_called()

            # Symlink inside allowed dir must be rejected (both mocked and OS symlink if supported)
            in_mp = self._save_png(mp_dir / "link_in_mp.png")
            sub_in_mp = self._save_png(mp_dir / "subdir" / "nested.png")
            orig_is_symlink = Path.is_symlink

            def fake_is_symlink(self_path: Path) -> bool:
                if self_path.name in {"link_in_mp.png", "subdir"}:
                    return True
                return orig_is_symlink(self_path)

            for symlink_candidate in (str(in_mp), str(sub_in_mp)):
                with self.subTest(symlink_candidate=symlink_candidate):
                    images = []
                    completed = subprocess.CompletedProcess(
                        args=[], returncode=0, stdout=f"{symlink_candidate}\n", stderr=""
                    )
                    with patch.object(youtube_visuals, "ROOT_DIR", str(root_dir)), patch(
                        "classes.youtube_visuals.tempfile.gettempdir",
                        return_value=str(allowed_tmp),
                    ), patch.dict(
                        os.environ,
                        {"HERMES_ENABLE_CLI_IMAGE_GENERATION": "1"},
                        clear=False,
                    ), patch(
                        "classes.youtube_visuals.subprocess.run",
                        return_value=completed,
                    ), patch.object(
                        Path, "is_symlink", autospec=True, side_effect=fake_is_symlink
                    ), patch("classes.youtube_visuals.warning"):
                        result = youtube_visuals.generate_hermes_cli_image("프롬프트", images)
                    self.assertIsNone(result)
                    self.assertEqual(images, [])

            # Attempt a real OS symlink if permitted by platform/privileges
            real_symlink = mp_dir / "real_symlink.png"
            try:
                os.symlink(outside_file, real_symlink)
            except (OSError, NotImplementedError):
                real_symlink = None
            if real_symlink is not None:
                images = []
                completed = subprocess.CompletedProcess(
                    args=[], returncode=0, stdout=f"{real_symlink}\n", stderr=""
                )
                with patch.object(youtube_visuals, "ROOT_DIR", str(root_dir)), patch(
                    "classes.youtube_visuals.tempfile.gettempdir",
                    return_value=str(allowed_tmp),
                ), patch.dict(
                    os.environ,
                    {"HERMES_ENABLE_CLI_IMAGE_GENERATION": "1"},
                    clear=False,
                ), patch(
                    "classes.youtube_visuals.subprocess.run",
                    return_value=completed,
                ), patch("classes.youtube_visuals.warning"):
                    result = youtube_visuals.generate_hermes_cli_image("프롬프트", images)
                self.assertIsNone(result)
                self.assertEqual(images, [])

    def test_generate_hermes_cli_image_allows_configured_allowed_roots(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            root_dir = base / "repo"
            mp_img = self._save_png(root_dir / ".mp" / "from_mp.png")
            queue_dir = base / "queue_dir"
            queue_img = self._save_png(queue_dir / "from_queue.png")
            allowed_tmp = base / "allowed_tmp"
            tmp_img = self._save_png(allowed_tmp / "from_tmp.png")
            extra_dir = base / "extra_allowed"
            extra_img = self._save_png(extra_dir / "from_extra.png")

            for label, target in (
                ("mp", mp_img),
                ("queue", queue_img),
                ("tmp", tmp_img),
                ("extra", extra_img),
            ):
                with self.subTest(label=label):
                    images: list[str] = []
                    completed = subprocess.CompletedProcess(
                        args=[], returncode=0, stdout=f"{target}\n", stderr=""
                    )
                    with patch.object(youtube_visuals, "ROOT_DIR", str(root_dir)), patch(
                        "classes.youtube_visuals.tempfile.gettempdir",
                        return_value=str(allowed_tmp),
                    ), patch.dict(
                        os.environ,
                        {
                            "HERMES_ENABLE_CLI_IMAGE_GENERATION": "1",
                            "HERMES_IMAGE_QUEUE_DIR": str(queue_dir),
                            "HERMES_ALLOWED_IMAGE_DIRS": str(extra_dir),
                        },
                        clear=False,
                    ), patch(
                        "classes.youtube_visuals.subprocess.run",
                        return_value=completed,
                    ):
                        result = youtube_visuals.generate_hermes_cli_image("프롬프트", images)
                    self.assertIsNotNone(result)
                    self.assertEqual(len(images), 1)
                    self.assertTrue(Path(result).resolve().is_relative_to((root_dir / ".mp").resolve()))

    def test_consume_hermes_queued_image_rejects_symlinks_and_escaping_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            root_dir = base / "repo"
            queue_dir = base / "queue"
            queue_dir.mkdir(parents=True)
            outside_target = self._save_png(base / "outside_secret.png")
            symlink_candidate = self._save_png(queue_dir / "01_symlink.png")
            escaping_candidate = self._save_png(queue_dir / "02_escape.png")
            valid_candidate = self._save_png(queue_dir / "03_valid.png")

            orig_is_symlink = Path.is_symlink
            orig_resolve = Path.resolve

            def fake_is_symlink(self_path: Path) -> bool:
                if self_path.name == "01_symlink.png":
                    return True
                return orig_is_symlink(self_path)

            def fake_resolve(self_path: Path, strict: bool = False) -> Path:
                if self_path.name == "02_escape.png":
                    return outside_target
                return orig_resolve(self_path, strict=strict)

            images: list[str] = []
            with patch.object(youtube_visuals, "ROOT_DIR", str(root_dir)), patch.dict(
                os.environ,
                {"HERMES_IMAGE_QUEUE_DIR": str(queue_dir)},
                clear=False,
            ), patch.object(
                Path, "is_symlink", autospec=True, side_effect=fake_is_symlink
            ), patch.object(
                Path, "resolve", autospec=True, side_effect=fake_resolve
            ), patch("classes.youtube_visuals.warning") as mock_warn:
                selected = youtube_visuals.consume_hermes_queued_image(images)

            self.assertIsNotNone(selected)
            self.assertEqual(len(images), 1)
            self.assertTrue(symlink_candidate.exists(), "Symlink entry must not be moved or unlinked")
            self.assertTrue(escaping_candidate.exists(), "Escaping entry must not be moved or unlinked")
            self.assertTrue(outside_target.exists())
            self.assertFalse(valid_candidate.exists())
            self.assertGreaterEqual(mock_warn.call_count, 2)


class ZipBombSecurityTests(unittest.TestCase):
    def test_safe_extract_zip_rejects_excessive_entry_count(self) -> None:
        raw_zip = _build_zip_bytes([(f"track_{i}.mp3", b"a", None) for i in range(6)])
        with tempfile.TemporaryDirectory() as tmpdir:
            dest_dir = Path(tmpdir) / "songs"
            dest_dir.mkdir()
            with zipfile.ZipFile(io.BytesIO(raw_zip), "r") as zf:
                with self.assertRaises(ValueError):
                    utils.safe_extract_zip(zf, dest_dir, max_entries=5)
            self.assertEqual(list(dest_dir.rglob("*")), [])

    def test_safe_extract_zip_rejects_member_and_total_zip_bombs_and_cleans_partial_files(self) -> None:
        # 1. Single member exceeding max_member_bytes via header pre-check
        raw_zip = _build_zip_bytes([("first.mp3", b"ok", None), ("huge.mp3", b"X" * 2048, None)])
        with tempfile.TemporaryDirectory() as tmpdir:
            dest_dir = Path(tmpdir) / "songs"
            dest_dir.mkdir()
            with zipfile.ZipFile(io.BytesIO(raw_zip), "r") as zf:
                with self.assertRaises(ValueError):
                    utils.safe_extract_zip(zf, dest_dir, max_member_bytes=1024)
            self.assertEqual(list(dest_dir.rglob("*")), [])

        # 2. Cumulative size across members exceeding max_total_bytes cleans up extracted files
        multi_zip = _build_zip_bytes([("a.mp3", b"A" * 600, None), ("b.mp3", b"B" * 600, None)])
        with tempfile.TemporaryDirectory() as tmpdir:
            dest_dir = Path(tmpdir) / "songs"
            dest_dir.mkdir()
            with zipfile.ZipFile(io.BytesIO(multi_zip), "r") as zf:
                with self.assertRaises(ValueError):
                    utils.safe_extract_zip(
                        zf,
                        dest_dir,
                        max_member_bytes=1024,
                        max_total_bytes=1000,
                    )
            self.assertEqual(list(dest_dir.rglob("*")), [])

        # 3. Spoofed ZipInfo.file_size overflowing during chunked stream closes & unlinks partial file
        spoofed_info = zipfile.ZipInfo("spoofed.mp3")
        spoofed_info.file_size = 10

        class SpoofedZipFile:
            def infolist(self):
                return [spoofed_info]

            def open(self, _info, _mode="r"):
                return io.BytesIO(b"Z" * 2048)

        with tempfile.TemporaryDirectory() as tmpdir:
            dest_dir = Path(tmpdir) / "songs"
            dest_dir.mkdir()
            with self.assertRaises(ValueError):
                utils.safe_extract_zip(
                    SpoofedZipFile(),  # type: ignore[arg-type]
                    dest_dir,
                    max_member_bytes=512,
                )
            self.assertEqual(list(dest_dir.rglob("*")), [])


class OutboundSsrfRedirectAndSizeTests(unittest.TestCase):
    SSRF_URLS = [
        "http://127.0.0.1/secret",
        "http://[::1]/secret",
        "http://10.0.0.1/internal",
        "http://172.16.0.1/internal",
        "http://192.168.1.1/admin",
        "http://169.254.169.254/latest/meta-data/",
        "http://[fd00:ec2::254]/latest/meta-data/",
        "http://[::ffff:127.0.0.1]/secret",
        "http://[::ffff:169.254.169.254]/latest/meta-data/",
        "http://localhost/admin",
        "http://localhost./admin",
        "http://sub.localhost/admin",
        "http://printer.local/status",
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://user:pass@93.184.216.34/",
        "http://2130706433/",
        "https://93.184.216.34/\r\nX-Injected: 1",
    ]

    def test_validate_public_http_url_blocks_ssrf_targets_and_allows_public_ips(self) -> None:
        for bad_url in self.SSRF_URLS:
            with self.subTest(bad_url=bad_url):
                with self.assertRaises(ValueError):
                    utils.validate_public_http_url(bad_url)

        with patch("utils.socket.getaddrinfo", side_effect=_private_addrinfo("10.20.30.40")):
            with self.assertRaises(ValueError):
                utils.validate_public_http_url("https://rebind.example.com/feed.xml")

        with patch("utils.socket.getaddrinfo", side_effect=socket.gaierror("offline")):
            with self.assertRaises(ValueError):
                utils.validate_public_http_url("https://unresolvable.example.com/")

        with patch("utils.socket.getaddrinfo", side_effect=_public_addrinfo):
            self.assertEqual(
                utils.validate_public_http_url("https://example.com/feed.xml"),
                "https://example.com/feed.xml",
            )
        self.assertEqual(
            utils.validate_public_http_url("https://93.184.216.34/feed.xml"),
            "https://93.184.216.34/feed.xml",
        )

    def test_download_image_blocks_ssrf_dns_redirects_and_oversized_responses(self) -> None:
        with patch("requests.get") as mock_get:
            for bad_url in self.SSRF_URLS:
                with self.subTest(bad_url=bad_url):
                    with self.assertRaises(ValueError):
                        youtube_visuals.download_image(bad_url, [])
            mock_get.assert_not_called()

        with patch("utils.socket.getaddrinfo", side_effect=_private_addrinfo("192.168.1.10")), patch(
            "requests.get"
        ) as mock_get:
            with self.assertRaises(ValueError):
                youtube_visuals.download_image("https://evil.example/img.png", [])
            mock_get.assert_not_called()

        redirect_resp = Mock(
            status_code=302,
            headers={"Location": "http://169.254.169.254/latest/meta-data/"},
        )
        with patch("utils.socket.getaddrinfo", side_effect=_public_addrinfo), patch(
            "requests.get", return_value=redirect_resp
        ) as mock_get:
            with self.assertRaises(ValueError):
                youtube_visuals.download_image("https://example.com/img.png", [])
            self.assertEqual(mock_get.call_count, 1)

        oversized_header_resp = Mock(
            status_code=200,
            headers={"Content-Length": str(utils.DEFAULT_MAX_HTTP_BYTES + 1)},
        )
        with patch("utils.socket.getaddrinfo", side_effect=_public_addrinfo), patch(
            "requests.get", return_value=oversized_header_resp
        ):
            with self.assertRaises(ValueError):
                youtube_visuals.download_image("https://example.com/huge.png", [])

        # Real requests.Response streaming enforcement without Content-Length header
        real_oversized_resp = requests.Response()
        real_oversized_resp.status_code = 200
        real_oversized_resp.raw = io.BytesIO(b"A" * (1024 * 64 + 1))
        real_oversized_resp._content = False
        with patch("utils.socket.getaddrinfo", side_effect=_public_addrinfo), patch(
            "requests.get", return_value=real_oversized_resp
        ), patch.object(youtube_visuals, "DEFAULT_MAX_HTTP_BYTES", 1024):
            with self.assertRaises(ValueError):
                youtube_visuals.download_image("https://example.com/stream.png", [])

        # Safe redirect + bounded real requests.Response succeeds and populates .content
        redir_ok = Mock(status_code=302, headers={"Location": "/cdn/lead.png"})
        real_ok_resp = requests.Response()
        real_ok_resp.status_code = 200
        real_ok_resp.raw = io.BytesIO(_png_bytes(600, 400))
        real_ok_resp._content = False
        with tempfile.TemporaryDirectory() as tmpdir:
            images: list[str] = []
            with patch.object(youtube_visuals, "ROOT_DIR", tmpdir), patch(
                "utils.socket.getaddrinfo", side_effect=_public_addrinfo
            ), patch("requests.get", side_effect=[redir_ok, real_ok_resp]):
                saved = youtube_visuals.download_image("https://example.com/start.png", images)
            self.assertIsNotNone(saved)
            self.assertTrue(Path(saved).exists())

    def test_outreach_methods_block_ssrf_redirects_and_oversized_responses(self) -> None:
        outreach = Outreach.__new__(Outreach)

        # unzip_file blocks SSRF literals, private DNS, and 302 redirects
        with patch("classes.Outreach.requests.get") as mock_get:
            for bad_url in ("http://127.0.0.1/s.zip", "http://[::ffff:127.0.0.1]/s.zip"):
                with self.assertRaises(ValueError):
                    outreach.unzip_file(bad_url)
            mock_get.assert_not_called()

        redir_resp = Mock(status_code=302, headers={"Location": "http://10.0.0.1/s.zip"})
        with patch("utils.socket.getaddrinfo", side_effect=_public_addrinfo), patch(
            "classes.Outreach.requests.get", return_value=redir_resp
        ):
            with self.assertRaises(ValueError):
                outreach.unzip_file("https://example.com/s.zip")

        # set_email_for_website blocks private DNS and oversized streamed body
        with patch("utils.socket.getaddrinfo", side_effect=_private_addrinfo("fd00:ec2::254")), patch(
            "classes.Outreach.requests.get"
        ) as mock_get:
            with self.assertRaises(ValueError):
                outreach.set_email_for_website(1, "https://internal.example", "out.csv")
            mock_get.assert_not_called()

        oversized_resp = Mock(status_code=200, headers={})
        oversized_resp.iter_content.return_value = [b"a" * (utils.DEFAULT_MAX_HTTP_BYTES + 1)]
        with patch("utils.socket.getaddrinfo", side_effect=_public_addrinfo), patch(
            "classes.Outreach.requests.get", return_value=oversized_resp
        ):
            with self.assertRaises(ValueError):
                outreach.set_email_for_website(1, "https://example.com", "out.csv")

        # Outreach.start skips scraped SSRF URLs from CSV without issuing requests.get or sending email
        with tempfile.TemporaryDirectory() as tmpdir:
            csv_path = Path(tmpdir) / "results.csv"
            csv_path.write_text(
                "name,website,email\n"
                "Metadata,http://169.254.169.254/latest/meta-data/,x@example.com\n"
                "Loopback,http://[::ffff:127.0.0.1]/admin,y@example.com\n",
                encoding="utf-8",
            )
            fake_smtp_instance = Mock()
            prev_cwd = os.getcwd()
            os.chdir(tmpdir)
            try:
                with patch.object(outreach, "is_go_installed", return_value=True), patch.object(
                    outreach, "unzip_file"
                ), patch.object(outreach, "build_scraper"), patch.object(
                    outreach, "run_scraper_with_args_for_30_seconds"
                ), patch(
                    "classes.Outreach.get_google_maps_scraper_zip_url",
                    return_value="https://example.com/scraper.zip",
                ), patch(
                    "classes.Outreach.get_results_cache_path", return_value=str(csv_path)
                ), patch(
                    "classes.Outreach.get_outreach_message_subject", return_value="Hi"
                ), patch(
                    "classes.Outreach.get_outreach_message_body_file", return_value="body.txt"
                ), patch(
                    "classes.Outreach.get_scraper_timeout", return_value=60
                ), patch("classes.Outreach.time.sleep"), patch(
                    "classes.Outreach.yagmail.SMTP", return_value=fake_smtp_instance
                ), patch(
                    "classes.Outreach.requests.get"
                ) as mock_get, patch("classes.Outreach.error") as mock_error:
                    outreach.niche = "test"
                    outreach.email_creds = {
                        "username": "u",
                        "password": "p",
                        "smtp_server": "smtp.example.com",
                        "smtp_port": 587,
                    }
                    outreach.start()
            finally:
                os.chdir(prev_cwd)

            mock_get.assert_not_called()
            fake_smtp_instance.send.assert_not_called()
            self.assertEqual(mock_error.call_count, 2)

    def test_fetch_songs_blocks_ssrf_redirects_and_oversized_responses(self) -> None:
        for bad_url in (
            "http://127.0.0.1/songs.zip",
            "http://169.254.169.254/songs.zip",
            "http://[::ffff:127.0.0.1]/songs.zip",
        ):
            with self.subTest(bad_url=bad_url), tempfile.TemporaryDirectory() as tmpdir:
                with patch.object(utils, "ROOT_DIR", tmpdir), patch.object(
                    utils, "get_zip_url", return_value=bad_url
                ), patch.object(utils, "DEFAULT_SONG_ARCHIVE_URLS", []), patch.object(
                    utils, "info"
                ), patch.object(utils, "warning"), patch.object(
                    utils, "error"
                ) as mock_error, patch("requests.get") as mock_get:
                    utils.fetch_songs()
                mock_get.assert_not_called()
                mock_error.assert_called_once()

        redirect_resp = Mock(
            status_code=302,
            headers={"Location": "http://169.254.169.254/latest/meta-data/"},
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.object(utils, "ROOT_DIR", tmpdir), patch.object(
                utils, "get_zip_url", return_value="https://example.com/songs.zip"
            ), patch.object(utils, "DEFAULT_SONG_ARCHIVE_URLS", []), patch.object(
                utils, "info"
            ), patch.object(utils, "warning"), patch.object(
                utils, "error"
            ) as mock_error, patch(
                "utils.socket.getaddrinfo", side_effect=_public_addrinfo
            ), patch("requests.get", return_value=redirect_resp) as mock_get:
                utils.fetch_songs()
            self.assertEqual(mock_get.call_count, 1)
            mock_error.assert_called_once()

    def test_fetch_rss_blocks_ssrf_dns_redirects_and_oversized_responses(self) -> None:
        with patch("urllib.request.urlopen") as mock_urlopen:
            for bad_url in self.SSRF_URLS:
                with self.subTest(bad_url=bad_url):
                    with self.assertRaises(ValueError):
                        fetch_rss(
                            bad_url,
                            source_id="s",
                            source_name="S",
                            source_tier="tier",
                        )
            mock_urlopen.assert_not_called()

        with patch("utils.socket.getaddrinfo", side_effect=_private_addrinfo("10.0.0.2")), patch(
            "urllib.request.urlopen"
        ) as mock_urlopen:
            with self.assertRaises(ValueError):
                fetch_rss(
                    "https://rebind.example/rss.xml",
                    source_id="s",
                    source_name="S",
                    source_tier="tier",
                )
            mock_urlopen.assert_not_called()

        # Redirect via HTTPError 302 to metadata endpoint is blocked
        http_302 = urllib.error.HTTPError(
            "https://example.com/rss.xml",
            302,
            "Found",
            {"Location": "http://169.254.169.254/latest/meta-data/"},  # type: ignore[arg-type]
            io.BytesIO(b""),
        )
        with patch("utils.socket.getaddrinfo", side_effect=_public_addrinfo), patch(
            "urllib.request.urlopen", side_effect=http_302
        ):
            with self.assertRaises(ValueError):
                fetch_rss(
                    "https://example.com/rss.xml",
                    source_id="s",
                    source_name="S",
                    source_tier="tier",
                )

        # Oversized RSS payload exceeding max_bytes raises ValueError
        oversized_stream = io.BytesIO(b"<rss>" + b"A" * 2048 + b"</rss>")
        mock_cm = Mock()
        mock_cm.__enter__ = Mock(return_value=oversized_stream)
        mock_cm.__exit__ = Mock(return_value=False)
        with patch("utils.socket.getaddrinfo", side_effect=_public_addrinfo), patch(
            "urllib.request.urlopen", return_value=mock_cm
        ):
            with self.assertRaises(ValueError):
                fetch_rss(
                    "https://example.com/rss.xml",
                    source_id="s",
                    source_name="S",
                    source_tier="tier",
                    max_bytes=512,
                )

    def test_news_pipeline_get_blocks_ssrf_dns_redirects_and_oversized_responses(self) -> None:
        pipeline = NewsPipelineSecurityTests._build_pipeline(NewsPipelineSecurityTests())

        for bad_url in self.SSRF_URLS:
            with self.subTest(bad_url=bad_url):
                with self.assertRaises(ValueError):
                    pipeline._get(bad_url)
        pipeline.session.get.assert_not_called()

        with patch("utils.socket.getaddrinfo", side_effect=_private_addrinfo("127.0.0.1")):
            with self.assertRaises(ValueError):
                pipeline._get("https://evil.example/feed.xml")
        pipeline.session.get.assert_not_called()

        # 302 redirect to metadata endpoint must be rejected
        pipeline.session.get.return_value = Mock(
            status_code=302,
            headers={"Location": "http://[fd00:ec2::254]/latest/meta-data/"},
        )
        with patch("utils.socket.getaddrinfo", side_effect=_public_addrinfo):
            with self.assertRaises(ValueError):
                pipeline._get("https://example.com/feed.xml")

        # Redirect loop (>5 hops) must fail closed
        pipeline.session.get.return_value = Mock(
            status_code=302,
            headers={"Location": "https://example.com/loop"},
        )
        with patch("utils.socket.getaddrinfo", side_effect=_public_addrinfo):
            with self.assertRaises(ValueError):
                pipeline._get("https://example.com/start")
        self.assertEqual(pipeline.session.get.call_count, utils.DEFAULT_MAX_REDIRECTS + 2)

        # Oversized body must raise ValueError
        oversized_resp = Mock(status_code=200, headers={}, content=b"X" * 4096)
        pipeline.session.get.return_value = oversized_resp
        with patch("utils.socket.getaddrinfo", side_effect=_public_addrinfo):
            with self.assertRaises(ValueError):
                pipeline._get("https://example.com/huge.xml", max_bytes=1024)


if __name__ == "__main__":
    unittest.main()
