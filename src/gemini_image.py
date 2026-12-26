from __future__ import annotations

import base64
import re
from urllib.parse import urlparse

from utils import DEFAULT_MAX_HTTP_BYTES, safe_http_request, validate_public_http_url

try:
    import requests
except ModuleNotFoundError:  # Allows pure payload/response parsing tests without optional HTTP dependency.
    requests = None

_GEMINI_MODEL_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def _validate_gemini_model_name(model: str) -> str:
    normalized = str(model or "").strip()
    if normalized.lower().startswith("models/"):
        normalized = normalized.split("/", 1)[1].strip()
    if (
        not normalized
        or ".." in normalized
        or normalized.startswith(".")
        or not _GEMINI_MODEL_RE.fullmatch(normalized)
    ):
        raise ValueError(f"Invalid Gemini model name: {model!r}")
    return normalized


def build_gemini_image_payload(prompt: str, aspect_ratio: str = "9:16") -> dict:
    """Build a Gemini generateContent payload that asks for image output."""
    return {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "responseModalities": ["IMAGE"],
            "imageConfig": {"aspectRatio": aspect_ratio},
        },
    }


def extract_gemini_image_bytes(body: dict) -> bytes | None:
    """Extract the first image bytes from Gemini generateContent response JSON."""
    if not isinstance(body, dict):
        return None
    candidates = body.get("candidates")
    if not isinstance(candidates, list):
        return None
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        content = candidate.get("content")
        if not isinstance(content, dict):
            continue
        parts = content.get("parts")
        if not isinstance(parts, list):
            continue
        for part in parts:
            if not isinstance(part, dict):
                continue
            inline_data = part.get("inlineData") or part.get("inline_data")
            if not isinstance(inline_data, dict):
                continue

            raw_mime = inline_data.get("mimeType") or inline_data.get("mime_type")
            mime_type = raw_mime.strip().lower() if isinstance(raw_mime, str) else ""
            data = inline_data.get("data")
            if (
                isinstance(data, (str, bytes))
                and data
                and mime_type.startswith("image/")
            ):
                cleaned = re.sub(rb"\s+", b"", data) if isinstance(data, bytes) else re.sub(r"\s+", "", data)
                if not cleaned:
                    continue
                try:
                    decoded = base64.b64decode(cleaned, validate=True)
                except (ValueError, TypeError):
                    continue
                if decoded:
                    return decoded
    return None


def generate_gemini_image_bytes(
    prompt: str,
    api_key: str,
    base_url: str,
    model: str,
    aspect_ratio: str = "9:16",
    timeout: int = 300,
) -> bytes | None:
    """Call Gemini image generation and return raw image bytes, or None if no image is returned."""
    if not api_key or not str(api_key).strip():
        raise ValueError("Gemini image API key is required.")

    global requests
    if requests is None:
        import requests as requests_module
        requests = requests_module

    validated_base_url = validate_public_http_url(base_url, resolve_dns=False)
    parsed_base = urlparse(validated_base_url)
    if (
        parsed_base.scheme.lower() != "https"
        or parsed_base.query
        or parsed_base.fragment
        or "?" in validated_base_url
        or "#" in validated_base_url
    ):
        raise ValueError(
            f"Gemini API base_url must use https without query or fragment: {base_url!r}"
        )
    validated_base_url = validated_base_url.rstrip("/")
    normalized_model = _validate_gemini_model_name(model)
    endpoint = f"{validated_base_url}/models/{normalized_model}:generateContent"
    response = safe_http_request(
        "POST",
        endpoint,
        headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
        json=build_gemini_image_payload(prompt, aspect_ratio),
        timeout=timeout,
        max_bytes=DEFAULT_MAX_HTTP_BYTES,
        requester=requests.post,
    )
    status_code = getattr(response, "status_code", None)
    if isinstance(status_code, int) and 300 <= status_code < 400:
        raise RuntimeError(
            f"Refusing redirect response ({status_code}) from Gemini image API"
        )
    response.raise_for_status()
    try:
        body = response.json()
    except ValueError as exc:
        raise RuntimeError(f"Gemini image API returned invalid JSON payload: {exc}") from exc
    return extract_gemini_image_bytes(body)
