#!/usr/bin/env bash
# Builds slopDrop-x86_64.AppImage. Needs internet (downloads a relocatable Python that includes Tk).
# Run on any Linux x86_64 machine with python3 + pip:   ./build-appimage.sh
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
PYVER="${PYVER:-3.12}"
WORK="$HERE/build"
rm -rf "$WORK"; mkdir -p "$WORK/recipe"

# python-appimage in a throwaway venv (no system changes)
python3 -m venv "$WORK/venv"
"$WORK/venv/bin/pip" install --quiet --upgrade pip python-appimage

# recipe: entrypoint + desktop file + icon + "install this project" requirement (absolute path)
cp "$HERE/packaging/slopdrop.desktop" "$HERE/packaging/slopdrop.png" "$WORK/recipe/"
printf '%s\n' "$HERE" > "$WORK/recipe/requirements.txt"
cat > "$WORK/recipe/entrypoint.sh" <<'EOS'
#! /bin/bash
# -s: ignore the user's site-packages so the bundled app always runs against its own Python
exec {{ python-executable }} -s -m slopdrop "$@"
EOS
cat > "$WORK/recipe/slopdrop.appdata.xml" <<'EOS'
<?xml version="1.0" encoding="UTF-8"?>
<component type="desktop-application">
  <id>slopdrop</id>
  <name>slopDrop</name>
  <summary>Send files between PCs and phones over Wi-Fi</summary>
  <metadata_license>CC0-1.0</metadata_license>
  <project_license>LicenseRef-proprietary</project_license>
</component>
EOS

cd "$WORK"
"$WORK/venv/bin/python-appimage" build app -p "$PYVER" "$WORK/recipe"
OUT="$(ls -1 "$WORK"/*.AppImage | head -n1)"
mv "$OUT" "$HERE/slopDrop-x86_64.AppImage"
chmod +x "$HERE/slopDrop-x86_64.AppImage"
echo
echo "Built: $HERE/slopDrop-x86_64.AppImage"
echo "Try:   $HERE/slopDrop-x86_64.AppImage doctor"
