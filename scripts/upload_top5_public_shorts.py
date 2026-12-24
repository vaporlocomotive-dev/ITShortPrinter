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
    MANIFEST.parent / "upload_manifest_public.json",
)
UPLOAD_HISTORY = ROOT / "data" / "upload_history.json"
SCREEN_DIR = _env_path(
    "UPLOAD_SCREEN_DIR",
    MANIFEST.parent / "upload_screens",
)

VISIBILITY = "public"


def main() -> int:
    if os.environ.get("ALLOW_PUBLIC_UPLOAD", "").strip().lower() not in {"1", "true", "yes"}:
        raise SystemExit("Refusing public upload without ALLOW_PUBLIC_UPLOAD=1")
    if MANIFEST.resolve() == UPLOAD_MANIFEST.resolve():
        raise SystemExit("UPLOAD_OUTPUT_MANIFEST must not overwrite UPLOAD_SOURCE_MANIFEST")
    SCREEN_DIR.mkdir(parents=True, exist_ok=True)
    UPLOAD_HISTORY.parent.mkdir(parents=True, exist_ok=True)
    upload_manifest_with_api(
        source_manifest=MANIFEST,
        output_manifest=UPLOAD_MANIFEST,
        visibility=VISIBILITY,
        update_history=True,
        update_archive=True,
        start_label="UPLOAD_TOP5_PUBLIC_START",
        done_label="UPLOAD_TOP5_PUBLIC_DONE",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
