#!/usr/bin/env bash
# Spoken start menu ("Start calibration" / "Start driving"): Vosk and its small English
# model (Apache 2.0, ~40 MB download, offline once installed) for drifts/voice_cmd.py.
#
#   bash deploy/install_voice.sh            the Pi has internet: downloads both
#   bash deploy/install_voice.sh ~/voice    the Pi is offline: a folder copied from a laptop
#                                           holding vosk-*.whl (cffi/pycparser wheels if the
#                                           venv lacks cffi) and vosk-model-small-en-us-0.15.zip
#   bash deploy/install_voice.sh --check    only say whether it's installed
#
# Run from Raspberry/ or anywhere: it finds the repo itself. Safe to re-run.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
cd "$REPO"
MODEL=models/vosk-small-en
ZIP_NAME=vosk-model-small-en-us-0.15
URL="https://alphacephei.com/vosk/models/$ZIP_NAME.zip"

check() {
  local ok=0
  if .venv/bin/python -c "from drifts.voice_cmd import _import_vosk; _import_vosk()" 2>/dev/null; then
    echo "    vosk:  installed"
  else
    echo "    vosk:  MISSING"; ok=1
  fi
  if [ -d "$MODEL/am" ]; then
    echo "    model: $MODEL ($(du -sh "$MODEL" | cut -f1))"
  else
    echo "    model: MISSING ($MODEL)"; ok=1
  fi
  command -v arecord >/dev/null && echo "    arecord: ok" || { echo "    arecord: MISSING (sudo apt install alsa-utils)"; ok=1; }
  return $ok
}

if [ "${1:-}" = "--check" ]; then
  check && echo "Spoken start menu: ready" || echo "Spoken start menu: not ready (the LCD menu still works with the button and the app)"
  exit 0
fi

SRC="${1:-}"
echo "==> Vosk (speech for the start menu)"
if .venv/bin/python -c "from drifts.voice_cmd import _import_vosk; _import_vosk()" 2>/dev/null; then
  echo "    already installed"
elif [ -n "$SRC" ]; then
  # Offline: only the wheels in the folder. vosk's own extras (srt, requests, tqdm) are not
  # needed by DRIFTS, so it is installed without them.
  shopt -s nullglob
  extra=("$SRC"/cffi-*.whl "$SRC"/pycparser-*.whl)
  .venv/bin/python -c "import cffi" 2>/dev/null || { [ ${#extra[@]} -gt 0 ] && .venv/bin/pip install -q --no-index --no-deps "${extra[@]}" || true; }
  .venv/bin/pip install -q --no-index --no-deps "$SRC"/vosk-*.whl
else
  .venv/bin/pip install -q --no-cache-dir vosk
fi

echo "==> Speech model ($ZIP_NAME)"
if [ -d "$MODEL/am" ]; then
  echo "    already in $MODEL"
else
  TMPZ="$(mktemp -d)"
  if [ -n "$SRC" ]; then
    cp "$SRC/$ZIP_NAME.zip" "$TMPZ/m.zip"
  else
    curl -fsSL -o "$TMPZ/m.zip" "$URL"
  fi
  if ! command -v unzip >/dev/null; then
    .venv/bin/python -m zipfile -e "$TMPZ/m.zip" "$TMPZ"
  else
    unzip -q "$TMPZ/m.zip" -d "$TMPZ"
  fi
  mkdir -p models && rm -rf "$MODEL" && mv "$TMPZ/$ZIP_NAME" "$MODEL"
  rm -rf "$TMPZ"
fi

check && echo "Spoken start menu: ready. Restart DRIFTS: sudo systemctl restart drifts"
