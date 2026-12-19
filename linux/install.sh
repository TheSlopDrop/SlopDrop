#!/usr/bin/env bash
# Installs or UPDATES slopDrop for your user (no root), using your system Python (needs python3-tk).
#   ./install.sh            install, or update an older version in place (settings are kept)
#   ./install.sh --remove   uninstall (settings in ~/.config/slopdrop are kept)
# Also replaces an old "WiFi Share" installation (same app, old name) so you don't end up with both.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
APP="$HOME/.local/share/slopdrop"
BIN="$HOME/.local/bin"
DESK="$HOME/.local/share/applications"
ICON="$HOME/.local/share/icons/hicolor/256x256/apps"
# the previous name
OLD_APP="$HOME/.local/share/wifishare"

remove_old_name() {
  rm -rf "$OLD_APP" "$BIN/wifishare" "$DESK/wifishare.desktop" "$ICON/wifishare.png"
}

if [ "${1:-}" = "--remove" ]; then
  rm -rf "$APP" "$BIN/slopdrop" "$DESK/slopdrop.desktop" "$ICON/slopdrop.png"
  remove_old_name
  echo "Removed. (Your settings in ~/.config/slopdrop were kept.)"; exit 0
fi

python3 -c "import tkinter" 2>/dev/null || { echo "Tk is missing. Install it first:  sudo apt install python3-tk"; exit 1; }

NEW="$(sed -n 's/^__version__ *= *"\(.*\)"/\1/p' "$HERE/src/slopdrop/__init__.py")"
OLD="$(cat "$APP/VERSION" 2>/dev/null || true)"
HAD_OLD_NAME=0; [ -d "$OLD_APP" ] && HAD_OLD_NAME=1
OLD_NAME_VERSION="$(cat "$OLD_APP/VERSION" 2>/dev/null || true)"

# a copy that is currently open keeps running its old code until it is restarted
RUNNING=0
pgrep -f "^python3 -m (slopdrop|wifishare)" >/dev/null 2>&1 && RUNNING=1
if [ "$RUNNING" = 1 ] && [ -t 0 ]; then
  read -r -p "slopDrop (or WiFi Share) is open. Close it so the update takes effect now? [Y/n] " a
  case "${a:-Y}" in [Nn]*) ;; *) pkill -f "^python3 -m (slopdrop|wifishare)" || true; sleep 1; RUNNING=0;; esac
fi

mkdir -p "$APP" "$BIN" "$DESK" "$ICON"
# copy next to the old one first, then swap: a failed copy can never leave a half-installed app
rm -rf "$APP/slopdrop.new"; cp -r "$HERE/src/slopdrop" "$APP/slopdrop.new"
find "$APP/slopdrop.new" -name __pycache__ -prune -exec rm -rf {} +
rm -rf "$APP/slopdrop"; mv "$APP/slopdrop.new" "$APP/slopdrop"
echo "$NEW" > "$APP/VERSION"

cp "$HERE/packaging/slopdrop.png" "$ICON/slopdrop.png"
cat > "$BIN/slopdrop" <<EOS
#!/bin/sh
PYTHONPATH="$APP" exec python3 -m slopdrop "\$@"
EOS
chmod +x "$BIN/slopdrop"
sed "s|^Exec=.*|Exec=$BIN/slopdrop %F|" "$HERE/packaging/slopdrop.desktop" > "$DESK/slopdrop.desktop"
remove_old_name        # the old "WiFi Share" entry, command and files are replaced by this one
command -v update-desktop-database >/dev/null && update-desktop-database "$DESK" 2>/dev/null || true
command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q "$HOME/.local/share/icons/hicolor" 2>/dev/null || true

if [ "$HAD_OLD_NAME" = 1 ]; then
  echo "Replaced WiFi Share ${OLD_NAME_VERSION:-} with slopDrop $NEW (your settings were carried over)."
elif [ -z "$OLD" ]; then
  echo "Installed slopDrop $NEW."
elif [ "$OLD" = "$NEW" ]; then
  echo "slopDrop $NEW was already installed: reinstalled it."
elif [ "$(printf '%s\n%s\n' "$OLD" "$NEW" | sort -V | tail -n1)" = "$NEW" ]; then
  echo "Updated slopDrop $OLD -> $NEW."
else
  echo "Replaced slopDrop $OLD with the OLDER version $NEW."
fi
[ "$RUNNING" = 1 ] && echo "It is still open with the old version: close and reopen it to use $NEW."
echo "Launch 'slopDrop' from your app menu, or run:  slopdrop   (slopdrop --version shows the version)"
case ":$PATH:" in *":$BIN:"*) ;; *) echo "(add $BIN to your PATH to use the 'slopdrop' command)";; esac
