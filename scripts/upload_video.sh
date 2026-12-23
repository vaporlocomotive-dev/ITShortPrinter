#!/usr/bin/env bash
set -euo pipefail

# Script to generate & Upload a video to YT Shorts

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

# Check which interpreter to use (prefer repo venv if present)
if [[ -x "$ROOT_DIR/venv/bin/python" ]]; then
  PYTHON="$ROOT_DIR/venv/bin/python"
elif [[ -x "$ROOT_DIR/.venv/bin/python" ]]; then
  PYTHON="$ROOT_DIR/.venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
  PYTHON="python3"
else
  PYTHON="python"
fi

if [[ ! -f ".mp/youtube.json" ]]; then
  echo "No YouTube accounts file found at .mp/youtube.json" >&2
  exit 1
fi

# Read .mp/youtube.json safely, skipping malformed entries
youtube_ids="$("$PYTHON" -c "import json; data = json.load(open('.mp/youtube.json', encoding='utf-8')); accounts = data.get('accounts', []) if isinstance(data, dict) else []; print('\n'.join(str(a['id']) for a in accounts if isinstance(a, dict) and a.get('id')))")"

echo "What account do you want to upload the video to?"

# Print the ids
printf '%s\n' "$youtube_ids"

# Ask for the id
read -r -p "Enter the id: " id

# Check if the id is in the list (line-exact match)
if [[ -n "$id" ]] && grep -Fxq -- "$id" <<< "$youtube_ids"; then
  echo "ID found"
else
  echo "ID not found"
  exit 1
fi

# Run python script
"$PYTHON" src/cron.py youtube "$id"
