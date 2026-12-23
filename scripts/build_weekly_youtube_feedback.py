#!/usr/bin/env python3
"""Build conservative weekly runtime weights from captured 48-hour snapshots."""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from config import get_youtube_feedback_config  # noqa: E402
from youtube_api.feedback import build_weekly_feedback, load_json, write_json_atomic  # noqa: E402

DEFAULT_INPUT = PROJECT_ROOT / "data" / "youtube_48h_performance.json"
DEFAULT_OUTPUT = PROJECT_ROOT / "data" / "youtube_weekly_feedback.json"


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="Build bounded weekly YouTube topic feedback weights.")
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT, help="48-hour snapshot JSON path.")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="Feedback JSON output path.")
    parser.add_argument("--days", type=int, default=7, help="Observed snapshot lookback, default 7 days.")
    parser.add_argument("--now", help="UTC ISO timestamp override for fixture/testing runs.")
    args = parser.parse_args(argv)

    try:
        snapshots = load_json(args.input, [], strict=True)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        parser.error(f"Failed to read input snapshots {args.input}: {exc}")
    if not isinstance(snapshots, list):
        parser.error("input must be a JSON array")
    if args.now:
        try:
            now = datetime.fromisoformat(args.now.replace("Z", "+00:00"))
        except ValueError:
            parser.error(f"Invalid --now timestamp: {args.now!r}")
    else:
        now = datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    now_utc = now.astimezone(timezone.utc)
    cutoff = now_utc - timedelta(days=max(1, min(args.days, 31)))
    weekly = []
    for row in snapshots:
        if not isinstance(row, dict):
            continue
        try:
            observed = datetime.fromisoformat(str(row.get("observed_at", "")).replace("Z", "+00:00"))
            if observed.tzinfo is None:
                observed = observed.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
        if cutoff <= observed.astimezone(timezone.utc) <= now_utc:
            weekly.append(row)

    result = build_weekly_feedback(weekly, **get_youtube_feedback_config())
    result["window"] = {
        "days": max(1, min(args.days, 31)),
        "start_at": cutoff.isoformat(),
        "end_at": now_utc.isoformat(),
    }
    write_json_atomic(args.output, result)
    print(json.dumps({
        "ok": True,
        "output": str(args.output),
        "eligible_sample_count": result["eligible_sample_count"],
        "runtime_weights": result["runtime_weights"],
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
