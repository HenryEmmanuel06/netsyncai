#!/bin/bash
# NetSync AI — universal macOS bundle (Intel + Apple Silicon).
# First run unpacks the matching bundled Python and installs components
# (needs internet once), then opens the app window.
cd "$(dirname "$0")" || exit 1
export PYTHONNOUSERSITE=1

if [ "$(uname -m)" = "arm64" ]; then
  PYDIR=python-arm64
  PKG=python-arm64.tar.gz
else
  PYDIR=python-x86_64
  PKG=python-x86_64.tar.gz
fi

if [ ! -x "$PWD/$PYDIR/bin/python3" ]; then
  echo "NetSync AI — first run: unpacking the bundled Python (about a minute)..."
  tar -xzf "$PKG" && mv python "$PYDIR" || { echo "Could not unpack $PKG"; read -r -p "Press Enter to close"; exit 1; }
fi
PY="$PWD/$PYDIR/bin/python3"

if [ ! -f app/.deps-ok ]; then
  echo "Installing components (one time only)..."
  if "$PY" -m pip install --quiet -r app/requirements-mac.txt; then
    touch app/.deps-ok
  else
    echo "Component install failed — check your internet connection and try again."
    read -r -p "Press Enter to close"; exit 1
  fi
fi

exec "$PY" app/main.py "$@"