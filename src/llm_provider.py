from collections.abc import Mapping
import os
import re
import shutil
import subprocess
from urllib.parse import urlparse

try:
    import ollama
except ImportError:
    ollama = None

try:
    import requests
except ModuleNotFoundError:
    requests = None

from config import get_nanobanana2_api_base_url
from config import get_nanobanana2_api_key
from config import get_hermes_model
from config import get_hermes_provider
from config import get_ollama_base_url
from config import get_text_provider
from utils import DEFAULT_MAX_HTTP_BYTES, safe_http_request, validate_public_http_url

_GEMINI_MODEL_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_selected_model: str | None = None


def _client():
    if ollama is None:
        raise RuntimeError(
            "The 'ollama' Python package is not installed. Install dependencies to use local LLM features."
        )
    return ollama.Client(host=get_ollama_base_url())


def list_models() -> list[str]:
    """
    Lists all models available on the local Ollama server.

    Returns:
        models (list[str]): Sorted list of model names.
    """
    response = _client().list()
    return sorted(m.model for m in response.models)


def select_model(model: str) -> None:
    """
    Sets the model to use for all subsequent generate_text calls.

    Args:
        model (str): An Ollama model name (must be already pulled).
    """
    global _selected_model
    _selected_model = model


def get_active_model() -> str | None:
    """
    Returns the currently selected model, or None if none has been selected.
    """
    return _selected_model


def _normalize_gemini_model(model_name: str | None) -> str:
    """Strip whitespace and an optional leading models/ prefix."""
    raw = str(model_name or "").strip()
    if raw.lower().startswith("models/"):
        raw = raw.split("/", 1)[1].strip()
    return raw


def _is_gemini_model(model_name: str | None) -> bool:
    """
    Returns True when the model should be routed to Google's Gemini API.
    """
    return _normalize_gemini_model(model_name).lower().startswith("gemini")


def _is_hermes_model(model_name: str | None) -> bool:
    """Returns True when the model should be routed through Hermes CLI."""
    normalized = str(model_name or "").strip().lower()
    return normalized == "hermes" or normalized.startswith("hermes:")


def _normalize_hermes_model(model_name: str | None) -> str:
    """Strip the optional hermes: prefix and fall back to configured Hermes model."""
    raw = str(model_name or "").strip()
    if raw.lower().startswith("hermes:"):
        raw = raw.split(":", 1)[1].strip()
    if not raw or raw.lower() == "hermes":
        return get_hermes_model()
    return raw


def _clean_hermes_cli_stdout(stdout: str) -> str:
    """Remove Hermes CLI diagnostic warnings from text-generation output."""
    lines = []
    for line in str(stdout or "").splitlines():
        stripped = line.strip()
        if stripped.startswith("Warning: Unknown toolsets:"):
            continue
        lines.append(line)
    return "\n".join(lines).strip()


def _run_hermes_chat(prompt: str, model_name: str | None = None) -> str:
    """Generate text via Hermes CLI single-query mode."""
    raw_cmd = os.environ.get("HERMES_CLI", "hermes").strip() or "hermes"
    hermes_cmd = shutil.which(raw_cmd) or raw_cmd
    if os.name == "nt" and os.path.splitext(hermes_cmd)[1].lower() in {".cmd", ".bat"}:
        raise RuntimeError(
            "Refusing Windows batch shim (.cmd/.bat) for Hermes CLI to prevent cmd.exe "
            "argument injection; set HERMES_CLI to a native executable (.exe)."
        )
    command = [hermes_cmd, "chat", "-q", prompt, "--quiet"]
    model = _normalize_hermes_model(model_name)
    if model:
        if model.startswith("-"):
            raise ValueError(f"Invalid Hermes model name: {model!r}")
        command.extend(["--model", model])
    provider = get_hermes_provider()
    if provider:
        if str(provider).strip().startswith("-"):
            raise ValueError(f"Invalid Hermes provider name: {provider!r}")
        command.extend(["--provider", provider])

    completed = subprocess.run(
        command,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        timeout=300,
        check=False,
    )
    if completed.returncode != 0:
        stderr = str(completed.stderr or "").strip()
        stdout = str(completed.stdout or "").strip()
        detail = stderr or stdout or f"exit code {completed.returncode}"
        raise RuntimeError(f"Hermes text generation failed: {detail}")

    response = _clean_hermes_cli_stdout(completed.stdout)
    if not response:
        raise RuntimeError("Hermes text generation returned an empty response.")
    return response


def _validate_gemini_model_name(model_name: str | None) -> str:
    """Normalize and validate a Gemini model identifier before URL interpolation."""
    normalized = _normalize_gemini_model(model_name)
    if (
        not normalized
        or ".." in normalized
        or normalized.startswith(".")
        or not _GEMINI_MODEL_RE.fullmatch(normalized)
    ):
        raise ValueError(f"Invalid Gemini model name: {model_name!r}")
    return normalized


def _generate_text_with_gemini(prompt: str, model_name: str) -> str:
    """
    Generates text using the Google Generative Language API.

    Args:
        prompt (str): User prompt
        model_name (str): Gemini model name

    Returns:
        response (str): Generated text
    """
    api_key = get_nanobanana2_api_key()
    if not api_key:
        raise RuntimeError(
            "No Google API key configured. Set 'nanobanana2_api_key' or 'GEMINI_API_KEY'."
        )

    global requests
    if requests is None:
        import requests as requests_module
        requests = requests_module

    raw_base_url = get_nanobanana2_api_base_url()
    base_url = validate_public_http_url(raw_base_url, resolve_dns=False)
    parsed_base = urlparse(base_url)
    if (
        parsed_base.scheme.lower() != "https"
        or parsed_base.query
        or parsed_base.fragment
        or "?" in base_url
        or "#" in base_url
    ):
        raise ValueError(
            f"Gemini API base_url must use https without query or fragment: {raw_base_url!r}"
        )
    base_url = base_url.rstrip("/")
    normalized_model = _validate_gemini_model_name(model_name)
    endpoint = f"{base_url}/models/{normalized_model}:generateContent"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.7,
        },
    }

    response = safe_http_request(
        "POST",
        endpoint,
        headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
        json=payload,
        timeout=180,
        max_bytes=DEFAULT_MAX_HTTP_BYTES,
        requester=requests.post,
    )
    status_code = getattr(response, "status_code", None)
    if isinstance(status_code, int) and 300 <= status_code < 400:
        raise RuntimeError(
            f"Refusing redirect response ({status_code}) from Gemini API"
        )
    response.raise_for_status()
    try:
        body = response.json()
    except ValueError as exc:
        raise RuntimeError(f"Gemini returned invalid JSON payload: {exc}") from exc
    if not isinstance(body, dict):
        raise RuntimeError(f"Gemini returned an unexpected JSON payload: {body!r}")

    candidates = body.get("candidates")
    if not isinstance(candidates, list):
        candidates = []

    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        content = candidate.get("content")
        if not isinstance(content, dict):
            continue
        parts = content.get("parts")
        if not isinstance(parts, list):
            continue
        answer_texts = [
            part["text"]
            for part in parts
            if isinstance(part, dict)
            and not part.get("thought")
            and isinstance(part.get("text"), str)
            and part["text"].strip()
        ]
        joined = "".join(answer_texts).strip()
        if joined:
            return joined
        fallback_texts = [
            part["text"]
            for part in parts
            if isinstance(part, dict)
            and isinstance(part.get("text"), str)
            and part["text"].strip()
        ]
        fallback = "".join(fallback_texts).strip()
        if fallback:
            return fallback

    raise RuntimeError(f"Gemini did not return a text response. Response: {body}")


def generate_text(prompt: str, model_name: str = None) -> str:
    """
    Generates text using the local Ollama server.

    Args:
        prompt (str): User prompt
        model_name (str): Optional model name override

    Returns:
        response (str): Generated text
    """
    model = str(model_name or "").strip() or str(_selected_model or "").strip()
    if get_text_provider() == "hermes" and not model:
        model = f"hermes:{get_hermes_model()}"
    if not model:
        raise RuntimeError(
            "No text model selected. Call select_model() first or pass model_name."
        )

    if _is_hermes_model(model):
        return _run_hermes_chat(prompt, model_name=_normalize_hermes_model(model)).strip()

    if _is_gemini_model(model):
        return _generate_text_with_gemini(prompt, _normalize_gemini_model(model))

    response = _client().chat(
        model=model,
        messages=[{"role": "user", "content": prompt}],
    )
    message = (
        response.get("message")
        if isinstance(response, Mapping)
        else getattr(response, "message", None)
    )
    content = (
        message.get("content")
        if isinstance(message, Mapping)
        else getattr(message, "content", None)
    )
    text = content.strip() if isinstance(content, str) else ""
    if not text:
        raise RuntimeError("Ollama returned an empty response.")
    return text
