import dataclasses
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from classes import youtube_composer  # noqa: E402
from classes import youtube_content  # noqa: E402
from classes import youtube_review  # noqa: E402
from classes import youtube_visuals  # noqa: E402


@dataclasses.dataclass
class _DummyArticle:
    title: str = "Test"


class Round11MediaAndReviewTests(unittest.TestCase):
    def test_clean_metadata_title_preserves_prefix_and_suffix_brackets(self):
        self.assertEqual(
            youtube_content.clean_metadata_title("[속보] 갤럭시 S26 출시"),
            "[속보] 갤럭시 S26 출시",
        )
        self.assertEqual(
            youtube_content.clean_metadata_title("갤럭시 S26 출시 (핵심 정리)"),
            "갤럭시 S26 출시 (핵심 정리)",
        )
        self.assertEqual(
            youtube_content.clean_metadata_title('"[속보] 갤럭시 S26 출시 (핵심 정리)"'),
            "[속보] 갤럭시 S26 출시 (핵심 정리)",
        )
        self.assertEqual(
            youtube_content.clean_metadata_title("[갤럭시 S26 출시]"),
            "갤럭시 S26 출시",
        )
        self.assertEqual(
            youtube_content.clean_metadata_title("[속보] 갤럭시 S26 출시 [단독]"),
            "[속보] 갤럭시 S26 출시 [단독]",
        )

    def test_clean_generated_korean_text_preserves_year_prefix_while_stripping_list_numbers(self):
        self.assertEqual(
            youtube_content.clean_generated_korean_text("2026. 1월 출시된 새 칩셋입니다."),
            "2026. 1월 출시된 새 칩셋입니다.",
        )
        self.assertEqual(
            youtube_content.clean_generated_korean_text("1. 첫 항목\n2) 둘째 항목"),
            "첫 항목 둘째 항목",
        )

    def test_normalize_news_article_rejects_dataclass_type(self):
        with self.assertRaisesRegex(TypeError, "dict or dataclass-compatible"):
            youtube_content.normalize_news_article(_DummyArticle)

    def test_subtitle_artifact_quality_warns_on_stat_oserror_and_deduplicates_warnings(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            srt_path = Path(tmpdir) / "bad.srt"
            srt_path.write_text(
                "1\n00:00:02,000 --> 00:00:01,000\n하나\n\n"
                "2\n00:00:04,000 --> 00:00:03,000\n둘\n",
                encoding="utf-8",
            )
            fields = youtube_review.build_structure_quality_fields(
                metadata={"title": "정상 제목입니다"},
                script="이것은 충분히 긴 한국어 나레이션 대본입니다. 첫 번째 문장은 핵심 발표를 정리합니다. 두 번째 문장은 왜 중요한지 맥락을 설명합니다. 세 번째 문장은 실제 사용자가 체감할 변화를 짚습니다. 네 번째 문장은 앞으로의 전망을 간단히 정리합니다.",
                images=[],
                image_prompts=["a", "b"],
                subtitle_path=str(srt_path),
                duration=10.0,
            )
            self.assertEqual(
                fields["structure_warnings"].count("structure_subtitle_timestamp_invalid"),
                1,
            )

            real_stat = Path.stat

            def failing_stat(self, *args, **kwargs):
                if self == srt_path:
                    raise OSError("permission denied")
                return real_stat(self, *args, **kwargs)

            with patch.object(Path, "exists", return_value=True), patch.object(
                Path, "stat", failing_stat
            ):
                sub_q = youtube_review._subtitle_artifact_quality(str(srt_path))
            self.assertIn("structure_subtitle_file_unreadable", sub_q["warnings"])

    def test_video_quality_warnings_rejects_nan_duration_and_fps(self):
        warnings = youtube_review._video_quality_warnings(
            duration=float("nan"),
            size=[1080, 1920],
            fps=float("nan"),
            file_size_bytes=500_000,
        )
        self.assertIn("video_duration_missing", warnings)
        self.assertIn("video_fps_missing", warnings)

    def test_extract_video_review_frame_cleans_temp_copy_even_if_clip_close_raises(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            video_path = tmp / "sample.mp4"
            video_path.write_bytes(b"mp4")
            temp_copy = tmp / "ascii-copy.mp4"
            temp_copy.write_bytes(b"mp4")
            out_dir = tmp / "out"

            bad_clip = MagicMock()
            bad_clip.duration = 0.0
            bad_clip.size = [1080, 1920]
            bad_clip.fps = 30.0
            bad_clip.audio = None
            bad_clip.save_frame.side_effect = RuntimeError("decode failed")
            bad_clip.close.side_effect = RuntimeError("close failed")

            with patch.object(
                youtube_review, "_open_video_clip", return_value=(bad_clip, temp_copy)
            ):
                with self.assertRaises(RuntimeError):
                    youtube_review.extract_video_review_frame(video_path, out_dir / "frame.png")

            self.assertFalse(temp_copy.exists())

    def test_composer_guards_invalid_durations_and_explicit_zero_target_peak(self):
        for bad_dur in (None, 0.0, -1.0, float("nan"), float("inf"), True):
            with self.assertRaises(ValueError):
                youtube_composer.create_image_sequence(["a.png"], bad_dur)

        for bad_bg_dur in (None, 0.0, -2.0, float("nan"), float("inf"), True):
            fake_bg = MagicMock()
            fake_bg.duration = bad_bg_dur
            with self.assertRaises(ValueError):
                youtube_composer.prepare_background_music(fake_bg, duration=5.0, audio_fps=44100)

        nan_audio = MagicMock()
        nan_audio.duration = float("nan")
        self.assertEqual(youtube_composer._audio_peak_level(nan_audio), 0.0)

        fake_clip = MagicMock()
        fake_clip.fx.return_value = "attenuated"
        with patch.object(youtube_composer, "_audio_peak_level", return_value=0.5):
            result = youtube_composer.limit_audio_peak(fake_clip, target_peak=0.0)
        self.assertEqual(result, "attenuated")
        # 0.0 clamps to 0.05 (gain = 0.05 / 0.5 = 0.1), not DEFAULT_FINAL_AUDIO_TARGET_PEAK (0.96)
        self.assertAlmostEqual(fake_clip.fx.call_args.args[1], 0.1)

    def test_consume_hermes_queued_image_overwrites_existing_corrupt_quarantine(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            queue_dir = Path(tmpdir) / "queue"
            queue_dir.mkdir(parents=True)
            bad_img = queue_dir / "bad.png"
            bad_img.write_bytes(b"new-corrupt-bytes")
            existing_corrupt = queue_dir / "bad.png.corrupt"
            existing_corrupt.write_bytes(b"old-corrupt-bytes")

            with patch.dict(os.environ, {"HERMES_IMAGE_QUEUE_DIR": str(queue_dir)}, clear=False):
                consumed = youtube_visuals.consume_hermes_queued_image([])

            self.assertIsNone(consumed)
            self.assertFalse(bad_img.exists())
            self.assertEqual(existing_corrupt.read_bytes(), b"new-corrupt-bytes")


if __name__ == "__main__":
    unittest.main()
