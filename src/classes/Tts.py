import asyncio
import concurrent.futures
import os
import struct
import subprocess
import tempfile
import wave
from pathlib import Path

from config import ROOT_DIR, get_tts_provider, get_tts_voice

KITTEN_MODEL = "KittenML/kitten-tts-mini-0.8"
KITTEN_SAMPLE_RATE = 24000
EDGE_DEFAULT_VOICE = "ko-KR-SunHiNeural"


EDGE_TTS_TIMEOUT_SECONDS = 180


def _run_async(coro, timeout: float | None = EDGE_TTS_TIMEOUT_SECONDS):
    """Run an async coroutine from sync code with a bounded timeout."""
    async def _bounded():
        if timeout is not None and timeout > 0:
            return await asyncio.wait_for(coro, timeout=timeout)
        return await coro

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(_bounded())

    # An event loop is already running on this thread; run the coroutine on a fresh loop in a worker thread.
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        return executor.submit(asyncio.run, _bounded()).result()


class _FfmpegCalledProcessError(subprocess.CalledProcessError):
    """CalledProcessError whose string representation includes the ffmpeg stderr tail."""

    def __str__(self) -> str:
        base = super().__str__()
        tail = (self.stderr or "").strip()[-500:]
        return f"{base} stderr: {tail}" if tail else base


def _remove_file_quietly(path: str) -> None:
    try:
        Path(path).unlink(missing_ok=True)
    except OSError:
        pass


def _convert_audio_to_wav(source_path: str, output_file: str) -> None:
    """Convert provider audio output to a PCM WAV file using imageio-ffmpeg's bundled ffmpeg."""
    try:
        import imageio_ffmpeg

        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        ffmpeg = "ffmpeg"

    abs_source = os.path.abspath(os.fspath(source_path))
    abs_output = os.path.abspath(os.fspath(output_file))
    try:
        subprocess.run(
            [
                ffmpeg,
                "-y",
                "-i",
                abs_source,
                "-ac",
                "1",
                "-ar",
                str(KITTEN_SAMPLE_RATE),
                "-acodec",
                "pcm_s16le",
                abs_output,
            ],
            check=True,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
    except FileNotFoundError as exc:
        _remove_file_quietly(abs_output)
        raise RuntimeError(
            "ffmpeg executable was not found. Install 'imageio-ffmpeg' or add ffmpeg to PATH."
        ) from exc
    except subprocess.TimeoutExpired:
        _remove_file_quietly(abs_output)
        raise
    except subprocess.CalledProcessError as exc:
        _remove_file_quietly(abs_output)
        stderr_tail = (exc.stderr or "").strip()[-500:]
        raise _FfmpegCalledProcessError(
            exc.returncode,
            exc.cmd,
            output=exc.output,
            stderr=stderr_tail,
        ) from exc


class TTS:
    def __init__(self) -> None:
        self._provider = str(get_tts_provider() or "edge").strip().lower() or "edge"
        self._voice = get_tts_voice()
        self._model = None

        if self._provider == "kitten":
            from kittentts import KittenTTS as KittenModel

            self._model = KittenModel(KITTEN_MODEL)
        elif self._provider not in {"silent", "edge"}:
            raise ValueError(
                f"Unsupported TTS provider '{self._provider}'. Expected 'kitten', 'edge', or 'silent'."
            )

    def synthesize(self, text, output_file=None):
        if output_file is None:
            output_file = os.path.join(ROOT_DIR, ".mp", "audio.wav")
        output_path = os.fspath(output_file)
        output_dir = os.path.dirname(output_path)
        if output_dir:
            os.makedirs(output_dir, exist_ok=True)

        if self._provider == "silent":
            return self._synthesize_silent(text, output_path)

        if self._provider == "edge":
            return self._synthesize_edge(text, output_path)

        import soundfile as sf

        voice = str(self._voice or "").strip()
        audio = self._model.generate(str(text or ""), voice=voice)
        sf.write(output_path, audio, KITTEN_SAMPLE_RATE)
        return output_path

    def _synthesize_silent(self, text, output_file):
        # Useful for smoke tests when KittenTTS and its heavy dependency chain are not installed.
        # Keep duration long enough for MoviePy/STT code paths to receive a valid non-empty WAV.
        output_path = os.fspath(output_file)
        duration_seconds = max(1.0, min(10.0, len(str(text or "")) / 12.0))
        frame_count = int(KITTEN_SAMPLE_RATE * duration_seconds)
        silence_frame = struct.pack("<h", 0)

        with wave.open(output_path, "wb") as wav_file:
            wav_file.setnchannels(1)
            wav_file.setsampwidth(2)
            wav_file.setframerate(KITTEN_SAMPLE_RATE)
            wav_file.writeframes(silence_frame * frame_count)

        return output_path

    def _synthesize_edge(self, text, output_file):
        """Generate Korean speech via Microsoft Edge TTS and convert it to WAV for MoviePy."""
        cleaned_text = str(text or "").strip()
        if not cleaned_text:
            raise ValueError("Cannot synthesize empty text with Edge TTS.")

        try:
            import edge_tts
        except ImportError as exc:
            raise ImportError(
                "edge-tts is required for tts_provider='edge'. Install it with: python -m pip install edge-tts"
            ) from exc

        output_path = os.fspath(output_file)
        voice = str(self._voice or "").strip() or EDGE_DEFAULT_VOICE
        if not voice.startswith("ko-"):
            voice = EDGE_DEFAULT_VOICE

        with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tmp:
            mp3_path = tmp.name

        try:
            communicate = edge_tts.Communicate(cleaned_text, voice)
            _run_async(communicate.save(mp3_path))
            mp3_file = Path(mp3_path)
            if not mp3_file.is_file() or mp3_file.stat().st_size <= 0:
                raise RuntimeError(
                    f"Edge TTS did not produce audio output for voice '{voice}'."
                )
            _convert_audio_to_wav(mp3_path, output_path)
        finally:
            _remove_file_quietly(mp3_path)

        return output_path
