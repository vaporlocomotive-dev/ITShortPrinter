from __future__ import annotations

import os
from pathlib import Path


def project_root() -> Path:
    """Return the repository root, overridable for Hermes/container workflows."""
    override = os.environ.get("MONEYPRINTER_ROOT", "").strip()
    if override:
        return Path(override).resolve()
    return Path(__file__).resolve().parents[1]


def youtube_firefox_profile() -> str:
    """Return the Firefox profile used for YouTube Studio automation."""
    env_profile = os.environ.get("YOUTUBE_FIREFOX_PROFILE", "").strip()
    if env_profile:
        return env_profile
    try:
        from config import get_firefox_profile_path

        configured = get_firefox_profile_path()
    except Exception:
        configured = ""
    if isinstance(configured, str) and configured.strip():
        return configured.strip()
    if os.name == "nt":
        return ""
    return "/opt/data/firefox-profiles/youtube"
