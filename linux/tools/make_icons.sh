#!/usr/bin/env bash
# Regenerates every icon from linux/packaging/slopdrop.svg (needs rsvg-convert: sudo apt install librsvg2-bin).
set -euo pipefail
cd "$(dirname "$0")/.."
command -v rsvg-convert >/dev/null || { echo "rsvg-convert is missing (sudo apt install librsvg2-bin)"; exit 1; }
SVG=packaging/slopdrop.svg
mkdir -p packaging/icons src/slopdrop/assets
for s in 16 22 24 32 48 64 96 128 192 256 512; do
  rsvg-convert -w "$s" -h "$s" "$SVG" -o "packaging/icons/slopdrop-$s.png"
done
cp packaging/icons/slopdrop-512.png packaging/slopdrop.png          # the AppImage icon
for s in 16 32 48 64 128 256; do cp "packaging/icons/slopdrop-$s.png" "src/slopdrop/assets/icon-$s.png"; done   # window icon
rsvg-convert -w 1024 -h 1024 "$SVG" -o ../mac/packaging/icon1024.png    # the Mac icon
echo "icons regenerated"
