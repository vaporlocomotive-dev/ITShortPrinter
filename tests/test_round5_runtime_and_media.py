import io
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import MagicMock, patch

from PIL import Image

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
for _path in (str(SRC_DIR), str(SCRIPTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)


class Round5RuntimeAndMediaTests(unittest.TestCase):
    def _save_png(self, path: Path, size: tuple[int, int] = (64, 64)) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", size, color=(20, 40, 80)).save(path, format="PNG")
        return path

    def test_dependabot_ignores_moviepy_major_and_requirements_declares_imageio_ffmpeg(self):
        dependabot = (PROJECT_ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8")
        self.assertRegex(dependabot, r'dependency-name:\s*["\']?moviepy["\']?')
        self.assertRegex(
            dependabot,
            r'update-types:\s*(?:\[\s*)?(?:-\s*)?["\']?version-update:semver-major["\']?',
        )

        reqs = [
            line.strip()
            for line in (PROJECT_ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        self.assertIn("moviepy<2", reqs)
        self.assertIn("imageio-ffmpeg", reqs)

    def test_hermes_cli_exe_resolution_and_windows_batch_shim_refusal(self):
        from classes import youtube_visuals
        import llm_provider

        exe_path = r"C:\tools\hermes.exe"
        completed_chat = subprocess.CompletedProcess(
            args=[exe_path], returncode=0, stdout="OK\n", stderr=""
        )

        with patch.dict(os.environ, {"HERMES_CLI": "hermes"}, clear=False), patch(
            "llm_provider.shutil.which", return_value=exe_path
        ) as which_mock, patch(
            "llm_provider.subprocess.run", return_value=completed_chat
        ) as run_mock:
            out = llm_provider._run_hermes_chat("ping", model_name="gpt-5.6-sol")

        self.assertEqual(out, "OK")
        which_mock.assert_called_once_with("hermes")
        self.assertEqual(run_mock.call_args.args[0][0], exe_path)

        with tempfile.TemporaryDirectory() as tmpdir:
            root_path = Path(tmpdir)
            img_path = self._save_png(root_path / ".mp" / "generated.png")
            completed_img = subprocess.CompletedProcess(
                args=[exe_path], returncode=0, stdout=f"{img_path}\n", stderr=""
            )
            images: list[str] = []
            with patch.object(youtube_visuals, "ROOT_DIR", str(root_path)), patch.dict(
                os.environ,
                {"HERMES_ENABLE_CLI_IMAGE_GENERATION": "1", "HERMES_CLI": "hermes"},
                clear=False,
            ), patch(
                "classes.youtube_visuals.shutil.which", return_value=exe_path
            ) as which_img, patch(
                "classes.youtube_visuals.subprocess.run", return_value=completed_img
            ) as run_img:
                result = youtube_visuals.generate_hermes_cli_image("프롬프트", images)

        self.assertIsNotNone(result)
        which_img.assert_called_once_with("hermes")
        self.assertEqual(run_img.call_args.args[0][0], exe_path)

        for shim_path in (r"C:\tools\hermes.CMD", r"C:\tools\hermes.bat"):
            with self.subTest(shim_path=shim_path):
                with patch.object(llm_provider.os, "name", "nt"), patch.dict(
                    os.environ, {"HERMES_CLI": "hermes"}, clear=False
                ), patch(
                    "llm_provider.shutil.which", return_value=shim_path
                ), patch(
                    "llm_provider.subprocess.run",
                    side_effect=AssertionError("must not execute batch shim"),
                ):
                    with self.assertRaisesRegex(RuntimeError, "batch shim"):
                        llm_provider._run_hermes_chat("ping", model_name="gpt-5.6-sol")

                with patch.object(youtube_visuals.os, "name", "nt"), patch.dict(
                    os.environ,
                    {"HERMES_ENABLE_CLI_IMAGE_GENERATION": "1", "HERMES_CLI": "hermes"},
                    clear=False,
                ), patch(
                    "classes.youtube_visuals.shutil.which", return_value=shim_path
                ), patch(
                    "classes.youtube_visuals.subprocess.run",
                    side_effect=AssertionError("must not execute batch shim"),
                ), patch("classes.youtube_visuals.warning") as warn_mock:
                    self.assertIsNone(youtube_visuals.generate_hermes_cli_image("프롬프트", []))
                    warn_mock.assert_called()

    def test_youtube_visuals_handles_windows_8_3_short_path_alias_safely(self):
        from classes import youtube_visuals

        with tempfile.TemporaryDirectory() as tmpdir:
            base = Path(tmpdir)
            long_root = base / "runneradmin" / "repo"
            short_root = base / "RUNNER~1" / "repo"
            mp_long = long_root / ".mp"
            img_long = self._save_png(mp_long / "alias.png")
            queue_long = mp_long / "hermes_images" / "queue"
            queued_img = self._save_png(queue_long / "01_alias.png")

            short_img_candidate = short_root / ".mp" / "alias.png"
            short_queue_dir = short_root / ".mp" / "hermes_images" / "queue"

            orig_resolve = Path.resolve

            def fake_resolve(self_path: Path, strict: bool = False) -> Path:
                raw = str(self_path)
                if "RUNNER~1" in raw:
                    return orig_resolve(Path(raw.replace("RUNNER~1", "runneradmin")), strict=strict)
                return orig_resolve(self_path, strict=strict)

            def fake_expand(raw: str) -> str:
                return raw.replace("RUNNER~1", "runneradmin")

            with patch.object(youtube_visuals, "ROOT_DIR", str(long_root)), patch(
                "classes.youtube_visuals.tempfile.gettempdir",
                return_value=str(base / "isolated_tmp"),
            ), patch(
                "classes.youtube_visuals._is_unsafe_hermes_raw_path",
                return_value=False,
            ), patch(
                "classes.youtube_visuals._expand_windows_short_path",
                side_effect=fake_expand,
            ), patch.object(
                Path, "resolve", autospec=True, side_effect=fake_resolve
            ), patch(
                "classes.youtube_visuals._is_link_or_junction", return_value=False
            ), patch.dict(
                os.environ, {"HERMES_IMAGE_QUEUE_DIR": str(short_queue_dir)}, clear=False
            ):
                allowed = youtube_visuals._hermes_allowed_image_roots()
                validated = youtube_visuals._validate_hermes_cli_image_path(
                    short_img_candidate, allowed
                )
                self.assertEqual(validated, img_long.resolve())

                images: list[str] = []
                # Queue file exists at long path; point queue dir to short path alias via mocked iterdir/exists/is_dir
                with patch.object(Path, "exists", autospec=True, return_value=True), patch.object(
                    Path, "is_dir", autospec=True, return_value=True
                ), patch.object(
                    Path, "iterdir", autospec=True, return_value=[queued_img]
                ):
                    consumed = youtube_visuals.consume_hermes_queued_image(images)
                self.assertIsNotNone(consumed)
                self.assertEqual(len(images), 1)

            # A real symlink/junction with 8.3-like name pointing to allowed root must still be rejected
            symlink_candidate = short_root / ".mp" / "alias.png"
            with patch.object(youtube_visuals, "ROOT_DIR", str(long_root)), patch(
                "classes.youtube_visuals.tempfile.gettempdir",
                return_value=str(base / "isolated_tmp"),
            ), patch(
                "classes.youtube_visuals._is_unsafe_hermes_raw_path",
                return_value=False,
            ), patch(
                "classes.youtube_visuals._expand_windows_short_path",
                side_effect=fake_expand,
            ), patch.object(
                Path, "resolve", autospec=True, side_effect=fake_resolve
            ), patch(
                "classes.youtube_visuals._is_link_or_junction",
                side_effect=lambda p: p == short_root / ".mp",
            ), patch("classes.youtube_visuals.warning"):
                allowed = youtube_visuals._hermes_allowed_image_roots()
                self.assertIsNone(
                    youtube_visuals._validate_hermes_cli_image_path(symlink_candidate, allowed)
                )

    def test_youtube_composer_logs_1080x1920_and_preserves_empty_ffmpeg_params(self):
        from classes import youtube_composer

        logs: list[str] = []
        fake_clip = MagicMock()
        fake_clip.w = 1920
        fake_clip.h = 1080
        fake_clip.resize.return_value = "resized"

        with patch("moviepy.video.fx.all.crop", return_value=fake_clip):
            result = youtube_composer._resize_to_shorts_frame(
                fake_clip,
                "wide.png",
                verbose=True,
                info_callback=logs.append,
            )

        self.assertEqual(result, "resized")
        self.assertEqual(logs, [" => Resizing Image: wide.png to 1080x1920"])

        captured: dict = {}

        class FakeClip:
            duration = 1.0

            def set_audio(self, _audio):
                return self

            def set_duration(self, _duration):
                return self

            def set_fps(self, _fps):
                return self

            def fx(self, *_args, **_kwargs):
                return self

            def close(self):
                pass

            def write_videofile(self, _path, **kwargs):
                captured.update(kwargs)

        fake_moviepy = types.SimpleNamespace(
            AudioFileClip=lambda _path: FakeClip(),
            CompositeAudioClip=lambda _clips: FakeClip(),
            CompositeVideoClip=lambda _clips, size=None: FakeClip(),
            afx=types.SimpleNamespace(volumex=object()),
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / "out.mp4"
            with patch.dict(sys.modules, {"moviepy.editor": fake_moviepy}), patch.object(
                youtube_composer, "create_image_sequence", return_value=[]
            ), patch.object(
                youtube_composer, "concatenate_visual_sequence", return_value=FakeClip()
            ), patch.object(
                youtube_composer, "prepare_narration_audio", return_value=FakeClip()
            ), patch.object(
                youtube_composer, "prepare_background_music", return_value=FakeClip()
            ), patch.object(
                youtube_composer, "limit_audio_peak", return_value=FakeClip()
            ):
                youtube_composer.compose_short_video(
                    image_paths=["img.png"],
                    tts_path="tts.wav",
                    background_music_path="bgm.wav",
                    output_path=out_path,
                    ffmpeg_params=[],
                )

        self.assertEqual(captured["ffmpeg_params"], [])

    def test_subtitle_font_path_prefers_linux_korean_noto_and_nanum_before_dejavu(self):
        from classes.YouTube import YouTube

        yt = object.__new__(YouTube)
        target_font = "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"
        with patch(
            "classes.YouTube.os.path.isfile",
            side_effect=lambda p: p in {
                target_font,
                "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            },
        ), patch("classes.YouTube.get_verbose", return_value=False):
            self.assertEqual(yt._subtitle_font_path(), target_font)

        nanum_font = "/usr/share/fonts/truetype/nanum/NanumGothic.ttf"
        with patch(
            "classes.YouTube.os.path.isfile",
            side_effect=lambda p: p in {
                nanum_font,
                "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            },
        ), patch("classes.YouTube.get_verbose", return_value=False):
            self.assertEqual(yt._subtitle_font_path(), nanum_font)

    def test_equalize_subtitles_is_atomic_and_preserves_original_on_error(self):
        import config

        with tempfile.TemporaryDirectory() as tmpdir:
            srt_path = Path(tmpdir) / "sample.srt"
            original = "1\n00:00:00,000 --> 00:00:02,000\n원본 자막\n"
            srt_path.write_text(original, encoding="utf-8")

            def failing_equalize(src: str, dst: str, _max_chars: int) -> None:
                self.assertNotEqual(os.path.abspath(src), os.path.abspath(dst))
                Path(dst).write_text("partial broken", encoding="utf-8")
                raise RuntimeError("boom")

            fake_mod = types.SimpleNamespace(equalize_srt_file=failing_equalize)
            with patch.dict(sys.modules, {"srt_equalizer": fake_mod}):
                with self.assertRaises(RuntimeError):
                    config.equalize_subtitles(str(srt_path), max_chars=20)

            self.assertEqual(srt_path.read_text(encoding="utf-8"), original)
            leftovers = [p.name for p in Path(tmpdir).iterdir() if p != srt_path]
            self.assertEqual(leftovers, [])

            def ok_equalize(src: str, dst: str, _max_chars: int) -> None:
                self.assertNotEqual(os.path.abspath(src), os.path.abspath(dst))
                Path(dst).write_text("1\n00:00:00,000 --> 00:00:02,000\n정리됨\n", encoding="utf-8")

            fake_ok = types.SimpleNamespace(equalize_srt_file=ok_equalize)
            with patch.dict(sys.modules, {"srt_equalizer": fake_ok}):
                config.equalize_subtitles(str(srt_path), max_chars=20)

            self.assertIn("정리됨", srt_path.read_text(encoding="utf-8"))
            self.assertEqual([p.name for p in Path(tmpdir).iterdir()], ["sample.srt"])

    def test_tts_convert_audio_to_wav_utf8_cleanup_and_missing_ffmpeg_message(self):
        from classes import Tts

        with tempfile.TemporaryDirectory() as tmpdir:
            src = Path(tmpdir) / "in.mp3"
            out = Path(tmpdir) / "out.wav"
            src.write_bytes(b"mp3")
            out.write_bytes(b"partial")

            fake_ffmpeg = types.SimpleNamespace(get_ffmpeg_exe=lambda: "missing-ffmpeg")
            with patch.dict(sys.modules, {"imageio_ffmpeg": fake_ffmpeg}), patch(
                "classes.Tts.subprocess.run", side_effect=FileNotFoundError("no such file")
            ) as run_mock:
                with self.assertRaises(RuntimeError) as ctx:
                    Tts._convert_audio_to_wav(str(src), str(out))

            self.assertEqual(run_mock.call_args.kwargs.get("encoding"), "utf-8")
            self.assertIn("imageio-ffmpeg", str(ctx.exception))
            self.assertFalse(out.exists())

            out.write_bytes(b"partial2")
            with patch.dict(sys.modules, {"imageio_ffmpeg": fake_ffmpeg}), patch(
                "classes.Tts.subprocess.run",
                side_effect=subprocess.CalledProcessError(1, ["ffmpeg"], stderr="bad input"),
            ):
                with self.assertRaises(subprocess.CalledProcessError):
                    Tts._convert_audio_to_wav(str(src), str(out))
            self.assertFalse(out.exists())

            out.write_bytes(b"partial3")
            with patch.dict(sys.modules, {"imageio_ffmpeg": fake_ffmpeg}), patch(
                "classes.Tts.subprocess.run",
                side_effect=subprocess.TimeoutExpired(["ffmpeg"], timeout=120),
            ):
                with self.assertRaises(subprocess.TimeoutExpired):
                    Tts._convert_audio_to_wav(str(src), str(out))
            self.assertFalse(out.exists())

    def test_preflight_local_http_500_fails_hermes_cmd_errors_replace_and_warnings(self):
        import preflight_local

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            cfg_path = root / "config.json"
            cfg_path.write_text(
                json.dumps(
                    {
                        "text_provider": "ollama",
                        "image_provider": "placeholder",
                        "stt_provider": "third_party_assemblyai",
                        "tts_provider": "edge",
                    }
                ),
                encoding="utf-8",
            )
            buf = io.StringIO()
            with patch.object(preflight_local, "ROOT_DIR", str(root)), patch.object(
                preflight_local, "CONFIG_PATH", str(cfg_path)
            ), patch.object(
                preflight_local, "load_env_file", return_value=None
            ), patch.object(
                preflight_local, "get_text_provider", return_value="ollama"
            ), patch.object(
                preflight_local, "get_image_provider", return_value="placeholder"
            ), patch.object(
                preflight_local, "get_stt_provider", return_value="third_party_assemblyai"
            ), patch.object(
                preflight_local, "get_tts_provider", return_value="edge"
            ), patch.object(
                preflight_local, "get_ollama_model", return_value="gemma4:e4b"
            ), patch.object(
                preflight_local, "_fetch_bounded_response", return_value=(500, b"error")
            ), patch.dict(
                sys.modules, {"imageio_ffmpeg": None, "edge_tts": None}
            ), patch(
                "preflight_local.shutil.which", return_value=None
            ), redirect_stdout(buf):
                rc = preflight_local.main()

            output = buf.getvalue()
            self.assertEqual(rc, 1)
            self.assertIn("[FAIL] Ollama returned unexpected HTTP 500", output)
            self.assertNotIn("[OK] Ollama reachable", output)
            self.assertIn("[WARN] Songs/ has no audio files", output)
            self.assertIn("[WARN] ffmpeg executable not found", output)
            self.assertIn("edge-tts is not importable", output)

            # Hermes mode: resolves native .exe and passes errors="replace"
            exe_path = r"C:\tools\hermes.exe"
            buf2 = io.StringIO()
            with patch.object(preflight_local, "ROOT_DIR", str(root)), patch.object(
                preflight_local, "CONFIG_PATH", str(cfg_path)
            ), patch.object(
                preflight_local, "load_env_file", return_value=None
            ), patch.object(
                preflight_local, "get_text_provider", return_value="hermes"
            ), patch.object(
                preflight_local, "get_image_provider", return_value="placeholder"
            ), patch.object(
                preflight_local, "get_stt_provider", return_value="third_party_assemblyai"
            ), patch.object(
                preflight_local, "get_tts_provider", return_value="silent"
            ), patch.object(
                preflight_local, "get_hermes_model", return_value="gpt-5.6-sol"
            ), patch.object(
                preflight_local, "get_hermes_provider", return_value=""
            ), patch.dict(
                sys.modules, {"imageio_ffmpeg": None}
            ), patch.dict(
                os.environ, {"HERMES_CLI": "hermes"}, clear=False
            ), patch(
                "preflight_local.shutil.which", return_value=exe_path
            ), patch(
                "preflight_local.subprocess.run",
                return_value=subprocess.CompletedProcess([exe_path], 0, stdout="OK\n", stderr=""),
            ) as run_mock, redirect_stdout(buf2):
                rc2 = preflight_local.main()

            self.assertEqual(rc2, 0)
            self.assertEqual(run_mock.call_args_list[0].args[0][0], exe_path)
            self.assertEqual(run_mock.call_args_list[0].kwargs.get("errors"), "replace")

            # Hermes mode on Windows: refuses .cmd/.bat batch shims without executing subprocess
            shim = r"C:\tools\hermes.CMD"
            buf3 = io.StringIO()
            with patch.object(preflight_local, "ROOT_DIR", str(root)), patch.object(
                preflight_local, "CONFIG_PATH", str(cfg_path)
            ), patch.object(
                preflight_local, "load_env_file", return_value=None
            ), patch.object(
                preflight_local, "get_text_provider", return_value="hermes"
            ), patch.object(
                preflight_local, "get_image_provider", return_value="placeholder"
            ), patch.object(
                preflight_local, "get_stt_provider", return_value="third_party_assemblyai"
            ), patch.object(
                preflight_local, "get_tts_provider", return_value="silent"
            ), patch.object(
                preflight_local, "get_hermes_model", return_value="gpt-5.6-sol"
            ), patch.object(
                preflight_local, "get_hermes_provider", return_value=""
            ), patch.dict(
                sys.modules, {"imageio_ffmpeg": None}
            ), patch.object(
                preflight_local.os, "name", "nt"
            ), patch.dict(
                os.environ, {"HERMES_CLI": "hermes"}, clear=False
            ), patch(
                "preflight_local.shutil.which", return_value=shim
            ), patch(
                "preflight_local.subprocess.run",
                side_effect=AssertionError("must not execute batch shim"),
            ), redirect_stdout(buf3):
                rc3 = preflight_local.main()

            self.assertEqual(rc3, 1)
            self.assertIn("batch shim", buf3.getvalue())

    def test_render_cached_korean_short_filters_extra_keys_and_reconfigures_stderr(self):
        import render_cached_korean_short as script

        fake_article = {
            "source": "zdnet_korea",
            "url": "https://example.com/news",
            "title": "테스트 기사",
            "published_at": "2026-12-21T00:00:00Z",
            "summary": "요약",
            "content": "본문",
            "score": 90,
            "topic_bucket": "mobile",
            "unexpected_field": 123,
        }
        fake_yt = MagicMock()
        fake_yt.generate_video_from_news.return_value = "out.mp4"
        fake_yt.metadata = {"title": "테스트 기사"}

        fake_stdout = MagicMock()
        fake_stderr = MagicMock()
        buf_out = io.StringIO()
        fake_stdout.write = buf_out.write

        with patch.object(sys, "stdout", fake_stdout), patch.object(
            sys, "stderr", fake_stderr
        ), patch.object(
            script, "get_latest_news_candidates", return_value=[fake_article]
        ), patch.object(
            script.YouTube, "for_local_generation", return_value=fake_yt
        ), patch.object(
            script, "TTS", return_value=object()
        ), patch.object(
            script, "mark_news_processed"
        ):
            rc = script.main(["--article-index", "1"])

        self.assertEqual(rc, 0)
        fake_stdout.reconfigure.assert_called_once_with(encoding="utf-8", errors="replace")
        fake_stderr.reconfigure.assert_called_once_with(encoding="utf-8", errors="replace")

        minimal = script._build_news_article({"title": "제목만", "extra": True})
        self.assertEqual(minimal.title, "제목만")
        self.assertEqual(minimal.score, 0)
        self.assertEqual(minimal.url, "")

    def test_setup_and_runner_scripts_static_safety(self):
        win_setup = (PROJECT_ROOT / "scripts" / "setup_local_windows.ps1").read_text(encoding="utf-8")
        self.assertIn("IsNullOrWhiteSpace($env:APPDATA)", win_setup)
        self.assertIn("requirements.lock", win_setup)
        self.assertIn(r".\$VenvDir\Scripts\python.exe", win_setup)
        self.assertIn(r".\venv\Scripts\python.exe", win_setup)

        sh_setup = (PROJECT_ROOT / "scripts" / "setup_local.sh").read_text(encoding="utf-8")
        self.assertIn("requirements.lock", sh_setup)
        self.assertIn("$HOME/.mozilla/firefox", sh_setup)

        win_job = (PROJECT_ROOT / "scripts" / "run_two_hour_short_job_windows.ps1").read_text(encoding="utf-8")
        self.assertIn('$env:PYTHONUTF8 = "1"', win_job)
        self.assertIn('$env:PYTHONIOENCODING = "utf-8"', win_job)
        self.assertIn("[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)", win_job)


if __name__ == "__main__":
    unittest.main()
