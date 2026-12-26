#!/usr/bin/env python3
"""Safely write MoneyPrinterV2 local API keys to .env without echoing input."""

from __future__ import annotations

import getpass
import os
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENV_PATH = ROOT / ".env"


def validate_env_key(name: str) -> str:
    cleaned = str(name or "").strip()
    if not cleaned or any(ch in cleaned for ch in ("=", "\r", "\n", "\x00")):
        raise ValueError(f"Invalid environment variable name: {name!r}")
    return cleaned


def validate_secret_value(name: str, value: str) -> str:
    if "\r" in value or "\n" in value or "\x00" in value:
        raise ValueError(f"{name} must not contain newline, carriage return, or NUL characters.")
    return value.strip()


def ask_secret(name: str, required: bool = False) -> str:
    while True:
        raw_value = getpass.getpass(f"{name} (input hidden, blank to skip): ")
        value = validate_secret_value(name, raw_value)
        if value or not required:
            return value
        print(f"{name} is required.")


def merge_env_content(
    existing_text: str,
    updates: dict[str, str],
    defaults: dict[str, str] | None = None,
) -> str:
    validated_updates = {
        validate_env_key(key): validate_secret_value(key, value)
        for key, value in updates.items()
    }
    validated_defaults = {
        validate_env_key(key): validate_secret_value(key, value)
        for key, value in (defaults or {}).items()
    }

    existing_lines = existing_text.splitlines() if existing_text else []
    merged_lines: list[str] = []
    seen_keys: set[str] = set()

    if not existing_lines:
        merged_lines.append("# Local secrets for MoneyPrinterV2. Do not commit this file.")

    for line in existing_lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            merged_lines.append(line)
            continue
        key, _ = line.split("=", 1)
        clean_key = key.strip()
        seen_keys.add(clean_key)
        if clean_key in validated_updates:
            new_val = validated_updates[clean_key]
            if new_val != "":
                merged_lines.append(f"{clean_key}={new_val}")
            else:
                merged_lines.append(line)
        else:
            merged_lines.append(line)

    for key, value in validated_updates.items():
        if key not in seen_keys:
            merged_lines.append(f"{key}={value}")
            seen_keys.add(key)

    for key, value in validated_defaults.items():
        if key not in seen_keys:
            merged_lines.append(f"{key}={value}")
            seen_keys.add(key)

    return "\n".join(merged_lines) + "\n"


def write_env_atomic(env_path: Path, content: str) -> None:
    env_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = env_path.with_name(
        f".{env_path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp"
    )
    fd = os.open(str(temp_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        try:
            handle = os.fdopen(fd, "w", encoding="utf-8")
        except Exception:
            os.close(fd)
            raise
        with handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(temp_path, 0o600)
        except OSError:
            pass
        for attempt in range(8):
            try:
                os.replace(temp_path, env_path)
                break
            except PermissionError:
                if attempt == 7:
                    raise
                time.sleep(0.01 * (attempt + 1))
    except Exception:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def update_env_file(
    updates: dict[str, str],
    env_path: Path = ENV_PATH,
    defaults: dict[str, str] | None = None,
) -> None:
    existing_text = env_path.read_text(encoding="utf-8") if env_path.exists() else ""
    merged = merge_env_content(existing_text, updates, defaults=defaults)
    write_env_atomic(env_path, merged)


def main() -> None:
    google = ask_secret("GOOGLE_API_KEY", required=True)
    openai = ask_secret("OPENAI_API_KEY", required=False)
    gemini = ask_secret("GEMINI_API_KEY", required=False)

    update_env_file(
        {
            "GOOGLE_API_KEY": google,
            "GEMINI_API_KEY": gemini,
            "OPENAI_API_KEY": openai,
        },
        env_path=ENV_PATH,
        defaults={"IMAGE_PROVIDER": "gemini"},
    )
    print(f"Wrote {ENV_PATH} with permissions 600.")
    print("Key values were not printed.")


if __name__ == "__main__":
    main()
