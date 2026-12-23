#!/usr/bin/env python3
import json
import os
import shutil
import subprocess
import sys
from typing import Tuple

try:
    import requests
except ModuleNotFoundError:
    requests = None


ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(ROOT_DIR, "config.json")
SRC_DIR = os.path.join(ROOT_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from config import (  # noqa: E402
    get_hermes_model,
    get_hermes_provider,
    get_image_provider,
    get_nanobanana2_api_base_url,
    get_nanobanana2_api_key,
    get_ollama_base_url,
    get_ollama_model,
    get_stt_provider,
    get_text_provider,
    get_tts_provider,
    load_env_file,
)
import llm_provider  # noqa: E402
import utils  # noqa: E402

MAX_PREFLIGHT_RESPONSE_BYTES = 1024 * 1024  # 1 MiB


def ok(msg: str) -> None:
    print(f"[OK] {msg}")


def warn(msg: str) -> None:
    print(f"[WARN] {msg}")


def fail(msg: str) -> None:
    print(f"[FAIL] {msg}")


def _fetch_bounded_response(
    url: str,
    timeout: int = 3,
    *,
    allow_private: bool = False,
    max_bytes: int = MAX_PREFLIGHT_RESPONSE_BYTES,
) -> Tuple[int, bytes]:
    if requests is None:
        raise RuntimeError("requests is not installed")

    response = utils.safe_http_request(
        "GET",
        url,
        requester=requests.get,
        timeout=timeout,
        max_bytes=max_bytes,
        allow_private=allow_private,
    )
    try:
        status_code = int(response.status_code)
        if 300 <= status_code < 400:
            raise ValueError(
                f"Preflight request received unexpected redirect HTTP {status_code}"
            )
        raw_content = getattr(response, "content", None)
        if isinstance(raw_content, (bytes, bytearray)):
            body = bytes(raw_content)
        else:
            raw_text = getattr(response, "text", "")
            body = raw_text.encode("utf-8") if isinstance(raw_text, str) else b""
        return status_code, body
    finally:
        utils._safe_close(response)


def check_url(
    url: str,
    timeout: int = 3,
    *,
    allow_private: bool = False,
    max_bytes: int = MAX_PREFLIGHT_RESPONSE_BYTES,
) -> Tuple[bool, str]:
    if requests is None:
        return False, "requests is not installed"

    try:
        status_code, _body = _fetch_bounded_response(
            url,
            timeout=timeout,
            allow_private=allow_private,
            max_bytes=max_bytes,
        )
        return True, f"HTTP {status_code}"
    except Exception as exc:
        return False, str(exc)


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    load_env_file(os.path.join(ROOT_DIR, ".env"))

    if not os.path.exists(CONFIG_PATH):
        fail(f"Missing config file: {CONFIG_PATH}")
        return 1

    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        fail(f"Failed to read config file {CONFIG_PATH}: {exc}")
        return 1

    if not isinstance(cfg, dict):
        fail(f"Config file must contain a JSON object: {CONFIG_PATH}")
        return 1

    failures = 0

    # Use the same getters as the application so .env overrides and config.json
    # fallbacks are diagnosed exactly as they will run.
    stt_provider = get_stt_provider().lower()
    image_provider = get_image_provider().lower()
    text_provider = get_text_provider().lower()
    configured_text_model = str(get_ollama_model()).strip()
    hermes_model = get_hermes_model()
    hermes_provider = get_hermes_provider()
    api_key = get_nanobanana2_api_key()
    using_gemini_text = (
        text_provider == "gemini"
        or llm_provider._is_gemini_model(configured_text_model)
    )

    ok(f"stt_provider={stt_provider}")

    imagemagick_path = cfg.get("imagemagick_path", "")
    if imagemagick_path and os.path.exists(imagemagick_path):
        ok(f"optional imagemagick_path exists: {imagemagick_path}")
    elif imagemagick_path:
        warn(f"optional imagemagick_path does not exist: {imagemagick_path}")
    else:
        ok("ImageMagick is optional; current subtitle/title rendering uses Pillow")

    firefox_profile = cfg.get("firefox_profile", "")
    if firefox_profile:
        if os.path.isdir(firefox_profile):
            ok(f"firefox_profile exists: {firefox_profile}")
        else:
            warn(f"firefox_profile does not exist: {firefox_profile}")
    else:
        warn("firefox_profile is empty. Twitter/YouTube automation requires this.")

    # Text generation provider
    if text_provider == "hermes":
        try:
            command = ["hermes", "chat", "-q", "Reply with OK only.", "--quiet", "--model", hermes_model]
            raw_cmd = os.environ.get("HERMES_CLI", "hermes").strip() or "hermes"
            hermes_cmd = shutil.which(raw_cmd) or raw_cmd
            if os.name == "nt" and os.path.splitext(hermes_cmd)[1].lower() in {".cmd", ".bat"}:
                fail(
                    "Refusing Windows batch shim (.cmd/.bat) for Hermes CLI to prevent cmd.exe "
                    "argument injection; set HERMES_CLI to a native executable (.exe)."
                )
                failures += 1
            else:
                command[0] = hermes_cmd
                if hermes_provider:
                    command.extend(["--provider", hermes_provider])

                completed = subprocess.run(
                    command,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=90,
                    check=False,
                )
                if completed.returncode == 0 and completed.stdout.strip():
                    ok(f"Hermes text provider selected; Hermes CLI responded with model {hermes_model}")
                else:
                    detail = completed.stderr.strip() or completed.stdout.strip() or f"exit code {completed.returncode}"
                    fail(f"Hermes text provider selected but Hermes CLI failed: {detail}")
                    failures += 1
        except Exception as exc:
            fail(f"Hermes text provider selected but Hermes CLI could not run: {exc}")
            failures += 1
    elif using_gemini_text:
        if not str(api_key or "").strip():
            fail("Gemini text provider selected but GEMINI_API_KEY / GOOGLE_API_KEY is empty")
            failures += 1
        else:
            ok(f"text model uses Google Gemini: {configured_text_model}")
    else:
        base = get_ollama_base_url().rstrip("/")
        tags_url = f"{base}/api/tags"
        try:
            status_code, body = _fetch_bounded_response(
                tags_url,
                timeout=5,
                allow_private=True,
                max_bytes=MAX_PREFLIGHT_RESPONSE_BYTES,
            )
            if not (200 <= status_code < 300):
                fail(f"Ollama returned unexpected HTTP {status_code} at {tags_url}")
                failures += 1
            else:
                ok(f"Ollama reachable at {base} (HTTP {status_code})")
                try:
                    tags = json.loads(body.decode("utf-8", errors="replace"))
                    models = [m.get("name") for m in tags.get("models", []) if isinstance(m, dict) and m.get("name")]
                    if models:
                        ok(f"Ollama models available: {', '.join(models[:10])}")
                    else:
                        warn("No models found on Ollama. Pull a model first (e.g. 'ollama pull llama3.2:3b').")
                except Exception as exc:
                    warn(f"Could not validate Ollama model list: {exc}")
        except Exception as exc:
            fail(f"Ollama is not reachable at {base}: {exc}")
            failures += 1

    # Nano Banana 2 (image generation)
    nb2_base = get_nanobanana2_api_base_url().rstrip("/")
    if image_provider == "hermes":
        ok("Hermes image provider selected; Gemini image API key is not required")
    elif image_provider == "placeholder":
        ok("Placeholder image provider selected; external image API key is not required")
    elif api_key:
        ok("nanobanana2_api_key is set")
    else:
        fail("nanobanana2_api_key is empty (and GEMINI_API_KEY is not set)")
        failures += 1

    if image_provider in {"hermes", "placeholder"}:
        ok(f"Skipping Nano Banana 2 reachability check for {image_provider} image provider")
    else:
        reachable, detail = check_url(nb2_base, timeout=8, allow_private=False)
        if not reachable:
            warn(f"Nano Banana 2 base URL could not be reached: {detail}")
        else:
            ok(f"Nano Banana 2 base URL reachable: {nb2_base}")

    if stt_provider == "local_whisper":
        try:
            import faster_whisper  # noqa: F401

            ok("faster-whisper is installed")
        except Exception as exc:
            fail(f"faster-whisper is not importable: {exc}")
            failures += 1

    # Lightweight warning-only runtime media checks
    songs_dir = os.path.join(ROOT_DIR, "Songs")
    song_files = utils._list_song_files(songs_dir)
    if song_files:
        ok(f"Songs directory has {len(song_files)} audio file(s)")
    else:
        warn("Songs/ has no audio files (.mp3, .wav, .m4a, .aac, .ogg, .flac); video combining requires background music.")

    ffmpeg_exe = None
    try:
        import imageio_ffmpeg

        ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        ffmpeg_exe = shutil.which("ffmpeg")
    if ffmpeg_exe:
        ok(f"ffmpeg executable available: {ffmpeg_exe}")
    else:
        warn("ffmpeg executable not found via imageio-ffmpeg or PATH.")

    tts_provider = str(get_tts_provider() or "edge").strip().lower() or "edge"
    if tts_provider == "edge":
        try:
            import edge_tts  # noqa: F401

            ok("edge-tts is installed")
        except Exception as exc:
            warn(f"tts_provider='edge' but edge-tts is not importable: {exc}")

    if failures:
        print("")
        print(f"Preflight completed with {failures} blocking issue(s).")
        return 1

    print("")
    print("Preflight passed. Local setup looks ready.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
