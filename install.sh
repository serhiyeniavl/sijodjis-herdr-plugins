#!/bin/sh
# Copy every mod folder in this repo into Herdr's mods directory.
# Copies, not symlinks: symlinked mod folders do not hot-reload.
set -eu
home="${HERDR_APP_HOME:-$HOME/.config/herdr-app}"
cd "$(dirname "$0")"
for d in */; do
  [ -f "${d}mod.json" ] || continue
  name="${d%/}"
  mkdir -p "$home/mods/$name"
  cp -R "${d}." "$home/mods/$name/"
  echo "installed $name"
  if command -v herdr-app >/dev/null 2>&1; then
    herdr-app check "$home/mods/$name" || true
  fi
done
