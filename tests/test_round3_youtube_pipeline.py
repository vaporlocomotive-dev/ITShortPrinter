from __future__ import annotations

import io
import os
import stat
import subprocess
import sys
import tempfile
import types
import unicodedata
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import numpy as np
from PIL import Image, ImageFont

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


def _png_bytes(width: int, height: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color=(20, 60, 120)).save(buf, format="PNG")
    return buf.getvalue()


class YouTubeVisualsRound3Tests(unittest.TestCase):
    def _save_png(self, path: Path, size: tuple[int, int] = (1080, 1920)) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", size, color=(30, 50, 90)).save(path, format="PNG")
        return path

    def test_consume_hermes_queued_image_whitespace_env_and_relative_anchor(self):
        from classes import youtube_visuals

        with tempfile.TemporaryDirectory() as tmp_root, tempfile.TemporaryDirectory() as other_cwd:
            root_path = Path(tmp_root)
            default_queue = root_path / ".mp" / "hermes_images" / "queue"
            img_default = self._save_png(default_queue / "01_default.png")
            rel_queue = root_path / ".mp" / "custom_queue"
            img_rel = self._save_png(rel_queue / "01_rel.png")

            old_cwd = os.getcwd()
            os.chdir(other_cwd)
            try:
                images: list[str] = []
                with patch.object(youtube_visuals, "ROOT_DIR", str(root_path)), patch.dict(
                    os.environ, {"HERMES_IMAGE_QUEUE_DIR": "   "}, clear=False
                ):
                    result = youtube_visuals.consume_hermes_queued_image(images)
                self.assertIsNotNone(result)
                self.assertFalse(img_default.exists())

                images_rel: list[str] = []
                with patch.object(youtube_visuals, "ROOT_DIR", str(root_path)), patch.dict(
                    os.environ, {"HERMES_IMAGE_QUEUE_DIR": ".mp/custom_queue"}, clear=False
                ):
                    result_rel = youtube_visuals.consume_hermes_queued_image(images_rel)
                self.assertIsNotNone(result_rel)
                self.assertFalse(img_rel.exists())
            finally:
                os.chdir(old_cwd)

    def test_consume_hermes_queued_image_rejects_intermediate_parent_symlink_and_handles_move_oserror(self):
        from classes import youtube_visuals

        with tempfile.TemporaryDirectory() as tmp_root:
            root_path = Path(tmp_root)
            queue_dir = root_path / ".mp" / "hermes_images" / "queue"
            queued_img = self._save_png(queue_dir / "01_img.png")

            # Intermediate parent symlink (hermes_images) must be rejected
            orig_is_symlink = Path.is_symlink

            def fake_parent_symlink(self_path: Path) -> bool:
                if self_path.name == "hermes_images":
                    return True
                return orig_is_symlink(self_path)

            images: list[str] = []
            with patch.object(youtube_visuals, "ROOT_DIR", str(root_path)), patch.dict(
                os.environ, {"HERMES_IMAGE_QUEUE_DIR": ""}, clear=False
            ), patch.object(
                Path, "is_symlink", autospec=True, side_effect=fake_parent_symlink
            ), patch("classes.youtube_visuals.warning") as mock_warn:
                result = youtube_visuals.consume_hermes_queued_image(images)

            self.assertIsNone(result)
            self.assertEqual(images, [])
            self.assertTrue(queued_img.exists())
            mock_warn.assert_called()

            # When both unlink() and shutil.move() fail with OSError, warn and still return persisted path
            images2: list[str] = []
            with patch.object(youtube_visuals, "ROOT_DIR", str(root_path)), patch.dict(
                os.environ, {"HERMES_IMAGE_QUEUE_DIR": str(queue_dir)}, clear=False
            ), patch.object(
                Path, "unlink", side_effect=OSError("locked")
            ), patch(
                "classes.youtube_visuals.shutil.move", side_effect=OSError("still locked")
            ), patch("classes.youtube_visuals.warning") as mock_warn2:
                persisted = youtube_visuals.consume_hermes_queued_image(images2)

            self.assertIsNotNone(persisted)
            self.assertTrue(Path(persisted).exists())
            self.assertEqual(images2, [persisted])
            mock_warn2.assert_called()

    def test_hermes_cli_rejects_unc_drive_relative_root_relative_urls_and_dotdot_before_fs_probe(self):
        from classes import youtube_visuals

        with tempfile.TemporaryDirectory() as tmpdir:
            root_path = Path(tmpdir) / "repo"
            allowed = [(root_path / ".mp").resolve()]

            unsafe_candidates = [
                r"\\server\share\img.png",
                "//server/share/img.png",
                "C:relative.png",
                "D:sub\\img.png",
                "HTTP://example.com/a.png",
                "Https://example.com/a.png",
                "FILE:///C:/temp/a.png",
                "HTTP:/example.com/a.png",
                "Https:/example.com/a.png",
                "FILE:/C:/temp/a.png",
                str(root_path / ".mp" / "sym" / ".." / "img.png"),
                r"sub\..\img.png",
            ]
            if os.name == "nt" or sys.platform == "win32":
                unsafe_candidates.extend(["/foo/bar.png", r"\foo\bar.png"])

            for raw in unsafe_candidates:
                with self.subTest(raw=raw):
                    with patch.object(
                        youtube_visuals,
                        "_is_link_or_junction",
                        side_effect=AssertionError("_is_link_or_junction must not be called"),
                    ), patch.object(
                        Path,
                        "resolve",
                        side_effect=AssertionError("resolve must not be called"),
                    ), patch("classes.youtube_visuals.warning"):
                        self.assertIsNone(
                            youtube_visuals._validate_hermes_cli_image_path(Path(raw), allowed)
                        )

            # Also verify generate_hermes_cli_image rejects raw URL/UNC strings before fs probes
            for raw in (
                r"\\server\share\img.png",
                "HTTP://example.com/a.png",
                "FILE:///C:/temp/a.png",
                "C:relative.png",
            ):
                with self.subTest(cli_raw=raw):
                    completed = subprocess.CompletedProcess(
                        args=[], returncode=0, stdout=f"{raw}\n", stderr=""
                    )
                    images: list[str] = []
                    with patch.object(youtube_visuals, "ROOT_DIR", str(root_path)), patch.dict(
                        os.environ, {"HERMES_ENABLE_CLI_IMAGE_GENERATION": "1"}, clear=False
                    ), patch(
                        "classes.youtube_visuals.subprocess.run", return_value=completed
                    ), patch.object(
                        youtube_visuals,
                        "_is_link_or_junction",
                        side_effect=AssertionError("_is_link_or_junction must not be called"),
                    ), patch("classes.youtube_visuals.warning"):
                        self.assertIsNone(youtube_visuals.generate_hermes_cli_image("프롬프트", images))
                    self.assertEqual(images, [])

            # POSIX absolute paths must NOT be flagged as Windows root-relative drive-less on POSIX
            with patch("classes.youtube_visuals.os.name", "posix"), patch(
                "classes.youtube_visuals.sys.platform", "linux"
            ):
                self.assertFalse(youtube_visuals._is_unsafe_hermes_raw_path("/tmp/valid.png"))
                self.assertTrue(youtube_visuals._is_unsafe_hermes_raw_path("//unc/share/a.png"))
                self.assertTrue(youtube_visuals._is_unsafe_hermes_raw_path("FILE:///etc/passwd"))

    def test_validate_hermes_cli_image_path_rejects_outside_symlink_to_allowed_root(self):
        from classes import youtube_visuals

        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            root_path = base / "repo"
            mp_dir = root_path / ".mp"
            img_in_mp = self._save_png(mp_dir / "img.png")
            fake_link_dir = base / "outside" / "link_to_mp"
            candidate = fake_link_dir / "img.png"

            orig_is_symlink = Path.is_symlink
            orig_resolve = Path.resolve

            def fake_is_symlink(self_path: Path) -> bool:
                if self_path.name == "link_to_mp":
                    return True
                return orig_is_symlink(self_path)

            def fake_resolve(self_path: Path, strict: bool = False) -> Path:
                if self_path == candidate:
                    return img_in_mp.resolve()
                if self_path == fake_link_dir:
                    return mp_dir.resolve()
                return orig_resolve(self_path, strict=strict)

            with patch.object(youtube_visuals, "ROOT_DIR", str(root_path)), patch(
                "classes.youtube_visuals.tempfile.gettempdir",
                return_value=str(base / "isolated_tmp"),
            ), patch.object(
                Path, "is_symlink", autospec=True, side_effect=fake_is_symlink
            ), patch.object(
                Path, "resolve", autospec=True, side_effect=fake_resolve
            ), patch("classes.youtube_visuals.warning"):
                allowed_roots = youtube_visuals._hermes_allowed_image_roots()
                self.assertIsNone(
                    youtube_visuals._validate_hermes_cli_image_path(candidate, allowed_roots)
                )

    def test_is_link_or_junction_windows_reparse_point_fallback_and_relative_allowed_roots(self):
        from classes import youtube_visuals

        with tempfile.TemporaryDirectory() as tmp_root, tempfile.TemporaryDirectory() as other_cwd:
            target = Path(tmp_root) / "junction_dir"
            target.mkdir()
            fake_stat = types.SimpleNamespace(st_file_attributes=0x0400)

            with patch.object(Path, "is_symlink", return_value=False), patch.object(
                Path, "is_junction", return_value=False, create=True
            ), patch.object(
                youtube_visuals.stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400, create=True
            ), patch("classes.youtube_visuals.os.lstat", return_value=fake_stat):
                self.assertTrue(youtube_visuals._is_link_or_junction(target))

            old_cwd = os.getcwd()
            os.chdir(other_cwd)
            try:
                with patch.object(youtube_visuals, "ROOT_DIR", tmp_root), patch.dict(
                    os.environ,
                    {
                        "HERMES_IMAGE_QUEUE_DIR": "rel_queue",
                        "HERMES_ALLOWED_IMAGE_DIRS": f"rel_a{os.pathsep}rel_b",
                    },
                    clear=False,
                ):
                    roots = youtube_visuals._hermes_allowed_image_roots()
                self.assertIn((Path(tmp_root) / "rel_queue").resolve(), roots)
                self.assertIn((Path(tmp_root) / "rel_a").resolve(), roots)
                self.assertIn((Path(tmp_root) / "rel_b").resolve(), roots)
            finally:
                os.chdir(old_cwd)

    def test_resize_cover_extreme_aspect_and_download_image_checks_dims_before_convert(self):
        from classes import youtube_visuals

        # Extreme wide aspect ratio should resize cleanly to exact 1080x1920 via ImageOps.fit
        wide = Image.new("RGB", (4000, 60), color=(100, 140, 180))
        fitted = youtube_visuals._resize_cover(wide, (1080, 1920))
        self.assertEqual(fitted.size, (1080, 1920))

        # download_image must check dimensions before .convert("RGB") and close raw image
        tiny_bytes = _png_bytes(100, 100)
        fake_resp = Mock(content=tiny_bytes)
        fake_resp.raise_for_status = Mock()

        closed = {"flag": False}
        orig_open = Image.open

        class TrackedImage:
            def __init__(self, inner):
                self._inner = inner

            @property
            def width(self):
                return self._inner.width

            @property
            def height(self):
                return self._inner.height

            def convert(self, *_args, **_kwargs):
                raise AssertionError("convert('RGB') must not be called for undersized image")

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                closed["flag"] = True
                self._inner.close()

        with patch("classes.youtube_visuals.safe_http_get", return_value=fake_resp), patch(
            "classes.youtube_visuals.Image.open",
            side_effect=lambda data: TrackedImage(orig_open(data)),
        ), patch("classes.youtube_visuals.warning"):
            result = youtube_visuals.download_image("https://example.com/tiny.png", [])

        self.assertIsNone(result)
        self.assertTrue(closed["flag"])


class YouTubeCoreRound3Tests(unittest.TestCase):
    def test_safe_video_filename_unique_suffix_cap_56_and_reserved_names(self):
        from classes.YouTube import YouTube

        yt = YouTube.for_local_generation(niche="IT News", language="Korean")
        yt.metadata = {"title": "가" * 80}
        first = yt._safe_video_filename()
        second = yt._safe_video_filename()

        self.assertNotEqual(first, second)
        for name in (first, second):
            stem = name.removesuffix(".mp4")
            self.assertLessEqual(len(stem), 56)
            self.assertRegex(stem, r"_[0-9a-f]{8}$")

        for reserved in ("CON", "CON.txt", "NUL", "COM1", "LPT9"):
            with self.subTest(reserved=reserved):
                yt.metadata = {"title": reserved}
                stem = yt._safe_video_filename().removesuffix(".mp4")
                self.assertLessEqual(len(stem), 56)
                self.assertNotIn(
                    stem.split(".", 1)[0].upper(),
                    {"CON", "PRN", "AUX", "NUL", "COM1", "LPT9"},
                )

    def test_upload_video_enforces_quality_gate_and_supports_skip_quality_gate(self):
        from classes.YouTube import YouTube

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            video = tmp_path / "short.mp4"
            video.write_bytes(b"mp4")
            srt = tmp_path / "captions.srt"
            srt.write_text("1\n00:00:00,000 --> 00:00:30,000\n자막\n", encoding="utf-8")

            yt = YouTube.for_local_generation(niche="IT News", language="Korean")
            yt.video_path = str(video)
            yt.metadata = {"title": "테스트 제목", "description": "설명"}
            yt.script = "충분한 길이의 테스트 대본입니다."
            yt.images = []
            yt.image_prompts = []

            mock_upload_result = {
                "title": "테스트 제목",
                "description": "설명",
                "uploaded_url": "https://youtu.be/abc",
            }

            # 1. Missing subtitles_path -> blocked when skip_quality_gate=False
            yt.subtitles_path = ""
            with patch("youtube_api.uploader.upload_video", return_value=mock_upload_result) as mock_api, patch(
                "classes.YouTube.warning"
            ):
                self.assertFalse(yt.upload_video())
                mock_api.assert_not_called()

            # 2. Failed QC status -> blocked when skip_quality_gate=False
            yt.subtitles_path = str(srt)
            with patch("youtube_api.uploader.upload_video", return_value=mock_upload_result) as mock_api, patch(
                "classes.youtube_review.extract_video_review_frame",
                return_value={"duration": 30.0, "review_quality_pass": False, "review_warnings": ["audio_silent"]},
            ), patch(
                "classes.youtube_review.build_structure_quality_fields",
                return_value={"structure_quality_pass": True, "structure_warnings": []},
            ), patch("classes.YouTube.warning"):
                self.assertFalse(yt.upload_video())
                mock_api.assert_not_called()

            # 3. Passing QC -> uploads
            with patch("youtube_api.uploader.upload_video", return_value=mock_upload_result) as mock_api, patch(
                "classes.youtube_review.extract_video_review_frame",
                return_value={"duration": 30.0, "review_quality_pass": True, "review_warnings": []},
            ), patch(
                "classes.youtube_review.build_structure_quality_fields",
                return_value={"structure_quality_pass": True, "structure_warnings": []},
            ), patch("classes.YouTube.get_youtube_channel_config", return_value={"id": "UC123"}), patch.object(
                yt, "add_video"
            ):
                self.assertTrue(yt.upload_video())
                mock_api.assert_called_once()

            # 4. skip_quality_gate=True bypasses missing subtitles and QC
            yt.subtitles_path = ""
            with patch("youtube_api.uploader.upload_video", return_value=mock_upload_result) as mock_api, patch(
                "classes.YouTube.get_youtube_channel_config", return_value={"id": "UC123"}
            ), patch.object(yt, "add_video"):
                self.assertTrue(yt.upload_video(skip_quality_gate=True))
                mock_api.assert_called_once()

    def test_review_script_coercion_and_empty_post_filter_rejection(self):
        from classes.YouTube import YouTube

        yt = YouTube.for_local_generation(niche="IT News", language="Korean")
        yt.subject = "반도체 공정"
        yt.news_article = {"title": "SK하이닉스 HBM 공급망", "audience_fit": "business_user"}

        # List revised_script joins strings cleanly
        with patch("classes.YouTube.get_script_review_enabled", return_value=True), patch.object(
            yt,
            "generate_response",
            return_value='{"approved": true, "score": 90, "revised_script": ["첫 문장입니다.", 42, "둘째 문장입니다."]}',
        ), patch.object(yt, "_persist_script_review"):
            out = yt.review_script_with_local_ollama("원문입니다.")
        self.assertEqual(out, "첫 문장입니다. 둘째 문장입니다.")

        # Non-string/non-list revised_script falls back to original script
        with patch("classes.YouTube.get_script_review_enabled", return_value=True), patch.object(
            yt,
            "generate_response",
            return_value='{"approved": true, "score": 90, "revised_script": {"nested": "bad"}}',
        ), patch.object(yt, "_persist_script_review"):
            out2 = yt.review_script_with_local_ollama("원문 대본입니다.")
        self.assertEqual(out2, "원문 대본입니다.")

        # Script emptied by remove_forbidden_choice_questions retries and raises RuntimeError
        with patch("classes.YouTube.get_script_review_enabled", return_value=False), patch.object(
            yt,
            "generate_response",
            return_value="여러분은 어떤 모델을 선택하실 건가요?",
        ), patch.object(
            yt, "_improve_script_for_quality", side_effect=lambda s, _w: s
        ), patch("classes.YouTube.error"):
            with self.assertRaises(RuntimeError):
                yt.generate_script(_max_attempts=2)

    def test_youtube_init_uses_lexists_for_dangling_firefox_lock(self):
        from classes.YouTube import YouTube

        with tempfile.TemporaryDirectory() as tmpdir:
            lock_target = os.path.join(tmpdir, "lock")
            fake_options = MagicMock()

            with patch("classes.YouTube.Options", return_value=fake_options), patch(
                "classes.YouTube.Service", MagicMock()
            ), patch("classes.YouTube.GeckoDriverManager", MagicMock()), patch(
                "classes.YouTube.webdriver", types.SimpleNamespace(Firefox=MagicMock())
            ), patch("classes.YouTube.get_headless", return_value=True), patch(
                "classes.YouTube.os.path.exists", return_value=False
            ), patch(
                "classes.YouTube.os.path.lexists",
                side_effect=lambda p: p == lock_target,
            ), patch.dict(
                os.environ, {}, clear=False
            ):
                os.environ.pop("MONEYPRINTER_CLEAR_FIREFOX_LOCKS", None)
                with self.assertRaisesRegex(RuntimeError, "Firefox profile lock files exist"):
                    YouTube("u1", "nick", tmpdir, "IT News", "Korean", init_browser=True)

    def test_generate_prompts_filters_non_strings_and_extracts_prompt_dict(self):
        from classes.YouTube import YouTube

        yt = YouTube.for_local_generation(niche="IT News", language="Korean")
        yt.subject = "AI 스마트폰"
        yt.script = "테스트 대본"

        mixed_response = '[null, {}, [], 123, {"prompt": "딕셔너리 프롬프트"}, "문자열 프롬프트"]'
        with patch.object(yt, "generate_response", return_value=mixed_response), patch(
            "classes.YouTube.get_max_image_prompts", return_value=2
        ):
            prompts = yt.generate_prompts()

        self.assertEqual(len(prompts), 2)
        self.assertIn("딕셔너리 프롬프트", prompts[0])
        self.assertIn("문자열 프롬프트", prompts[1])
        self.assertTrue(all("None" not in p and "{}" not in p for p in prompts))

        # Only non-strings -> retries and raises RuntimeError
        with patch.object(yt, "generate_response", return_value="[null, {}, []]"), patch(
            "classes.YouTube.get_max_image_prompts", return_value=2
        ):
            with self.assertRaises(RuntimeError):
                yt.generate_prompts(_max_attempts=2)

    def test_generate_script_to_speech_preserves_self_script_symbols(self):
        from classes.YouTube import YouTube

        yt = YouTube.for_local_generation(niche="IT News", language="Korean")
        original_script = "가격은 $999 / ₩1,300,000 + €850, AI&클라우드 · C++ 지원!"
        yt.script = original_script
        synthesized_texts: list[str] = []

        class FakeTTS:
            def synthesize(self, text, _path):
                synthesized_texts.append(text)

        yt.generate_script_to_speech(FakeTTS())

        self.assertEqual(yt.script, original_script)
        self.assertEqual(len(synthesized_texts), 1)
        self.assertNotIn("$", synthesized_texts[0])
        self.assertNotIn("+", synthesized_texts[0])
        self.assertNotIn("/", synthesized_texts[0])

    def test_combine_chooses_song_before_overlays_and_closes_clips_on_pre_compose_error(self):
        from classes.YouTube import YouTube

        yt = YouTube.for_local_generation(niche="IT News", language="Korean")
        yt.images = ["img1.png"]
        yt.tts_path = "tts.wav"
        yt.metadata = {"title": "테스트"}

        # 1. choose_random_song fails -> subtitle/title clips are never created
        with patch("classes.YouTube.youtube_composer.audio_duration", return_value=5.0), patch(
            "classes.YouTube.choose_random_song", side_effect=RuntimeError("no songs")
        ), patch.object(
            yt, "_create_subtitle_clips", side_effect=AssertionError("must not run before song")
        ), patch.object(
            yt, "_create_title_overlay_clip", side_effect=AssertionError("must not run before song")
        ):
            with self.assertRaisesRegex(RuntimeError, "no songs"):
                yt.combine()

        # 2. _create_title_overlay_clip fails -> already-allocated subtitle clips are closed
        fake_sub = MagicMock()
        with patch("classes.YouTube.youtube_composer.audio_duration", return_value=5.0), patch(
            "classes.YouTube.choose_random_song", return_value="song.mp3"
        ), patch.object(yt, "generate_safe_subtitles", return_value="sub.srt"), patch(
            "classes.YouTube.equalize_subtitles"
        ), patch.object(
            yt, "_create_subtitle_clips", return_value=[fake_sub]
        ), patch.object(
            yt, "_create_title_overlay_clip", side_effect=RuntimeError("overlay error")
        ):
            with self.assertRaisesRegex(RuntimeError, "overlay error"):
                yt.combine()
        fake_sub.close.assert_called_once()

    def test_add_video_atomic_write_preserves_existing_cache_on_errors(self):
        import json
        from classes.YouTube import YouTube

        with tempfile.TemporaryDirectory() as tmpdir:
            mp_dir = Path(tmpdir) / ".mp"
            mp_dir.mkdir(parents=True)
            cache_path = mp_dir / "youtube.json"
            original_payload = {
                "accounts": [
                    {
                        "id": "acc-1",
                        "nickname": "local",
                        "firefox_profile": "",
                        "niche": "IT News",
                        "language": "Korean",
                        "videos": [{"title": "기존 쇼츠", "url": "https://youtu.be/old"}],
                    }
                ]
            }
            original_text = json.dumps(original_payload, indent=4, ensure_ascii=False)
            cache_path.write_text(original_text, encoding="utf-8")

            yt = YouTube.for_local_generation(niche="IT News", language="Korean")
            yt._account_uuid = "acc-1"

            # 1. Serialization failure (TypeError) must not truncate or corrupt existing cache
            with patch("classes.YouTube.get_youtube_cache_path", return_value=str(cache_path)):
                with self.assertRaises(TypeError):
                    yt.add_video({"title": "직렬화 실패", "bad": object()})

            self.assertEqual(cache_path.read_text(encoding="utf-8"), original_text)
            self.assertEqual([p.name for p in mp_dir.iterdir()], ["youtube.json"])

            # 2. os.replace failure must preserve existing cache and clean up temp file
            with patch("classes.YouTube.get_youtube_cache_path", return_value=str(cache_path)), patch(
                "cache.os.replace", side_effect=OSError("disk replace failure")
            ):
                with self.assertRaisesRegex(OSError, "disk replace failure"):
                    yt.add_video({"title": "교체 실패", "url": "https://youtu.be/fail"})

            self.assertEqual(cache_path.read_text(encoding="utf-8"), original_text)
            self.assertEqual([p.name for p in mp_dir.iterdir()], ["youtube.json"])

            # 3. Normal write appends atomically and preserves UTF-8 Korean text
            with patch("classes.YouTube.get_youtube_cache_path", return_value=str(cache_path)):
                yt.add_video({"title": "새 쇼츠", "url": "https://youtu.be/new"})

            saved = json.loads(cache_path.read_text(encoding="utf-8"))
            self.assertEqual(
                [v["title"] for v in saved["accounts"][0]["videos"]],
                ["기존 쇼츠", "새 쇼츠"],
            )
            self.assertEqual([p.name for p in mp_dir.iterdir()], ["youtube.json"])


class YouTubeContentRound3Tests(unittest.TestCase):
    def test_normalize_news_article_coerces_none_and_non_list_fields(self):
        from classes.youtube_content import normalize_news_article

        normalized = normalize_news_article(
            {
                "title": None,
                "brands": None,
                "technologies": None,
                "url": None,
                "canonical_url": None,
            }
        )
        self.assertEqual(normalized["title"], "")
        self.assertEqual(normalized["brands"], [])
        self.assertEqual(normalized["technologies"], [])
        self.assertEqual(normalized["url"], "")
        self.assertEqual(normalized["canonical_url"], "")

        normalized2 = normalize_news_article(
            {
                "title": "제목",
                "brands": "Samsung",
                "technologies": 12345,
            }
        )
        self.assertEqual(normalized2["brands"], ["Samsung"])
        self.assertEqual(normalized2["technologies"], [])

    def test_clean_generated_korean_text_normalizes_nfd_before_stripping_stray_jamo(self):
        from classes.youtube_content import clean_generated_korean_text

        nfd_korean = unicodedata.normalize("NFD", "갤럭시 신제품이 공개됐습니다.")
        with_stray_jamo = f"{nfd_korean} \u1100\u1101"
        cleaned = clean_generated_korean_text(with_stray_jamo)

        self.assertEqual(cleaned, "갤럭시 신제품이 공개됐습니다.")

    def test_clean_metadata_title_matches_korean_particles_on_alnum_hashtags_without_prefix_collision(self):
        from classes.youtube_content import clean_metadata_title

        self.assertIn("#S27", clean_metadata_title("신제품 #S27", source_text="갤럭시 S27이 공개됐다"))
        self.assertIn("#RTX5090", clean_metadata_title("그래픽카드 #RTX5090", source_text="엔비디아 RTX 5090을 발표했다"))
        self.assertIn("#2026", clean_metadata_title("전망 #2026", source_text="2026년 출시 예정"))
        self.assertNotIn("#S27", clean_metadata_title("신제품 #S27", source_text="갤럭시 S270 출시"))


class YouTubeSubtitlesRound3Tests(unittest.TestCase):
    def test_load_font_and_render_fallback_when_font_missing_or_corrupt(self):
        from classes import youtube_subtitles

        font = youtube_subtitles._load_font("", 40)
        self.assertIsNotNone(font)
        font_missing = youtube_subtitles._load_font("/nonexistent/path/font.ttf", 40)
        self.assertIsNotNone(font_missing)

        orig_truetype = ImageFont.truetype

        def fail_broken_font(font, *args, **kwargs):
            if font == "broken.ttf":
                raise OSError("bad font")
            return orig_truetype(font, *args, **kwargs)

        with patch.object(ImageFont, "truetype", side_effect=fail_broken_font):
            sub_img = youtube_subtitles.render_subtitle_image("자막 폴백 테스트", "broken.ttf")
            title_img = youtube_subtitles.render_title_overlay_image("제목 폴백 테스트", "broken.ttf")

        self.assertEqual(sub_img.size, (1080, 360))
        self.assertEqual(title_img.size, (1080, 292))

    def test_parse_srt_timestamp_raises_value_error_on_empty_and_split_clamps_max_chars(self):
        from classes import youtube_subtitles

        for bad in ("", "   ", None):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    youtube_subtitles.parse_srt_timestamp(bad)  # type: ignore[arg-type]

        chunks_zero = youtube_subtitles.split_script_for_subtitles("가나다", max_chars=0)
        chunks_neg = youtube_subtitles.split_script_for_subtitles("가나다", max_chars=-5)
        self.assertEqual(chunks_zero, ["가", "나", "다"])
        self.assertEqual(chunks_neg, ["가", "나", "다"])

    def test_create_subtitle_clips_closes_already_created_clips_on_error(self):
        from classes import youtube_subtitles

        created = []

        class FakeImageClip:
            def __init__(self, _arr):
                self.closed = False
                created.append(self)

            def set_start(self, _s):
                return self

            def set_duration(self, _d):
                return self

            def set_position(self, _p):
                return self

            def crossfadein(self, _f):
                return self

            def crossfadeout(self, _f):
                return self

            def close(self):
                self.closed = True

        with tempfile.TemporaryDirectory() as tmpdir:
            srt = Path(tmpdir) / "two.srt"
            srt.write_text(
                "1\n00:00:00,000 --> 00:00:01,000\n첫째\n\n"
                "2\n00:00:01,000 --> 00:00:02,000\n둘째\n",
                encoding="utf-8",
            )
            call_count = {"n": 0}

            def fail_on_second(text, font_path):
                call_count["n"] += 1
                if call_count["n"] == 2:
                    raise RuntimeError("render boom")
                return Image.new("RGBA", (10, 10), (0, 0, 0, 0))

            with patch("moviepy.editor.ImageClip", FakeImageClip), patch.object(
                youtube_subtitles, "render_subtitle_image", side_effect=fail_on_second
            ):
                with self.assertRaisesRegex(RuntimeError, "render boom"):
                    youtube_subtitles.create_subtitle_clips(str(srt), "")

        self.assertEqual(len(created), 1)
        self.assertTrue(created[0].closed)


class YouTubeComposerRound3Tests(unittest.TestCase):
    def test_compose_short_video_unique_temp_audio_and_closes_overlays_on_tts_open_failure(self):
        from classes import youtube_composer

        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / "short.mp4"
            overlay = MagicMock()
            sub = MagicMock()

            with patch("moviepy.editor.AudioFileClip", side_effect=OSError("bad tts")):
                with self.assertRaisesRegex(OSError, "bad tts"):
                    youtube_composer.compose_short_video(
                        image_paths=["img.png"],
                        tts_path="missing.wav",
                        background_music_path="bgm.wav",
                        output_path=str(out_path),
                        subtitle_clips=[sub],
                        title_overlay_clip=overlay,
                    )
            overlay.close.assert_called_once()
            sub.close.assert_called_once()

            # Unique temp_audiofile suffix per call and cleaned up on failure
            seen_temps: list[str] = []

            def fake_write(_self, _filename, **kwargs):
                temp_path = kwargs["temp_audiofile"]
                seen_temps.append(temp_path)
                Path(temp_path).write_bytes(b"partial")
                raise RuntimeError("render fail")

            fake_audio = MagicMock(duration=1.0, fps=44100)
            fake_audio.set_fps.return_value = fake_audio
            fake_audio.subclip.return_value = fake_audio
            fake_audio.set_duration.return_value = fake_audio
            fake_audio.audio_fadein.return_value = fake_audio
            fake_audio.audio_fadeout.return_value = fake_audio
            fake_audio.fx.return_value = fake_audio
            fake_audio.iter_chunks.return_value = [np.zeros((100, 1))]

            fake_video = MagicMock(duration=1.0)
            fake_video.set_audio.return_value = fake_video
            fake_video.set_duration.return_value = fake_video
            fake_video.set_fps.return_value = fake_video
            fake_video.write_videofile.side_effect = lambda fn, **kw: fake_write(fake_video, fn, **kw)

            for _ in range(2):
                with patch("moviepy.editor.AudioFileClip", return_value=fake_audio), patch.object(
                    youtube_composer, "create_image_sequence", return_value=[]
                ), patch.object(
                    youtube_composer, "concatenate_visual_sequence", return_value=fake_video
                ), patch(
                    "moviepy.editor.CompositeAudioClip", return_value=fake_audio
                ), patch(
                    "moviepy.editor.CompositeVideoClip", return_value=fake_video
                ):
                    with self.assertRaisesRegex(RuntimeError, "render fail"):
                        youtube_composer.compose_short_video(
                            image_paths=["img.png"],
                            tts_path="tts.wav",
                            background_music_path="bgm.wav",
                            output_path=str(out_path),
                        )

            self.assertEqual(len(seen_temps), 2)
            self.assertNotEqual(seen_temps[0], seen_temps[1])
            for temp_file in seen_temps:
                self.assertRegex(Path(temp_file).name, r"^short-[0-9a-f]{8}-temp-audio\.m4a$")
                self.assertFalse(Path(temp_file).exists())

    def test_prepare_background_music_rejects_non_positive_or_none_duration(self):
        from classes import youtube_composer

        for bad_duration in (0, -2.5, None, float("nan")):
            with self.subTest(bad_duration=bad_duration):
                with self.assertRaises(ValueError):
                    youtube_composer.prepare_background_music(
                        MagicMock(), duration=bad_duration, audio_fps=44100  # type: ignore[arg-type]
                    )

    def test_audio_peak_level_chunked_iter_chunks_to_soundarray_and_get_frame_fallback(self):
        from classes import youtube_composer

        # 1. Brief 1-sample spike detected via iter_chunks
        class ChunkedClip:
            duration = 2.0
            fps = 44100

            def iter_chunks(self, chunksize=None, fps=None, quantize=False, logger=None):
                c1 = np.zeros((1024, 1))
                c2 = np.zeros((1024, 1))
                c2[513, 0] = -0.91
                yield c1
                yield c2

        self.assertAlmostEqual(youtube_composer._audio_peak_level(ChunkedClip()), 0.91, places=4)

        # 2. Chunked to_soundarray fallback
        class SoundArrayClip:
            duration = 1.5
            fps = 8000

            def to_soundarray(self, tt=None, fps=None, quantize=False):
                arr = np.zeros((len(tt), 1))
                arr[-1, 0] = 0.77
                return arr

        self.assertAlmostEqual(youtube_composer._audio_peak_level(SoundArrayClip()), 0.77, places=4)

        # 3. Minimal fake clip implementing only get_frame
        class FrameOnlyClip:
            duration = 1.0

            def get_frame(self, t):
                t_arr = np.asarray(t, dtype=float)
                return np.full(t_arr.shape, 0.42)

        self.assertAlmostEqual(youtube_composer._audio_peak_level(FrameOnlyClip()), 0.42, places=4)


class YouTubeReviewRound3Tests(unittest.TestCase):
    def test_subtitle_parsing_bom_indexless_webvtt_mmss_empty_text_and_invalid_timestamp_counting(self):
        from classes import youtube_review

        with tempfile.TemporaryDirectory() as tmpdir:
            srt = Path(tmpdir) / "mixed.vtt"
            srt.write_text(
                "\ufeff"
                "00:00.500 --> 00:10.000 align:start position:50%\n"
                "첫 번째 자막\n\n"
                "2\n"
                "00:10.000 --> 00:20.000\n"
                "   \n\n"
                "3\n"
                "00:25,000 --> 00:20,000\n"
                "역순 타임스탬프\n\n"
                "4\n"
                "00:20,000 --> 00:32,000\n"
                "마지막 자막\n",
                encoding="utf-8",
            )
            artifact = youtube_review._subtitle_artifact_quality(srt)
            entries = youtube_review._subtitle_review_entries(srt)

        self.assertEqual(artifact["subtitle_entry_count"], 2)
        self.assertAlmostEqual(artifact["subtitle_first_start_seconds"], 0.5, places=3)
        self.assertAlmostEqual(artifact["subtitle_last_end_seconds"], 32.0, places=3)
        self.assertIn("structure_subtitle_timestamp_invalid", artifact["warnings"])
        self.assertEqual(entries, [(0.5, 10.0), (20.0, 32.0)])

    def test_fade_edges_excluded_and_long_shorts_intro_timestamp_capped(self):
        from classes import youtube_review

        entries = [(1.0, 5.0)]
        self.assertFalse(youtube_review._subtitle_expected_at(1.0, entries))
        self.assertFalse(youtube_review._subtitle_expected_at(5.0, entries))
        self.assertTrue(youtube_review._subtitle_expected_at(2.5, entries))

        self.assertFalse(youtube_review._title_overlay_expected_at(0.0, 32.0, True))
        self.assertFalse(youtube_review._title_overlay_expected_at(5.5, 32.0, True))
        self.assertTrue(youtube_review._title_overlay_expected_at(2.5, 32.0, True))

        # Long Short (> 68s): intro timestamp capped <= 4.5s so title overlay is still visible
        timestamps = youtube_review._review_timestamps(90.0)
        self.assertLessEqual(timestamps[0], 4.5)
        self.assertTrue(youtube_review._title_overlay_expected_at(timestamps[0], 90.0, True))

    def test_subtitle_coverage_ratio_uses_merged_clamped_union(self):
        from classes.youtube_review import build_structure_quality_fields

        base = {
            "script": (
                "Samsung AI phone changes battery life for everyday users. "
                "The update also changes how privacy features run on device. "
                "This short explains the practical impact without hype."
            ),
            "images": ["one.png", "two.png", "three.png"],
            "image_prompts": ["prompt one", "prompt two", "prompt three"],
            "metadata": {"title": "갤럭시 AI 배터리 변화"},
            "duration": 32.0,
        }

        with tempfile.TemporaryDirectory() as tmpdir:
            gapped = Path(tmpdir) / "gapped.srt"
            gapped.write_text(
                "1\n00:00:00,000 --> 00:00:02,000\n앞 자막\n\n"
                "2\n00:00:30,000 --> 00:00:32,000\n뒤 자막\n",
                encoding="utf-8",
            )
            gapped_res = build_structure_quality_fields(**base, subtitle_path=gapped)

            overlapping = Path(tmpdir) / "overlap.srt"
            overlapping.write_text(
                "1\n00:00:00,000 --> 00:00:20,000\n겹침 1\n\n"
                "2\n00:00:10,000 --> 00:00:40,000\n겹침 2\n",
                encoding="utf-8",
            )
            overlap_res = build_structure_quality_fields(**base, subtitle_path=overlapping)

        self.assertAlmostEqual(gapped_res["subtitle_coverage_ratio"], 0.125, places=3)
        self.assertIn("structure_subtitle_coverage_low", gapped_res["structure_warnings"])
        self.assertEqual(overlap_res["subtitle_coverage_ratio"], 1.0)
        self.assertNotIn("structure_subtitle_coverage_low", overlap_res["structure_warnings"])

    def test_analyze_audio_quality_clamps_duration_to_shorter_audio_duration(self):
        from classes.youtube_review import _analyze_audio_quality

        sampled_max = {"t": 0.0}

        class ShorterAudio:
            duration = 10.0

            def get_frame(self, times):
                arr = np.asarray(times, dtype=float)
                sampled_max["t"] = float(np.max(arr))
                if sampled_max["t"] > 10.0:
                    raise IndexError("past audio end")
                tone = 0.35 * np.sin(2 * np.pi * 2 * arr)
                return np.column_stack([tone, tone])

        class FakeClip:
            duration = 32.0
            audio = ShorterAudio()

        quality = _analyze_audio_quality(FakeClip())
        self.assertLessEqual(sampled_max["t"], 10.0)
        self.assertEqual(quality["review_audio_warnings"], [])


class TtsRound3Tests(unittest.TestCase):
    def test_provider_none_defaults_to_edge_and_default_output_uses_current_root_dir(self):
        from classes import Tts as tts_module

        with patch.object(tts_module, "get_tts_provider", return_value=None), patch.object(
            tts_module, "get_tts_voice", return_value="ko-KR-SunHiNeural"
        ):
            tts = tts_module.TTS()
        self.assertEqual(tts._provider, "edge")

        with tempfile.TemporaryDirectory() as tmpdir:
            with patch.object(tts_module, "ROOT_DIR", tmpdir), patch.object(
                tts_module, "get_tts_provider", return_value="silent"
            ):
                silent_tts = tts_module.TTS()
                out_path = silent_tts.synthesize("테스트")
            expected = os.path.join(tmpdir, ".mp", "audio.wav")
            self.assertEqual(out_path, expected)
            self.assertTrue(Path(expected).exists())

    def test_convert_audio_to_wav_abspath_timeout_and_stderr_tail(self):
        from classes import Tts as tts_module

        captured = {}

        def fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            captured["kwargs"] = kwargs
            raise subprocess.CalledProcessError(
                returncode=1,
                cmd=cmd,
                output="",
                stderr="error detail: invalid codec stream",
            )

        with patch("classes.Tts.subprocess.run", side_effect=fake_run):
            with self.assertRaises(subprocess.CalledProcessError) as ctx:
                tts_module._convert_audio_to_wav("in.mp3", "rel_out.wav")

        self.assertTrue(os.path.isabs(captured["cmd"][-1]))
        self.assertEqual(captured["kwargs"].get("timeout"), 120)
        self.assertTrue(captured["kwargs"].get("capture_output"))
        self.assertTrue(captured["kwargs"].get("text"))
        self.assertEqual(captured["kwargs"].get("errors"), "replace")
        self.assertIn("invalid codec stream", str(ctx.exception))
        self.assertIn("invalid codec stream", ctx.exception.stderr)

    def test_synthesize_edge_rejects_empty_text_and_empty_mp3_before_ffmpeg(self):
        from classes import Tts as tts_module

        with patch.object(tts_module, "get_tts_provider", return_value="edge"), patch.object(
            tts_module, "get_tts_voice", return_value="ko-KR-SunHiNeural"
        ):
            tts = tts_module.TTS()

        fake_comm = Mock(side_effect=AssertionError("Communicate must not be called for empty text"))
        with patch.dict(
            sys.modules, {"edge_tts": types.SimpleNamespace(Communicate=fake_comm)}
        ):
            for empty_text in ("", "   ", None):
                with self.subTest(empty_text=empty_text):
                    with self.assertRaises(ValueError):
                        tts.synthesize(empty_text, output_file="out.wav")

        class EmptyWriterCommunicate:
            def __init__(self, _text, _voice):
                pass

            async def save(self, path):
                Path(path).write_bytes(b"")

        with tempfile.TemporaryDirectory() as tmpdir:
            out_wav = Path(tmpdir) / "out.wav"
            with patch.dict(
                sys.modules, {"edge_tts": types.SimpleNamespace(Communicate=EmptyWriterCommunicate)}
            ), patch.object(
                tts_module,
                "_convert_audio_to_wav",
                side_effect=AssertionError("ffmpeg must not be called on empty mp3"),
            ):
                with self.assertRaisesRegex(RuntimeError, "did not produce audio output"):
                    tts.synthesize("정상 한국어 문장", output_file=out_wav)


if __name__ == "__main__":
    unittest.main()
