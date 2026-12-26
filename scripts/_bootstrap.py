from __future__ import annotations

import os
import sys
from pathlib import Path


def project_root() -> Path:
    """Return the repository root, respecting the operational override."""
    override = (os.environ.get("MONEYPRINTER_ROOT") or "").strip()
    if override:
        return Path(override).resolve()
    return Path(__file__).resolve().parents[1]


def ensure_project_imports() -> None:
    """Make root and src imports work when scripts are run by filename."""
    root = project_root()
    existing = {os.path.normcase(os.path.abspath(entry)) for entry in sys.path if entry}
    for path in (root, root / "src"):
        path_text = str(path)
        normalized = os.path.normcase(os.path.abspath(path_text))
        if normalized not in existing:
            sys.path.insert(0, path_text)
            existing.add(normalized)


ensure_project_imports()
