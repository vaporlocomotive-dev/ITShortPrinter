from __future__ import annotations

import importlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests
from PIL import Image

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


def _ensure_stub(module_name: str, attrs: dict | None = None) -> None:
    try:
        mod = importlib.import_module(module_name)
    except ModuleNotFoundError:
        stub = types.ModuleType(module_name)
        stub.__path__ = []
        for key, value in (attrs or {}).items():
            setattr(stub, key, value)
        sys.modules.setdefault(module_name, stub)
        mod = sys.modules[module_name]
    if "." in module_name:
        parent_name, child_name = module_name.rsplit(".", 1)
        parent = sys.modules.get(parent_name)
        if parent is not None and not hasattr(parent, child_name):
            setattr(parent, child_name, mod)


_ensure_stub("schedule", {"every": Mock(), "run_pending": Mock()})
_ensure_stub("art", {"text2art": lambda *a, **kw: ""})
_ensure_stub("prettytable", {"PrettyTable": Mock})
_ensure_stub("termcolor", {"colored": lambda text, *a, **kw: text})
_ensure_stub("yagmail", {"SMTP": Mock})
_ensure_stub("ollama", {"Client": lambda *a, **kw: SimpleNamespace()})
_ensure_stub("srt_equalizer", {"equalize_srt_file": lambda *a, **kw: None})
_ensure_stub("selenium_firefox", {})
_ensure_stub("webdriver_manager", {})
_ensure_stub("webdriver_manager.firefox", {"GeckoDriverManager": Mock})


class _FakeActionChains:
    def __init__(self, *_args, **_kwargs):
        pass

    def move_to_element(self, _element):
        return self

    def perform(self):
        return None


class _FakeKeys:
    CONTROL = "CONTROL"
    BACKSPACE = "BACKSPACE"
    ESCAPE = "ESCAPE"


class _FakeBy:
    CSS_SELECTOR = "css selector"
    ID = "id"
    NAME = "name"
    TAG_NAME = "tag name"
    XPATH = "xpath"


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


_ensure_stub("selenium", {})
_ensure_stub("selenium.webdriver", {"Firefox": Mock})
_ensure_stub("selenium.webdriver.common", {})
_ensure_stub("selenium.webdriver.common.action_chains", {"ActionChains": _FakeActionChains})
_ensure_stub("selenium.webdriver.common.by", {"By": _FakeBy})
_ensure_stub("selenium.webdriver.common.keys", {"Keys": _FakeKeys})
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


def _public_addrinfo(*_args, **_kwargs):
    return [(utils.socket.AF_INET, utils.socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]


import cache
import config
import gemini_image
import llm_provider
import main as main_mod
import post_bridge_integration
import utils
from classes import AFM, Outreach as outreach_mod, PostBridge as pb_mod, Twitter as twitter_mod
from classes import YouTube as yt_mod, youtube_subtitles, youtube_visuals
from youtube_api import auth as yt_auth, feedback as yt_feedback, performance as yt_perf


class Round6UtilsTests(unittest.TestCase):
    def test_rem_temp_files_ignores_file_not_found_and_permission_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            mp_dir = Path(tmpdir) / ".mp"
            mp_dir.mkdir()
            (mp_dir / "gone.png").write_bytes(b"1")
            (mp_dir / "locked.mp4").write_bytes(b"2")
            (mp_dir / "removable.wav").write_bytes(b"3")

            orig_remove = os.remove

            def fake_remove(path: str) -> None:
                name = os.path.basename(path)
                if name == "gone.png":
                    raise FileNotFoundError("vanished")
                if name == "locked.mp4":
                    raise PermissionError("busy")
                orig_remove(path)

            with patch.object(utils, "ROOT_DIR", tmpdir), patch(
                "utils.os.remove", side_effect=fake_remove
            ):
                utils.rem_temp_files()

            self.assertFalse((mp_dir / "removable.wav").exists())
            self.assertTrue((mp_dir / "locked.mp4").exists())

    def test_safe_http_request_passes_strip_sensitive_to_session_builders(self) -> None:
        ok_resp = Mock(status_code=200, headers={}, content=b"ok", text="ok")
        ok_resp.iter_content = Mock(return_value=[b"ok"])

        captured_sessions: list[requests.Session] = []

        real_pinned = utils._build_pinned_requests_session

        def spy_pinned(*args, **kwargs):
            sess, adapter = real_pinned(*args, **kwargs)
            captured_sessions.append(sess)
            sess.request = Mock(return_value=ok_resp)
            return sess, adapter

        with requests.Session() as fake_session:
            fake_session.headers["Authorization"] = "Bearer secret"
            fake_session.headers["X-API-Key"] = "api-secret"
            fake_session.headers["X-Auth-Token"] = "custom-secret"
            fake_session.params = {"api_key": "query-secret"}
            fake_session.hooks = {"response": [lambda r, *a, **kw: r]}
            fake_session.cookies.set("session_id", "cookie-secret")
            fake_session.auth = ("user", "pass")

            with patch("utils.socket.getaddrinfo", side_effect=_public_addrinfo), patch(
                "utils._build_pinned_requests_session", side_effect=spy_pinned
            ) as pinned_mock:
                utils.safe_http_request(
                    "PUT",
                    "https://storage.example.com/upload",
                    session=fake_session,
                    headers={"Content-Type": "video/mp4"},
                    strip_sensitive=True,
                )

        pinned_mock.assert_called_once()
        self.assertTrue(pinned_mock.call_args.kwargs["strip_sensitive"])
        stripped = captured_sessions[0]
        self.assertNotIn("Authorization", stripped.headers)
        self.assertNotIn("X-API-Key", stripped.headers)
        self.assertNotIn("X-Auth-Token", stripped.headers)
        self.assertEqual(dict(stripped.params), {})
        self.assertEqual(stripped.hooks.get("response"), [])
        self.assertEqual(dict(stripped.cookies), {})
        self.assertIsNone(stripped.auth)

    def test_safe_http_request_passes_strip_sensitive_to_no_proxy_builder(self) -> None:
        ok_resp = Mock(status_code=200, headers={}, content=b"ok", text="ok")
        ok_resp.iter_content = Mock(return_value=[b"ok"])

        real_no_proxy = utils._build_no_proxy_requests_session

        def spy_no_proxy(*args, **kwargs):
            sess, adapter = real_no_proxy(*args, **kwargs)
            sess.request = Mock(return_value=ok_resp)
            return sess, adapter

        with requests.Session() as fake_session:
            fake_session.headers["Authorization"] = "Bearer secret"
            with patch(
                "utils._build_no_proxy_requests_session", side_effect=spy_no_proxy
            ) as no_proxy_mock:
                utils.safe_http_request(
                    "GET",
                    "http://127.0.0.1:8080/health",
                    session=fake_session,
                    allow_private=True,
                    strip_sensitive=True,
                )

        no_proxy_mock.assert_called_once()
        self.assertTrue(no_proxy_mock.call_args.kwargs["strip_sensitive"])

    def test_is_reparse_or_symlink_detects_ntfs_reparse_attribute(self) -> None:
        fake_path = SimpleNamespace(is_symlink=lambda: False, is_junction=lambda: False)
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)

        with patch.object(utils.stat, "FILE_ATTRIBUTE_REPARSE_POINT", reparse_flag, create=True):
            with patch(
                "utils.os.lstat",
                return_value=SimpleNamespace(st_file_attributes=reparse_flag),
            ):
                self.assertTrue(utils._is_reparse_or_symlink(fake_path))

            with patch(
                "utils.os.lstat",
                return_value=SimpleNamespace(st_file_attributes=0),
            ):
                self.assertFalse(utils._is_reparse_or_symlink(fake_path))

            with patch("utils.os.lstat", side_effect=PermissionError("denied")):
                self.assertTrue(utils._is_reparse_or_symlink(fake_path))

            with patch("utils.os.lstat", side_effect=FileNotFoundError("missing")):
                self.assertFalse(utils._is_reparse_or_symlink(fake_path))


class Round6PostBridgeTests(unittest.TestCase):
    def test_post_bridge_context_manager_and_session_ownership(self) -> None:
        owned_session = Mock()
        with patch("classes.PostBridge.requests.Session", return_value=owned_session):
            with pb_mod.PostBridge("key") as client:
                self.assertTrue(client._owns_session)
        owned_session.close.assert_called_once()

        external_session = Mock()
        with pb_mod.PostBridge("key", session=external_session) as client:
            self.assertFalse(client._owns_session)
        external_session.close.assert_not_called()

    def test_post_bridge_request_strips_sensitive_on_pinned_external_upload(self) -> None:
        client = pb_mod.PostBridge("secret-key", session=Mock())
        resp = Mock(status_code=200)
        with patch("classes.PostBridge.safe_http_request", return_value=resp) as safe_mock:
            client._request(
                "PUT",
                "https://uploads.example.com/file.mp4",
                headers={"Content-Type": "video/mp4"},
                use_default_headers=False,
                pin_public_dns=True,
            )
        self.assertTrue(safe_mock.call_args.kwargs["strip_sensitive"])

        with patch("classes.PostBridge.safe_http_request", return_value=resp) as safe_mock:
            client._request(
                "GET",
                "https://api.post-bridge.com/v1/social-accounts",
                use_default_headers=True,
                pin_public_dns=True,
            )
        self.assertFalse(safe_mock.call_args.kwargs["strip_sensitive"])

    def test_maybe_crosspost_uses_post_bridge_as_context_manager(self) -> None:
        entered = Mock()
        entered.upload_media.return_value = "m1"
        entered.create_post.return_value = {"id": "p1", "warnings": []}

        cm = Mock()
        cm.__enter__ = Mock(return_value=entered)
        cm.__exit__ = Mock(return_value=False)

        with tempfile.NamedTemporaryFile(suffix=".mp4") as media_file:
            with patch(
                "post_bridge_integration.get_post_bridge_config",
                return_value={
                    "enabled": True,
                    "api_key": "tok",
                    "platforms": [],
                    "account_ids": [1],
                    "auto_crosspost": True,
                },
            ), patch("post_bridge_integration.PostBridge", return_value=cm):
                result = post_bridge_integration.maybe_crosspost_youtube_short(
                    video_path=media_file.name,
                    title="Hello",
                    interactive=False,
                )

        self.assertTrue(result)
        cm.__enter__.assert_called_once()
        cm.__exit__.assert_called_once()
        entered.upload_media.assert_called_once()
        entered.create_post.assert_called_once()


class Round6GeminiAndHermesTests(unittest.TestCase):
    def test_gemini_base_url_rejects_http_query_and_fragment(self) -> None:
        bad_urls = [
            "http://generativelanguage.googleapis.com/v1beta",
            "https://generativelanguage.googleapis.com/v1beta?key=leak",
            "https://generativelanguage.googleapis.com/v1beta#frag",
            "https://generativelanguage.googleapis.com/v1beta?",
            "https://generativelanguage.googleapis.com/v1beta#",
        ]
        for bad_url in bad_urls:
            with self.subTest(module="gemini_image", url=bad_url):
                with patch("gemini_image.safe_http_request") as mock_req:
                    with self.assertRaises(ValueError):
                        gemini_image.generate_gemini_image_bytes(
                            "prompt", "key", bad_url, "gemini-2.5-flash-image"
                        )
                    mock_req.assert_not_called()

            with self.subTest(module="llm_provider", url=bad_url):
                with patch.object(llm_provider, "get_nanobanana2_api_key", return_value="key"), patch.object(
                    llm_provider, "get_nanobanana2_api_base_url", return_value=bad_url
                ), patch("llm_provider.safe_http_request") as mock_req:
                    with self.assertRaises(ValueError):
                        llm_provider._generate_text_with_gemini("prompt", "gemini-2.5-flash")
                    mock_req.assert_not_called()

    def test_hermes_subprocess_uses_devnull_stdin(self) -> None:
        completed_chat = subprocess.CompletedProcess(
            args=["hermes"], returncode=0, stdout="hello\n", stderr=""
        )
        with patch.dict(os.environ, {"HERMES_CLI": "hermes"}, clear=False), patch(
            "llm_provider.shutil.which", return_value=r"C:\tools\hermes.exe"
        ), patch("llm_provider.subprocess.run", return_value=completed_chat) as run_mock:
            out = llm_provider._run_hermes_chat("hi", model_name="gpt-5.6-sol")
        self.assertEqual(out, "hello")
        self.assertIs(run_mock.call_args.kwargs["stdin"], subprocess.DEVNULL)
        self.assertNotIn("input", run_mock.call_args.kwargs)

        with tempfile.TemporaryDirectory() as tmpdir:
            img_path = Path(tmpdir) / ".mp" / "out.png"
            img_path.parent.mkdir(parents=True)
            Image.new("RGB", (64, 64), color=(10, 20, 30)).save(img_path, format="PNG")
            completed_img = subprocess.CompletedProcess(
                args=["hermes"], returncode=0, stdout=f"{img_path}\n", stderr=""
            )
            images: list[str] = []
            with patch.object(youtube_visuals, "ROOT_DIR", tmpdir), patch.dict(
                os.environ,
                {"HERMES_ENABLE_CLI_IMAGE_GENERATION": "1", "HERMES_CLI": "hermes"},
                clear=False,
            ), patch(
                "classes.youtube_visuals.shutil.which", return_value=r"C:\tools\hermes.exe"
            ), patch(
                "classes.youtube_visuals.subprocess.run", return_value=completed_img
            ) as img_run_mock:
                res = youtube_visuals.generate_hermes_cli_image("prompt", images)
            self.assertIsNotNone(res)
            self.assertIs(img_run_mock.call_args.kwargs["stdin"], subprocess.DEVNULL)


class Round6AFMAndMainTests(unittest.TestCase):
    def test_afm_validates_dns_and_clears_twitter_browser_before_quit(self) -> None:
        with tempfile.TemporaryDirectory() as profile_dir:
            with patch("utils.socket.getaddrinfo", return_value=[(utils.socket.AF_INET, utils.socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]), patch.object(
                AFM.webdriver, "Firefox"
            ) as ff_mock:
                with self.assertRaises(ValueError):
                    AFM.AffiliateMarketing(
                        "https://rebind.example/product", profile_dir, "u1", "nick", "tech"
                    )
                ff_mock.assert_not_called()

        afm = AFM.AffiliateMarketing.__new__(AFM.AffiliateMarketing)
        afm.account_uuid = "u1"
        afm.account_nickname = "nick"
        afm._fp_profile_path = "profile"
        afm.topic = "tech"
        afm.pitch = "buy"
        afm.browser = None

        fake_twitter = Mock()
        twitter_browser = Mock()
        fake_twitter.browser = twitter_browser

        def check_cleared_on_quit() -> None:
            self.assertIsNone(fake_twitter.browser)

        twitter_browser.quit.side_effect = check_cleared_on_quit
        with patch.object(AFM, "Twitter", return_value=fake_twitter):
            afm.share_pitch("twitter")
        twitter_browser.quit.assert_called_once()
        self.assertIsNone(fake_twitter.browser)

    def test_prompt_upload_and_crosspost_strips_whitespace(self) -> None:
        yt = Mock()
        yt.upload_video.return_value = True
        yt.video_path = "out.mp4"
        yt.metadata = {"title": "Test"}
        with patch.object(main_mod, "question", return_value="  YeS  "), patch.object(
            main_mod, "maybe_crosspost_youtube_short"
        ) as crosspost_mock:
            main_mod.prompt_upload_and_crosspost(yt)
        yt.upload_video.assert_called_once()
        crosspost_mock.assert_called_once()

    def test_main_youtube_menu_calls_rem_temp_files_once_before_loop(self) -> None:
        yt = Mock()
        yt.get_videos.return_value = []
        account = {
            "id": "yt-1",
            "nickname": "nick",
            "niche": "tech",
            "language": "Korean",
        }
        with patch.object(main_mod, "prompt_numbered_option", side_effect=[1, 3, 5]), patch.object(
            main_mod, "get_accounts", return_value=[account]
        ), patch.object(main_mod, "question", return_value="1"), patch.object(
            main_mod.YouTube, "for_api_upload", return_value=yt
        ), patch.object(main_mod, "rem_temp_files") as rem_mock, patch.object(
            main_mod, "info"
        ), patch.object(main_mod, "warning"):
            main_mod.main()
        rem_mock.assert_called_once()

    def test_main_afm_validates_affiliate_link_before_add_product(self) -> None:
        account = {
            "id": "tw-1",
            "nickname": "nick",
            "firefox_profile": "prof",
            "topic": "tech",
        }
        with patch.object(main_mod, "prompt_numbered_option", return_value=3), patch.object(
            main_mod, "get_products", return_value=[]
        ), patch.object(
            main_mod,
            "question",
            side_effect=["yes", "http://127.0.0.1/internal", "tw-1"],
        ), patch.object(main_mod, "get_accounts", return_value=[account]), patch.object(
            main_mod, "add_product"
        ) as add_mock, patch.object(main_mod, "error") as err_mock, patch.object(
            main_mod, "info"
        ), patch.object(main_mod, "warning"):
            main_mod.main()
        add_mock.assert_not_called()
        err_mock.assert_called_once()


class Round6OutreachTests(unittest.TestCase):
    def test_run_scraper_windows_preserves_backslashes_and_strips_outer_quotes(self) -> None:
        outreach = outreach_mod.Outreach.__new__(outreach_mod.Outreach)
        completed = subprocess.CompletedProcess(args=[], returncode=0)
        raw_args = r'-input niche.txt -results "C:\tmp\out dir\results.csv"'
        with patch("classes.Outreach.info"), patch(
            "classes.Outreach.os.name", "nt"
        ), patch("classes.Outreach.os.getcwd", return_value=r"C:\app"), patch(
            "classes.Outreach.platform.system", return_value="Windows"
        ), patch("classes.Outreach.subprocess.run", return_value=completed) as run_mock:
            outreach.run_scraper_with_args_for_30_seconds(raw_args, timeout=20)
        cmd = run_mock.call_args.args[0]
        self.assertEqual(cmd[1:], ["-input", "niche.txt", "-results", r"C:\tmp\out dir\results.csv"])

    def test_set_email_for_website_reuses_response_and_writes_atomically_with_retry(self) -> None:
        outreach = outreach_mod.Outreach.__new__(outreach_mod.Outreach)
        with tempfile.TemporaryDirectory() as tmpdir:
            csv_path = Path(tmpdir) / "results.csv"
            csv_path.write_text("company,url\nAcme,https://example.com\n", encoding="utf-8")
            resp = SimpleNamespace(status_code=200, text="Contact: hello@acme.example")

            real_replace = os.replace
            attempts = {"n": 0}

            def flaky_replace(src: str, dst: str) -> None:
                attempts["n"] += 1
                if attempts["n"] < 2:
                    raise PermissionError("locked")
                real_replace(src, dst)

            with patch("classes.Outreach.safe_http_get") as get_mock, patch(
                "classes.Outreach.os.replace", side_effect=flaky_replace
            ), patch("classes.Outreach.time.sleep") as sleep_mock:
                email = outreach.set_email_for_website(
                    1, "https://example.com", str(csv_path), response=resp
                )

            self.assertEqual(email, "hello@acme.example")
            get_mock.assert_not_called()
            self.assertEqual(attempts["n"], 2)
            sleep_mock.assert_called_once()
            self.assertIn("hello@acme.example", csv_path.read_text(encoding="utf-8"))
            self.assertEqual([p.name for p in Path(tmpdir).iterdir()], ["results.csv"])


class Round6CacheTwitterYouTubeTests(unittest.TestCase):
    def test_cache_write_json_atomic_retries_permission_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "data.json"
            real_replace = os.replace
            attempts = {"n": 0}

            def flaky_replace(src: str, dst: str) -> None:
                attempts["n"] += 1
                if attempts["n"] < 3:
                    raise PermissionError("locked")
                real_replace(src, dst)

            with patch("cache.os.replace", side_effect=flaky_replace), patch(
                "cache.time.sleep"
            ) as sleep_mock:
                cache._write_json_atomic(str(target), {"ok": True})

            self.assertEqual(attempts["n"], 3)
            self.assertEqual(sleep_mock.call_count, 2)
            self.assertEqual(json.loads(target.read_text(encoding="utf-8")), {"ok": True})

    def test_twitter_handles_corrupt_json_non_dict_entries_and_missing_account(self) -> None:
        tw = twitter_mod.Twitter.__new__(twitter_mod.Twitter)
        tw.account_uuid = "acc-new"

        with tempfile.TemporaryDirectory() as tmpdir:
            cache_path = Path(tmpdir) / "twitter.json"
            with patch.object(twitter_mod, "get_twitter_cache_path", return_value=str(cache_path)):
                cache_path.write_text("{corrupt", encoding="utf-8")
                self.assertEqual(tw.get_posts(), [])
                tw.add_post({"content": "recovered from corrupt", "date": "2026-12-22"})
                recovered = json.loads(cache_path.read_text(encoding="utf-8"))
                self.assertEqual(recovered["accounts"][0]["id"], "acc-new")
                self.assertEqual(recovered["accounts"][0]["posts"][0]["content"], "recovered from corrupt")

                cache_path.write_text("{}", encoding="utf-8")
                tw.add_post({"content": "recovered from missing key", "date": "2026-12-22"})
                recovered_missing = json.loads(cache_path.read_text(encoding="utf-8"))
                self.assertEqual(recovered_missing["accounts"][0]["posts"][0]["content"], "recovered from missing key")

                cache_path.write_text(
                    json.dumps({"accounts": ["not-a-dict", {"id": "other", "posts": []}]}),
                    encoding="utf-8",
                )
                self.assertEqual(tw.get_posts(), [])

                tw.add_post({"content": "first post", "date": "2026-12-22"})
                saved = json.loads(cache_path.read_text(encoding="utf-8"))
                matching = [
                    a for a in saved["accounts"] if isinstance(a, dict) and a.get("id") == "acc-new"
                ]
                self.assertEqual(len(matching), 1)
                self.assertEqual(matching[0]["posts"][0]["content"], "first post")

    def test_youtube_upload_video_clears_browser_before_quit_on_error(self) -> None:
        yt = yt_mod.YouTube.for_local_generation()
        browser = Mock()

        def check_cleared() -> None:
            self.assertIsNone(yt.browser)

        browser.quit.side_effect = check_cleared
        yt.browser = browser
        yt.video_path = ""

        with patch.object(yt_mod, "warning"):
            ok = yt.upload_video()
        self.assertFalse(ok)
        browser.quit.assert_called_once()
        self.assertIsNone(yt.browser)

    def test_create_title_overlay_clip_closes_clip_when_fade_fails(self) -> None:
        fake_clip = Mock()
        fake_clip.set_start.return_value = fake_clip
        fake_clip.set_duration.return_value = fake_clip
        fake_clip.set_position.return_value = fake_clip
        fake_clip.crossfadein.side_effect = RuntimeError("fade boom")

        fake_moviepy_editor = types.SimpleNamespace(ImageClip=Mock(return_value=fake_clip))
        fake_moviepy = types.ModuleType("moviepy")
        fake_moviepy.editor = fake_moviepy_editor

        import numpy  # noqa: F401 - prevent patch.dict(sys.modules) from unloading C-ext

        with patch.dict(
            sys.modules,
            {"moviepy": fake_moviepy, "moviepy.editor": fake_moviepy_editor},
        ), patch.object(
            youtube_subtitles,
            "render_title_overlay_image",
            return_value=Image.new("RGBA", (10, 10), (0, 0, 0, 0)),
        ):
            with self.assertRaises(RuntimeError):
                youtube_subtitles.create_title_overlay_clip("Title", "", 5.0)
        fake_clip.close.assert_called_once()


class Round6ConfigAndYouTubeApiTests(unittest.TestCase):
    def test_config_rejects_bool_and_non_finite_values(self) -> None:
        cfg = {
            "max_image_prompts": True,
            "subtitle_max_chars": False,
            "scraper_timeout": float("nan"),
            "news_pipeline": {
                "max_article_age_hours": True,
                "max_candidates_per_source": False,
                "max_selected_articles": True,
                "scoring_weights": {
                    "public_interest": True,
                    "realism": float("inf"),
                    "llm": float("-inf"),
                    "keyword": float("nan"),
                },
            },
            "post_bridge": {
                "account_ids": [True, False, 42, "7"],
            },
        }
        with patch.object(config, "load_config", return_value=cfg):
            self.assertEqual(config.get_max_image_prompts(), 5)
            self.assertEqual(config.get_subtitle_max_chars(), 24)
            self.assertEqual(config.get_scraper_timeout(), 300)
            np_cfg = config.get_news_pipeline_config()
            self.assertEqual(np_cfg["max_article_age_hours"], 48)
            self.assertEqual(np_cfg["max_candidates_per_source"], 4)
            self.assertEqual(np_cfg["max_selected_articles"], 8)
            self.assertEqual(
                np_cfg["scoring_weights"],
                {
                    "public_interest": 0.35,
                    "realism": 0.30,
                    "llm": 0.25,
                    "keyword": 0.10,
                },
            )
            self.assertEqual(config.get_post_bridge_config()["account_ids"], [42, 7])

        for bad_timeout in (True, False, 0, -5, 0.5, float("inf"), float("-inf"), "bad"):
            with self.subTest(scraper_timeout=bad_timeout):
                with patch.object(config, "load_config", return_value={"scraper_timeout": bad_timeout}):
                    self.assertEqual(config.get_scraper_timeout(), 300)

        inf_cfg = {
            "max_image_prompts": float("inf"),
            "subtitle_max_chars": float("-inf"),
            "news_pipeline": {"max_article_age_hours": float("inf")},
            "post_bridge": {"account_ids": [float("inf"), 9]},
        }
        with patch.object(config, "load_config", return_value=inf_cfg):
            self.assertEqual(config.get_max_image_prompts(), 5)
            self.assertEqual(config.get_subtitle_max_chars(), 24)
            self.assertEqual(config.get_news_pipeline_config()["max_article_age_hours"], 48)
            self.assertEqual(config.get_post_bridge_config()["account_ids"], [9])

    def test_auth_save_credentials_retries_permission_error(self) -> None:
        creds = Mock()
        creds.to_json.return_value = '{"token": "ok"}'
        with tempfile.TemporaryDirectory() as tmpdir:
            token_path = Path(tmpdir) / "token.json"
            real_replace = os.replace
            attempts = {"n": 0}

            def flaky_replace(src: str, dst: str) -> None:
                attempts["n"] += 1
                if attempts["n"] < 2:
                    raise PermissionError("locked")
                real_replace(src, dst)

            with patch.object(yt_auth, "SECRETS_DIR", Path(tmpdir)), patch.object(
                yt_auth, "TOKEN_PATH", token_path
            ), patch.object(yt_auth, "_require_google_api_dependencies"), patch(
                "youtube_api.auth.os.replace", side_effect=flaky_replace
            ), patch("youtube_api.auth.time.sleep") as sleep_mock:
                yt_auth.save_credentials(creds)

            self.assertEqual(attempts["n"], 2)
            sleep_mock.assert_called_once()
            self.assertEqual(json.loads(token_path.read_text(encoding="utf-8")), {"token": "ok"})

    def test_feedback_build_weekly_feedback_supports_custom_age_window(self) -> None:
        snapshots = [
            {
                "status": "captured",
                "trainable": True,
                "actual_age_hours": 30.0,
                "topic_bucket": "chip",
                "views": 1000,
                "average_view_percentage": 80.0,
                "likes": 50,
            }
        ]
        default_result = yt_feedback.build_weekly_feedback(snapshots)
        self.assertEqual(default_result["eligible_sample_count"], 0)

        custom_result = yt_feedback.build_weekly_feedback(
            snapshots, min_age_hours=24.0, max_age_hours=36.0
        )
        self.assertEqual(custom_result["eligible_sample_count"], 1)

    def test_performance_load_upload_history_catches_os_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            history_path = Path(tmpdir) / "upload_history.json"
            history_path.write_text("[]", encoding="utf-8")
            with patch.object(Path, "read_text", side_effect=PermissionError("denied")):
                self.assertEqual(yt_perf.load_upload_history(history_path), [])


if __name__ == "__main__":
    unittest.main()
