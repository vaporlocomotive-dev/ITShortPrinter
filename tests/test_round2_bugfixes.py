from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import wave
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
for _path in (str(SRC_DIR), str(SCRIPTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)


def _write_tone_wav(wav_path: Path, seconds: float = 1.0, amplitude: float = 0.5) -> None:
    sample_rate = 24000
    t = np.linspace(0, seconds, int(sample_rate * seconds), endpoint=False)
    samples = np.int16(amplitude * np.sin(2 * np.pi * 440 * t) * 32767)
    with wave.open(str(wav_path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(samples.tobytes())


def _load_module_from_path(name: str, file_path: Path):
    spec = importlib.util.spec_from_file_location(name, file_path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class SubtitleOverlayAndParsingRound2Tests(unittest.TestCase):
    def test_title_and_subtitle_overlay_fade_alpha_instead_of_flashing_black(self):
        from moviepy.editor import ColorClip, CompositeVideoClip
        from classes.YouTube import YouTube
        from classes import youtube_subtitles

        font_path = YouTube.for_local_generation()._subtitle_font_path()
        bg = ColorClip(size=(1080, 1920), color=(255, 255, 255), duration=4.0)
        title_clip = youtube_subtitles.create_title_overlay_clip("갤럭시 신제품 공개", font_path, duration=4.0)

        with tempfile.TemporaryDirectory() as tmp:
            srt_path = Path(tmp) / "captions.srt"
            srt_path.write_text("1\n00:00:00,000 --> 00:00:02,000\n자막 페이드 테스트\n", encoding="utf-8")
            sub_clips = youtube_subtitles.create_subtitle_clips(str(srt_path), font_path)

        comp = CompositeVideoClip([bg, title_clip, *sub_clips])
        try:
            # At t=0.0, faded-in transparent overlays must reveal the white background
            # rather than stamping a solid black rectangle over the video.
            frame_start = comp.get_frame(0.0)
            title_region_min = int(frame_start[80:200, 100:980].min())
            subtitle_region_min = int(frame_start[1450:1600, 300:780].min())
            self.assertGreater(
                title_region_min,
                240,
                f"Title overlay flashed black at t=0 (min pixel={title_region_min})",
            )
            self.assertGreater(
                subtitle_region_min,
                240,
                f"Subtitle overlay flashed black at t=0 (min pixel={subtitle_region_min})",
            )

            # At mid-clip, both overlays must be visibly rendered over the white background.
            frame_mid = comp.get_frame(1.0)
            self.assertLess(int(frame_mid[80:200, 100:980].mean()), 200)
            self.assertLess(int(frame_mid[1450:1600, 300:780].mean()), 200)
        finally:
            comp.close()
            title_clip.close()
            for clip in sub_clips:
                clip.close()
            bg.close()

    def test_parse_srt_entries_handles_dot_millis_cue_settings_bom_and_indexless_cues(self):
        from classes import youtube_subtitles

        with tempfile.TemporaryDirectory() as tmp:
            srt_path = Path(tmp) / "mixed.srt"
            srt_path.write_text(
                "\ufeff"
                "00:00:00.250 --> 00:00:01.750 align:start position:50%\n"
                "첫 번째 자막\n\n"
                "2\n"
                "00:00:02,000 --> 00:00:04,500\n"
                "두 번째 자막\n",
                encoding="utf-8",
            )
            entries = youtube_subtitles.parse_srt_entries(str(srt_path))

        self.assertEqual(len(entries), 2)
        self.assertAlmostEqual(entries[0][0], 0.25, places=3)
        self.assertAlmostEqual(entries[0][1], 1.75, places=3)
        self.assertEqual(entries[0][2], "첫 번째 자막")
        self.assertAlmostEqual(entries[1][0], 2.0, places=3)
        self.assertAlmostEqual(entries[1][1], 4.5, places=3)
        self.assertEqual(entries[1][2], "두 번째 자막")

    def test_write_script_srt_creates_missing_parent_directory(self):
        from classes import youtube_subtitles

        with tempfile.TemporaryDirectory() as tmp:
            srt_path = Path(tmp) / "nested" / "dir" / "subtitles.srt"
            written = youtube_subtitles.write_script_srt("테스트 자막입니다.", str(srt_path), duration_seconds=3.0)
            self.assertEqual(written, str(srt_path))
            self.assertTrue(srt_path.exists())


class ComposerDurationAndCleanupRound2Tests(unittest.TestCase):
    def test_compose_short_video_clamps_duration_to_narration_when_subtitle_overshoots(self):
        from moviepy.editor import ColorClip
        from classes import youtube_composer

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            image_path = tmp_path / "img.png"
            tts_path = tmp_path / "tts.wav"
            bgm_path = tmp_path / "bgm.wav"
            out_path = tmp_path / "out.mp4"

            Image.new("RGB", (1080, 1920), color=(40, 80, 120)).save(image_path)
            _write_tone_wav(tts_path, seconds=1.0)
            _write_tone_wav(bgm_path, seconds=1.0)

            overshooting_subtitle = ColorClip(size=(200, 60), color=(255, 255, 255), duration=1.5).set_start(0.5)
            captured = {}

            def fake_write_videofile(self_clip, filename, **kwargs):
                captured["duration"] = float(self_clip.duration)
                captured["temp_audiofile"] = kwargs.get("temp_audiofile")
                return None

            with patch("moviepy.video.VideoClip.VideoClip.write_videofile", autospec=True, side_effect=fake_write_videofile):
                youtube_composer.compose_short_video(
                    image_paths=[str(image_path)],
                    tts_path=str(tts_path),
                    background_music_path=str(bgm_path),
                    output_path=str(out_path),
                    subtitle_clips=[overshooting_subtitle],
                    fps=10,
                )

        self.assertAlmostEqual(captured["duration"], 1.0, places=2)

    def test_compose_short_video_removes_temp_audiofile_when_render_fails(self):
        from classes import youtube_composer

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            image_path = tmp_path / "img.png"
            tts_path = tmp_path / "tts.wav"
            bgm_path = tmp_path / "bgm.wav"
            out_path = tmp_path / "out.mp4"

            Image.new("RGB", (1080, 1920), color=(40, 80, 120)).save(image_path)
            _write_tone_wav(tts_path, seconds=1.0)
            _write_tone_wav(bgm_path, seconds=1.0)
            expected_temp_audio = tmp_path / "out-temp-audio.m4a"

            def fail_after_creating_temp_audio(_self, _filename, **kwargs):
                Path(kwargs["temp_audiofile"]).write_bytes(b"partial-audio")
                raise RuntimeError("simulated ffmpeg failure")

            with patch(
                "moviepy.video.VideoClip.VideoClip.write_videofile",
                autospec=True,
                side_effect=fail_after_creating_temp_audio,
            ):
                with self.assertRaisesRegex(RuntimeError, "simulated ffmpeg failure"):
                    youtube_composer.compose_short_video(
                        image_paths=[str(image_path)],
                        tts_path=str(tts_path),
                        background_music_path=str(bgm_path),
                        output_path=str(out_path),
                        fps=10,
                    )

            self.assertFalse(
                expected_temp_audio.exists(),
                "Failed render leaked temp audio file on disk",
            )

    def test_create_image_sequence_closes_opened_clips_on_mid_sequence_error(self):
        from classes import youtube_composer

        opened_clips = []

        class FakeImageClip:
            def __init__(self, path):
                if path == "bad.png":
                    raise OSError("corrupt image")
                self.w = 1080
                self.h = 1920
                self.duration = 1.0
                self.closed = False
                opened_clips.append(self)

            def set_duration(self, d):
                self.duration = d
                return self

            def set_fps(self, _fps):
                return self

            def close(self):
                self.closed = True

        with patch("moviepy.editor.ImageClip", FakeImageClip), patch.object(
            youtube_composer, "_resize_to_shorts_frame", side_effect=lambda clip, *_a, **_kw: clip
        ), patch.object(
            youtube_composer, "_apply_subtle_motion", side_effect=lambda clip, *_a, **_kw: clip
        ):
            with self.assertRaises(OSError):
                youtube_composer.create_image_sequence(["good.png", "bad.png"], duration=4.0, fps=10)

        self.assertEqual(len(opened_clips), 1)
        self.assertTrue(opened_clips[0].closed)


class NewsShortsCollectorArchiveRound2Tests(unittest.TestCase):
    def test_remove_forbidden_choice_questions_preserves_decimals_and_drops_full_forbidden_sentence(self):
        from news.shorts import remove_forbidden_choice_questions

        article = {"title": "SK하이닉스 HBM 공급망 출하", "audience_fit": "business_user"}
        script = (
            "삼성전자가 2.5나노 공정과 PCIe 5.0 칩을 양산합니다. "
            "HBM 3.5배 대역폭 변화, 여러분은 어떤 모델을 선택하실 건가요?"
        )
        cleaned = remove_forbidden_choice_questions(script, article)

        self.assertEqual(cleaned, "삼성전자가 2.5나노 공정과 PCIe 5.0 칩을 양산합니다.")
        self.assertNotIn("2. 5", cleaned)
        self.assertNotIn("5. 0", cleaned)
        self.assertNotIn("HBM 3.", cleaned)

    def test_collect_ranked_news_from_pipeline_filters_scope_before_applying_limit(self):
        from news import collector

        off_channel = {
            "title": "서울 아파트 부동산 분양 소식",
            "summary": "아파트 분양 일정 공개",
            "url": "https://example.com/realestate",
            "score": 99,
        }
        in_scope = {
            "title": "NVIDIA launches RTX 5090 graphics card",
            "summary": "New desktop GPU ships next week.",
            "url": "https://example.com/rtx5090",
            "score": 88,
        }

        class FakePipeline:
            def __init__(self, config=None):
                self.config = config

            def collect_ranked_articles(self):
                return [off_channel, in_scope]

        fake_module = types.ModuleType("news_pipeline")
        fake_module.NewsPipeline = FakePipeline

        with patch.object(collector, "get_news_pipeline_config", return_value={"enabled": True}), patch.dict(
            sys.modules, {"news_pipeline": fake_module}
        ):
            results = collector._collect_ranked_news_from_pipeline(limit=1)

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["url"], "https://example.com/rtx5090")

    def test_mark_shorts_status_matches_upload_result_by_article_id_and_article_title(self):
        from news.archive import archive_articles, mark_shorts_status

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "archive.sqlite3"
            archive_articles(
                [
                    {
                        "id": "arch-id-42",
                        "title": "Samsung launches new Galaxy OLED phone",
                        "url": "https://example.com/original-canonical",
                        "canonical_url": "https://example.com/original-canonical",
                        "shorts_score": 85,
                    }
                ],
                db_path=db_path,
            )

            # Shape emitted by youtube_api_batch_upload.py: article_id + generated YouTube title + article_title
            upload_result = {
                "article_id": "arch-id-42",
                "title": "갤럭시 신형 OLED 스마트폰 공개 #스마트폰",
                "article_title": "Samsung launches new Galaxy OLED phone",
                "article_url": "https://example.com/original-canonical?utm_source=tracker",
            }
            updated = mark_shorts_status(
                upload_result,
                "uploaded",
                rank=1,
                video_path="/tmp/short.mp4",
                uploaded_url="https://youtu.be/vid42",
                db_path=db_path,
            )

            self.assertEqual(updated, 1)

            # Also match by article_title even when article_id and URL are absent and `title` is Korean YouTube title
            updated_by_title = mark_shorts_status(
                {
                    "title": "완전히 다른 유튜브 제목",
                    "article_title": "Samsung launches new Galaxy OLED phone",
                },
                "needs_review",
                db_path=db_path,
            )
            self.assertEqual(updated_by_title, 1)

    def test_prune_daily_top_articles_prunes_null_shorts_score_rows_with_keep_ties(self):
        from news.archive import archive_articles, prune_daily_top_articles

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "archive.sqlite3"
            archive_articles(
                [
                    {
                        "id": "scored-1",
                        "title": "High scored story",
                        "url": "https://example.com/1",
                        "fetched_at": "2026-07-01T01:00:00+00:00",
                        "shorts_score": 90,
                    },
                    {
                        "id": "unscored-null",
                        "title": "Unscored story",
                        "url": "https://example.com/null",
                        "fetched_at": "2026-07-01T02:00:00+00:00",
                        "shorts_score": None,
                    },
                ],
                db_path=db_path,
            )

            deleted = prune_daily_top_articles(per_day_limit=1, keep_ties=True, db_path=db_path)

            con = sqlite3.connect(db_path)
            try:
                remaining_ids = [row[0] for row in con.execute("SELECT id FROM articles").fetchall()]
            finally:
                con.close()

        self.assertEqual(deleted, 1)
        self.assertEqual(remaining_ids, ["scored-1"])


class YouTubeCoreRound2Tests(unittest.TestCase):
    def test_extract_json_object_and_generate_prompts_handle_brackets_in_surrounding_prose(self):
        from classes.YouTube import YouTube

        yt = YouTube.for_local_generation(niche="IT News", language="Korean")
        yt.subject = "갤럭시 배터리 개선"
        yt.script = "테스트 대본입니다."

        review_text = (
            "[검수 안내] {참고: 요약}\n"
            '{"approved": true, "score": 92, "issues": [], "revised_script": "수정된 대본입니다."}\n'
            "{끝}"
        )
        extracted = yt._extract_json_object(review_text)
        self.assertEqual(extracted.get("approved"), True)
        self.assertEqual(extracted.get("score"), 92)
        self.assertEqual(extracted.get("revised_script"), "수정된 대본입니다.")

        prompts_response = (
            "[안내] 요청하신 2개의 이미지 프롬프트입니다:\n"
            '["배터리 효율 변화를 보여주는 스마트폰 비주얼", "칩셋 전력 구조를 표현한 세로형 비주얼"]\n'
            "참고: [로고 없음]"
        )
        with patch.object(yt, "generate_response", return_value=prompts_response), patch(
            "classes.YouTube.get_max_image_prompts", return_value=2
        ):
            prompts = yt.generate_prompts()

        self.assertEqual(len(prompts), 2)
        self.assertIn("배터리 효율 변화", prompts[0])

    def test_generate_script_raises_on_empty_llm_output_and_generate_video_resets_script_state(self):
        from classes.YouTube import YouTube

        yt = YouTube.for_local_generation(niche="IT News", language="Korean")
        yt.subject = "테스트 주제"
        yt.script = "이전 실행의 오래된 대본"

        with patch.object(yt, "generate_response", return_value="   ***   "):
            with self.assertRaises(RuntimeError):
                yt.generate_script()

        # Reusing the same instance for a second video that fails before setting script must not keep run-1 script
        yt.script = "run-1 stale script"
        yt.metadata = {"title": "run-1 stale title"}
        with patch.object(yt, "generate_topic", side_effect=RuntimeError("stop_early")):
            with self.assertRaisesRegex(RuntimeError, "stop_early"):
                yt.generate_video(object())

        self.assertEqual(yt.script, "")
        self.assertEqual(yt.metadata, {})

    def test_whisper_stt_creates_mp_dir_uses_contiguous_indices_and_falls_back_on_empty_segments(self):
        from classes.YouTube import YouTube

        with tempfile.TemporaryDirectory() as tmp:
            yt = YouTube.for_local_generation(niche="IT News", language="Korean")
            yt.script = "폴백용 한국어 대본입니다."

            class Seg:
                def __init__(self, start, end, text):
                    self.start = start
                    self.end = end
                    self.text = text

            class FakeWhisperWithBlanks:
                def __init__(self, *_a, **_kw):
                    pass

                def transcribe(self, _audio_path, vad_filter=True):
                    return [Seg(0.0, 1.0, "첫 자막"), Seg(1.0, 2.0, "   "), Seg(2.0, 3.0, "둘째 자막")], None

            class FakeWhisperEmpty:
                def __init__(self, *_a, **_kw):
                    pass

                def transcribe(self, _audio_path, vad_filter=True):
                    return [Seg(0.0, 1.0, "   ")], None

            fake_fw = types.ModuleType("faster_whisper")
            fake_fw.WhisperModel = FakeWhisperWithBlanks

            with patch("classes.YouTube.ROOT_DIR", tmp), patch.dict(sys.modules, {"faster_whisper": fake_fw}):
                srt_path = yt.generate_subtitles_local_whisper("audio.wav")
                content = Path(srt_path).read_text(encoding="utf-8")
                self.assertIn("1\n00:00:00,000 --> 00:00:01,000\n첫 자막", content)
                self.assertIn("2\n00:00:02,000 --> 00:00:03,000\n둘째 자막", content)
                self.assertNotIn("\n3\n", content)

            # Empty STT output must raise so generate_safe_subtitles falls back to script subtitles
            fake_fw.WhisperModel = FakeWhisperEmpty
            with patch("classes.YouTube.ROOT_DIR", tmp), patch.dict(
                sys.modules, {"faster_whisper": fake_fw}
            ), patch.dict(os.environ, {"SHORTS_USE_STT_SUBTITLES": "1"}, clear=True), patch(
                "classes.YouTube.get_stt_provider", return_value="local_whisper"
            ):
                fallback_srt = yt.generate_safe_subtitles("audio.wav", duration_seconds=3.0)
                self.assertIn("폴백용 한국어 대본입니다.", Path(fallback_srt).read_text(encoding="utf-8"))

    def test_safe_video_filename_avoids_windows_reserved_device_names(self):
        from classes.YouTube import YouTube

        yt = YouTube.for_local_generation(niche="IT News", language="Korean")
        for reserved in ("CON", "NUL", "aux", "COM1", "LPT1"):
            with self.subTest(reserved=reserved):
                yt.metadata = {"title": reserved}
                filename = yt._safe_video_filename()
                stem = Path(filename).stem.upper()
                self.assertNotIn(stem, {"CON", "PRN", "AUX", "NUL", "COM1", "LPT1"})

    def test_assemblyai_stt_creates_mp_dir_and_falls_back_on_empty_srt(self):
        from classes.YouTube import YouTube

        with tempfile.TemporaryDirectory() as tmp:
            yt = YouTube.for_local_generation(niche="IT News", language="Korean")
            yt.script = "어셈블리 폴백 한국어 대본입니다."

            class FakeTranscript:
                def __init__(self, srt_text):
                    self._srt_text = srt_text

                def export_subtitles_srt(self):
                    return self._srt_text

            class FakeTranscriber:
                def __init__(self, config=None):
                    self.config = config

                def transcribe(self, _audio_path):
                    return FakeTranscript("   ")

            fake_aai = types.ModuleType("assemblyai")
            fake_aai.settings = types.SimpleNamespace(api_key="")
            fake_aai.TranscriptionConfig = lambda: object()
            fake_aai.Transcriber = FakeTranscriber

            with patch("classes.YouTube.ROOT_DIR", tmp), patch.dict(
                sys.modules, {"assemblyai": fake_aai}
            ), patch.dict(os.environ, {"SHORTS_USE_STT_SUBTITLES": "1"}, clear=True), patch(
                "classes.YouTube.get_stt_provider", return_value="third_party_assemblyai"
            ), patch("classes.YouTube.get_assemblyai_api_key", return_value="fake-key"):
                fallback_srt = yt.generate_safe_subtitles("audio.wav", duration_seconds=3.0)
                self.assertIn("어셈블리 폴백 한국어 대본입니다.", Path(fallback_srt).read_text(encoding="utf-8"))


class VisualsTtsLlmCacheRound2Tests(unittest.TestCase):
    def test_consume_hermes_queued_image_skips_corrupt_file_and_consumes_next_valid_image(self):
        from classes import youtube_visuals

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            queue_dir = tmp_path / "queue"
            queue_dir.mkdir()
            bad_file = queue_dir / "01_corrupt.png"
            good_file = queue_dir / "02_valid.png"
            bad_file.write_bytes(b"not a valid png")
            Image.new("RGB", (1080, 1920), color=(30, 60, 90)).save(good_file)

            images: list[str] = []
            with patch.dict(os.environ, {"HERMES_IMAGE_QUEUE_DIR": str(queue_dir)}), patch.object(
                youtube_visuals, "ROOT_DIR", str(tmp_path)
            ):
                selected = youtube_visuals.consume_hermes_queued_image(images)

            self.assertIsNotNone(selected)
            self.assertEqual(len(images), 1)
            self.assertTrue(Path(selected).exists())
            self.assertFalse(bad_file.exists(), "Corrupt image was left in queue to jam future runs")
            self.assertFalse(good_file.exists())

    def test_generate_hermes_cli_image_resolves_relative_path_against_root_and_handles_bad_timeout_env(self):
        from classes import youtube_visuals

        with tempfile.TemporaryDirectory() as tmp_root, tempfile.TemporaryDirectory() as other_cwd:
            root_path = Path(tmp_root)
            rel_out = Path("generated") / "cli_out.png"
            (root_path / rel_out).parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (1080, 1920), color=(10, 20, 30)).save(root_path / rel_out)

            def fake_run(args, **kwargs):
                self.assertEqual(kwargs.get("timeout"), 600)
                return subprocess.CompletedProcess(args, 0, stdout=f"{rel_out.as_posix()}\n", stderr="")

            old_cwd = os.getcwd()
            os.chdir(other_cwd)
            images: list[str] = []
            try:
                with patch.dict(
                    os.environ,
                    {
                        "HERMES_ENABLE_CLI_IMAGE_GENERATION": "1",
                        "HERMES_IMAGE_TIMEOUT_SECONDS": "not-a-number",
                    },
                ), patch.object(youtube_visuals, "ROOT_DIR", str(root_path)), patch(
                    "classes.youtube_visuals.subprocess.run", side_effect=fake_run
                ):
                    result = youtube_visuals.generate_hermes_cli_image("프롬프트", images)
            finally:
                os.chdir(old_cwd)

            self.assertIsNotNone(result)
            self.assertEqual(len(images), 1)
            self.assertTrue(Path(result).exists())

    def test_tts_silent_accepts_pathlib_path_and_none_text_and_edge_strips_voice(self):
        from classes import Tts as tts_module

        with tempfile.TemporaryDirectory() as tmp:
            text_out_path = Path(tmp) / "silent_text_out.wav"
            none_out_path = Path(tmp) / "silent_none_out.wav"
            with patch.object(tts_module, "get_tts_provider", return_value="silent"):
                tts = tts_module.TTS()
                result_text = tts.synthesize("한국어 테스트 대본입니다.", output_file=text_out_path)
                result_none = tts.synthesize(None, output_file=none_out_path)
            self.assertTrue(text_out_path.exists())
            self.assertGreater(text_out_path.stat().st_size, 44)
            self.assertEqual(Path(result_text), text_out_path)
            self.assertTrue(none_out_path.exists())
            self.assertGreater(none_out_path.stat().st_size, 44)
            self.assertEqual(Path(result_none), none_out_path)

            used_voices = []

            class FakeCommunicate:
                def __init__(self, _text, voice):
                    used_voices.append(voice)

                async def save(self, path):
                    Path(path).write_bytes(b"mp3")

            edge_out = Path(tmp) / "edge_out.wav"
            with patch.object(tts_module, "get_tts_provider", return_value="edge"), patch.object(
                tts_module, "get_tts_voice", return_value="  ko-KR-InJoonNeural  "
            ), patch.dict(
                sys.modules, {"edge_tts": types.SimpleNamespace(Communicate=FakeCommunicate)}
            ), patch.object(
                tts_module, "_convert_audio_to_wav", side_effect=lambda _s, dst: Path(dst).write_bytes(b"wav")
            ):
                edge_tts_obj = tts_module.TTS()
                edge_tts_obj.synthesize("테스트", output_file=edge_out)

            self.assertEqual(used_voices, ["ko-KR-InJoonNeural"])

    def test_llm_provider_and_gemini_image_model_normalization_null_content_and_hermes_errors_replace(self):
        import gemini_image
        import llm_provider

        # 1. models/gemini-* and whitespace-padded model names route to Gemini with clean URL
        captured_urls = []
        fake_resp = Mock()
        fake_resp.raise_for_status = Mock()
        fake_resp.json.return_value = {"candidates": [{"content": {"parts": [{"text": "응답"}]}}]}

        def fake_post(url, **_kwargs):
            captured_urls.append(url)
            return fake_resp

        with patch.object(llm_provider, "get_nanobanana2_api_key", return_value="k"), patch.object(
            llm_provider, "get_nanobanana2_api_base_url", return_value="https://api.example/v1beta"
        ), patch("llm_provider.requests", types.SimpleNamespace(post=fake_post)):
            out1 = llm_provider.generate_text("hi", model_name="models/gemini-2.5-flash")
            out2 = llm_provider.generate_text("hi", model_name="  gemini-2.5-flash  ")

        self.assertEqual(out1, "응답")
        self.assertEqual(out2, "응답")
        self.assertEqual(
            captured_urls,
            [
                "https://api.example/v1beta/models/gemini-2.5-flash:generateContent",
                "https://api.example/v1beta/models/gemini-2.5-flash:generateContent",
            ],
        )

        # 2. Explicit content: null raises clean RuntimeError (not AttributeError) and returns None for image
        null_resp = Mock()
        null_resp.raise_for_status = Mock()
        null_resp.json.return_value = {"candidates": [{"content": None}]}
        with patch.object(llm_provider, "get_nanobanana2_api_key", return_value="k"), patch.object(
            llm_provider, "get_nanobanana2_api_base_url", return_value="https://api.example/v1beta"
        ), patch("llm_provider.requests", types.SimpleNamespace(post=lambda *_a, **_kw: null_resp)):
            with self.assertRaises(RuntimeError):
                llm_provider._generate_text_with_gemini("hi", "gemini-2.5-flash")

        self.assertIsNone(gemini_image.extract_gemini_image_bytes({"candidates": [{"content": None}]}))

        # 3. _run_hermes_chat passes errors="replace" for non-UTF-8 Windows subprocess output
        run_kwargs = {}

        def fake_hermes_run(cmd, **kwargs):
            run_kwargs.update(kwargs)
            return subprocess.CompletedProcess(cmd, 0, stdout="ok", stderr="")

        with patch.object(llm_provider, "get_hermes_model", return_value="m"), patch.object(
            llm_provider, "get_hermes_provider", return_value=""
        ), patch("llm_provider.subprocess.run", side_effect=fake_hermes_run):
            self.assertEqual(llm_provider._run_hermes_chat("hello"), "ok")
        self.assertEqual(run_kwargs.get("errors"), "replace")

        # 4. gemini_image strips leading models/ prefix in endpoint
        img_urls = []
        img_resp = Mock()
        img_resp.raise_for_status = Mock()
        img_resp.json.return_value = {"candidates": []}
        with patch.object(
            gemini_image,
            "requests",
            types.SimpleNamespace(post=lambda url, **_kw: img_urls.append(url) or img_resp),
        ):
            gemini_image.generate_gemini_image_bytes(
                prompt="p",
                api_key="k",
                base_url="https://api.example/v1beta",
                model="models/gemini-3.1-flash-image-preview",
            )
        self.assertEqual(
            img_urls,
            ["https://api.example/v1beta/models/gemini-3.1-flash-image-preview:generateContent"],
        )

    def test_cache_recovers_from_corrupt_or_non_dict_json_files(self):
        import cache

        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(cache, "ROOT_DIR", tmp):
                mp = Path(tmp) / ".mp"
                mp.mkdir()
                (mp / "youtube.json").write_text("{truncated", encoding="utf-8")
                (mp / "afm.json").write_text("[]", encoding="utf-8")
                (mp / "news.json").write_text("", encoding="utf-8")

                self.assertEqual(cache.get_accounts("youtube"), [])
                self.assertEqual(cache.get_products(), [])
                self.assertEqual(cache.get_processed_news_urls(), [])
                self.assertEqual(cache.get_latest_news_candidates(), [])

                cache.mark_news_processed("https://example.com/a")
                self.assertEqual(cache.get_processed_news_urls(), ["https://example.com/a"])


class SchedulerUploadAndAtomicWriteRound2Tests(unittest.TestCase):
    def test_two_hour_job_general_topic_alias_skips_dedicated_product_launch_archive_sources(self):
        job = _load_module_from_path("run_two_hour_short_job_round2", SCRIPTS_DIR / "run_two_hour_short_job.py")
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "archive.sqlite3"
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
            rows = [
                {
                    "id": "launch-only",
                    "title": "새 제품 출시",
                    "url": "https://example.com/launch-only",
                    "source_name": "Google News KR Product Launch Query",
                    "shorts_score": 100,
                    "event_type": "product_launch",
                },
                {
                    "id": "general-it",
                    "title": "GPU 공급망 확대",
                    "url": "https://example.com/general-it",
                    "source_name": "theverge",
                    "shorts_score": 70,
                    "event_type": "market_context",
                },
            ]
            for row in rows:
                con.execute(
                    "INSERT INTO articles VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        row["id"],
                        json.dumps(row),
                        row["title"],
                        row["url"],
                        row["url"],
                        row["source_name"],
                        row["shorts_score"],
                        row["event_type"],
                        "pc_chip_device",
                        "2026-06-09T00:00:00Z",
                        "2026-06-09T00:00:00Z",
                        "2026-06-09T00:00:00Z",
                        "not_generated",
                    ),
                )
            con.commit()
            con.close()

            with patch.object(job, "ARCHIVE_DB", db_path):
                candidates = job._archive_fallback_candidates(10, "general", set(), set(), [])

        self.assertEqual([item["id"] for item in candidates], ["general-it"])

    def test_two_hour_job_lock_missing_started_at_uses_mtime_and_release_handles_non_dict_lock(self):
        job = _load_module_from_path("run_two_hour_short_job_round2_lock", SCRIPTS_DIR / "run_two_hour_short_job.py")
        with tempfile.TemporaryDirectory() as tmp:
            job_dir = Path(tmp)
            lock_file = job_dir / "run.lock"
            # Freshly written lock without started_at must NOT be treated as epoch-0 stale
            lock_file.write_text(json.dumps({"pid": 99999}), encoding="utf-8")

            with patch.object(job, "JOB_DIR", job_dir), patch.object(job, "LOCK_FILE", lock_file):
                self.assertFalse(
                    job.acquire_lock(lock_ttl_minutes=10),
                    "Fresh lock file lacking started_at was mistakenly treated as stale",
                )

                # release_lock must not crash when lock file was overwritten with non-dict JSON
                job._LOCK_OWNER_TOKEN = "our-token"
                lock_file.write_text("[]", encoding="utf-8")
                job.release_lock()
                self.assertIsNone(job._LOCK_OWNER_TOKEN)
                self.assertTrue(lock_file.exists())

    def test_two_hour_job_empty_visibility_env_defaults_to_unlisted(self):
        job = _load_module_from_path("run_two_hour_short_job_round2_vis", SCRIPTS_DIR / "run_two_hour_short_job.py")
        with tempfile.TemporaryDirectory() as tmp:
            job_dir = Path(tmp)
            with patch.object(job, "JOB_DIR", job_dir), patch.object(job, "LOG_DIR", job_dir / "logs"), patch.object(
                job, "SCREEN_DIR", job_dir / "screens"
            ), patch.object(
                job, "select_next_article", return_value={"title": "GPU 뉴스", "url": "https://example.com/gpu"}
            ), patch.dict(
                os.environ,
                {"SHORTS_JOB_VISIBILITY": "", "SHORTS_JOB_DRY_RUN": "1"},
                clear=False,
            ):
                exit_code = job.run_job()
        self.assertEqual(exit_code, 0)

    def test_batch_upload_handles_null_metadata_and_uploader_rejects_empty_or_directory_video_path(self):
        import youtube_api_batch_upload
        from youtube_api import uploader

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            # 1. uploader.upload_video must reject "" and directory paths before OAuth
            with self.assertRaises(FileNotFoundError):
                uploader.upload_video("", title="정상 제목", youtube_service=object())
            with self.assertRaises(FileNotFoundError):
                uploader.upload_video(str(tmp_path), title="정상 제목", youtube_service=object())

            # 2. batch upload handles explicit metadata: null and video_path: null on quality-failed item
            video = tmp_path / "video.mp4"
            video.write_bytes(b"mp4")
            manifest = tmp_path / "manifest.json"
            output = tmp_path / "out.json"
            history = tmp_path / "history.json"
            lock = tmp_path / "history.lock"
            manifest.write_text(
                json.dumps(
                    [
                        {
                            "rank": 1,
                            "video_path": None,
                            "article_title": "Failed item with null video_path",
                            "article_url": "https://example.com/null-video",
                            "metadata": None,
                            "overall_quality_pass": False,
                            "review_quality_pass": False,
                        },
                        {
                            "rank": 2,
                            "video_path": str(video),
                            "article_title": "Valid item with null metadata",
                            "article_url": "https://example.com/null-meta",
                            "metadata": None,
                            "overall_quality_pass": True,
                        },
                    ]
                ),
                encoding="utf-8",
            )

            with patch.object(youtube_api_batch_upload, "UPLOAD_HISTORY", history), patch.object(
                youtube_api_batch_upload, "UPLOAD_HISTORY_LOCK", lock
            ), patch.object(
                youtube_api_batch_upload, "get_youtube_channel_config", return_value={"id": ""}
            ), patch.object(
                youtube_api_batch_upload,
                "upload_video",
                return_value={
                    "title": "Valid item with null metadata",
                    "description": "",
                    "visibility": "unlisted",
                    "video_id": "v2",
                    "uploaded_url": "https://youtu.be/v2",
                },
            ) as mock_upload:
                results = youtube_api_batch_upload.upload_manifest_with_api(
                    source_manifest=manifest,
                    output_manifest=output,
                    visibility="unlisted",
                    update_history=True,
                    update_archive=False,
                    start_label="START",
                    done_label="DONE",
                )

            self.assertEqual(len(results), 2)
            self.assertTrue(results[0]["skipped"])
            self.assertEqual(results[1]["video_id"], "v2")
            mock_upload.assert_called_once()

    def test_atomic_write_json_is_thread_safe_and_cleans_temp_file_on_failure(self):
        from news.duplicate_guard import atomic_write_json

        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "state.json"

            # 1. Failed os.replace must clean up temp file
            with patch("news.duplicate_guard.os.replace", side_effect=OSError("replace failed")):
                with self.assertRaises(OSError):
                    atomic_write_json(target, {"a": 1})
            leftover = list(Path(tmp).glob("*.tmp"))
            self.assertEqual(leftover, [], f"Leftover temp files after failed replace: {leftover}")

            # 2. Concurrent threads writing the same target must not collide on PID-only temp filename
            errors: list[BaseException] = []

            def worker(idx: int) -> None:
                try:
                    for step in range(5):
                        atomic_write_json(target, {"worker": idx, "step": step})
                except BaseException as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=15)

            self.assertFalse(
                any(t.is_alive() for t in threads),
                "Concurrent atomic_write_json workers did not finish in time",
            )
            self.assertEqual(errors, [], f"Concurrent atomic_write_json failed: {errors}")
            self.assertEqual(list(Path(tmp).glob("*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
