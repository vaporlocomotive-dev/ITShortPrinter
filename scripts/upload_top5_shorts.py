from __future__ import annotations

import os
from pathlib import Path

from project_paths import project_root
from youtube_api_batch_upload import upload_manifest_with_api

ROOT = project_root()


def _env_path(name: str, default: Path) -> Path:
    raw = (os.environ.get(name) or "").strip()
    return Path(raw) if raw else default


MANIFEST = _env_path(
    "UPLOAD_SOURCE_MANIFEST",
    ROOT / ".mp" / "batch_top5" / "manifest.json",
)
UPLOAD_MANIFEST = _env_path(
    "UPLOAD_OUTPUT_MANIFEST",
    MANIFEST.parent / "upload_manifest.json",
)
SCREEN_DIR = _env_path("UPLOAD_SCREEN_DIR", MANIFEST.parent / "upload_screens")

# START_RANK and END_RANK are read by youtube_api_batch_upload for partial batch uploads.
VISIBILITY = "unlisted"


def _env_flag(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    value = raw.strip().lower()
    if not value:
        return default
    if value in {"1", "true", "yes", "on"}:
        return True
    if value in {"0", "false", "no", "off"}:
        return False
    return default


def main() -> list[dict]:
    if MANIFEST.resolve() == UPLOAD_MANIFEST.resolve():
        raise SystemExit("UPLOAD_OUTPUT_MANIFEST must not overwrite UPLOAD_SOURCE_MANIFEST")
    SCREEN_DIR.mkdir(parents=True, exist_ok=True)
    return upload_manifest_with_api(
        source_manifest=MANIFEST,
        output_manifest=UPLOAD_MANIFEST,
        visibility=VISIBILITY,
        update_history=_env_flag("UPDATE_UPLOAD_HISTORY", default=True),
        update_archive=_env_flag("UPDATE_ARCHIVE_STATUS", default=True),
        start_label="UPLOAD_TOP5_START",
        done_label="UPLOAD_TOP5_DONE",
    )


if __name__ == "__main__":
    main()
