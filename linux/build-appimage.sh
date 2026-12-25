#!/usr/bin/env bash
# Builds slopDrop-<version>-x86_64.AppImage (the version comes from src/slopdrop/__init__.py). Needs internet (downloads a relocatable Python that includes Tk).
# Run on any Linux x86_64 machine with python3 + pip:   ./build-appimage.sh
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
PYVER="${PYVER:-3.12}"

# python-appimage puts the paths it is given into shell commands WITHOUT quoting them, so a space (or any odd character)
# anywhere in a path breaks it ("/bin/sh: /tmp/my: not found"). So do all the work in a plain temporary directory, from a
# copy of the project, and only move the finished AppImage back into the folder this script lives in.
TMP_ROOT="${TMPDIR:-/tmp}"
case "$TMP_ROOT" in *[!A-Za-z0-9/_.-]*) TMP_ROOT=/tmp ;; esac
WORK="$(mktemp -d "$TMP_ROOT/slopdrop-appimage.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$WORK/recipe" "$WORK/src"
(cd "$HERE" && tar --exclude=./build --exclude='*.AppImage' --exclude=__pycache__ --exclude='*.egg-info' -cf - .) | tar -xf - -C "$WORK/src"

# python-appimage in a throwaway venv (no system changes)
python3 -m venv "$WORK/venv"
"$WORK/venv/bin/pip" install --quiet --upgrade pip python-appimage

# The base Python (with Tk). python-appimage normally finds it through GitHub's anonymous API, which allows 60
# requests an hour per IP and answers "403 Forbidden" beyond that (shared CI runners hit this a lot), so fetch it
# straight from github.com instead. If that fails for any reason, python-appimage's own download is the fallback.
BASE=()
ARCH="$(uname -m)"
mkdir -p "$WORK/base"                   # its own folder: the finished app is the only .AppImage left in $WORK
page="$(curl -fsSL "https://github.com/niess/python-appimage/releases/expanded_assets/python$PYVER" || true)"
name="$(printf '%s' "$page" | grep -o "python${PYVER}\.[0-9]*-cp[0-9]*-cp[0-9]*-manylinux2014_${ARCH}\.AppImage" | sort -uV | tail -n1 || true)"
if [ -n "$name" ] && curl -fsSL -o "$WORK/base/$name" "https://github.com/niess/python-appimage/releases/download/python$PYVER/$name"; then
  chmod +x "$WORK/base/$name"           # python-appimage insists on the original file name, and on it being executable
  BASE=(-b "$WORK/base/$name")
else
  echo "Couldn't fetch the base Python directly; letting python-appimage try."
fi

# recipe: entrypoint + desktop file + icon + "install this project" requirement (absolute path of the copy)
cp "$WORK/src/packaging/slopdrop.desktop" "$WORK/src/packaging/slopdrop.png" "$WORK/recipe/"
printf '%s\n' "$WORK/src" PySide6-Essentials > "$WORK/recipe/requirements.txt"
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
"$WORK/venv/bin/python-appimage" build app -p "$PYVER" ${BASE[@]+"${BASE[@]}"} "$WORK/recipe"
OUT="$(ls -1 "$WORK"/*.AppImage | head -n1)"
[ -n "$OUT" ] || { echo "The build produced no AppImage." >&2; exit 1; }
VERSION="$(sed -n 's/^__version__ *= *"\(.*\)"/\1/p' "$HERE/src/slopdrop/__init__.py")"
NAME="slopDrop-${VERSION:-unknown}-x86_64.AppImage"
mv "$OUT" "$HERE/$NAME"
chmod +x "$HERE/$NAME"
echo
echo "Built: $HERE/$NAME"
echo "Try:   $HERE/$NAME doctor"
