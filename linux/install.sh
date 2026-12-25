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
ICON_ROOT="$HOME/.local/share/icons/hicolor"
ICON="$ICON_ROOT/256x256/apps"
# the previous name
OLD_APP="$HOME/.local/share/wifishare"

remove_old_name() {
  rm -rf "$OLD_APP" "$BIN/wifishare" "$DESK/wifishare.desktop" "$ICON/wifishare.png"
}

if [ "${1:-}" = "--remove" ]; then
  "$BIN/slopdrop" integrate --remove >/dev/null 2>&1 || true     # the right-click menu entries
  rm -rf "$APP" "$BIN/slopdrop" "$DESK/slopdrop.desktop" "$ICON_ROOT"/*/apps/slopdrop.*
  remove_old_name
  command -v update-desktop-database >/dev/null && update-desktop-database "$DESK" 2>/dev/null || true
  command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q "$ICON_ROOT" 2>/dev/null || true
  echo "Removed. (Your settings in ~/.config/slopdrop were kept.)"; exit 0
fi

# install whatever is missing (asks for your password once, here in the terminal)
export PATH="$PATH:/usr/sbin:/sbin"
NEED=0
for c in nmcli bluetoothctl busctl iw ip rfkill; do command -v "$c" >/dev/null || NEED=1; done
python3 -c "import tkinter" 2>/dev/null || NEED=1
if [ "$NEED" = 1 ]; then
  echo "Installing missing packages..."
  if command -v apt-get >/dev/null; then sudo apt-get install -y python3-tk network-manager bluez systemd iw iproute2 rfkill dnsmasq-base
  elif command -v dnf >/dev/null; then sudo dnf install -y python3-tkinter NetworkManager bluez systemd iw iproute util-linux dnsmasq
  elif command -v pacman >/dev/null; then sudo pacman -S --needed --noconfirm tk networkmanager bluez bluez-utils iw iproute2 util-linux dnsmasq
  elif command -v zypper >/dev/null; then sudo zypper --non-interactive install python3-tk NetworkManager bluez systemd iw iproute2 util-linux dnsmasq
  fi || echo "Some packages could not be installed; see above."
fi
# Qt window (drag and drop); if the distribution has no package, the Tk window is used
if ! python3 -c "import PySide6" 2>/dev/null; then
  if command -v apt-get >/dev/null; then sudo apt-get install -y python3-pyside6.qtwidgets
  elif command -v dnf >/dev/null; then sudo dnf install -y python3-pyside6
  elif command -v pacman >/dev/null; then sudo pacman -S --needed --noconfirm pyside6
  elif command -v zypper >/dev/null; then sudo zypper --non-interactive install python3-pyside6
  fi || echo "Qt isn't available here; slopDrop will use its Tk window."
fi
python3 -c "import tkinter" 2>/dev/null || { echo "Tk is missing. Please install your distribution's Python Tk package."; exit 1; }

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

mkdir -p "$APP" "$BIN" "$DESK"
# copy next to the old one first, then swap: a failed copy can never leave a half-installed app
rm -rf "$APP/slopdrop.new"; cp -r "$HERE/src/slopdrop" "$APP/slopdrop.new"
find "$APP/slopdrop.new" -name __pycache__ -prune -exec rm -rf {} +
rm -rf "$APP/slopdrop"; mv "$APP/slopdrop.new" "$APP/slopdrop"
echo "$NEW" > "$APP/VERSION"

# the icon at every size (and as a vector), so it stays sharp in the dock, the app menu and the task switcher
for s in 16 22 24 32 48 64 96 128 192 256 512; do
  mkdir -p "$ICON_ROOT/${s}x${s}/apps"
  cp "$HERE/packaging/icons/slopdrop-$s.png" "$ICON_ROOT/${s}x${s}/apps/slopdrop.png"
done
mkdir -p "$ICON_ROOT/scalable/apps"; cp "$HERE/packaging/slopdrop.svg" "$ICON_ROOT/scalable/apps/slopdrop.svg"

# Smooth (anti-aliased) drawing needs Pillow with its Tk part. Use the system's if it has one, else put a copy next to the
# app (that works even where pip refuses to touch the system Python). Without it the app still works, just rougher.
if ! python3 -c "from PIL import ImageTk" 2>/dev/null && ! PYTHONPATH="$APP/lib" python3 -c "from PIL import ImageTk" 2>/dev/null; then
  if python3 -m pip --version >/dev/null 2>&1 \
     && python3 -m pip install --quiet --disable-pip-version-check --target "$APP/lib" "pillow>=9" >/dev/null 2>&1; then
    echo "Added Pillow, for smooth icons."
  else
    echo "(Optional, for smooth icons:  sudo apt install python3-pil.imagetk )"
  fi
fi
# The Qt window takes drops directly. If the distribution had no package for Qt, put a copy next to the app.
have_qt() { PYTHONPATH="$APP/lib" python3 -c "import PySide6.QtWidgets" >/dev/null 2>&1; }
if ! have_qt; then
  if ! python3 -m pip --version >/dev/null 2>&1; then
    if command -v apt-get >/dev/null; then sudo apt-get install -y python3-pip
    elif command -v dnf >/dev/null; then sudo dnf install -y python3-pip
    elif command -v pacman >/dev/null; then sudo pacman -S --needed --noconfirm python-pip
    elif command -v zypper >/dev/null; then sudo zypper --non-interactive install python3-pip
    fi || true
  fi
  echo "Downloading Qt (a large download, once)..."
  python3 -m pip install --disable-pip-version-check --upgrade --target "$APP/lib" PySide6-Essentials || true
fi
# Qt needs this library on X11 (Debian/Ubuntu don't always have it)
if ! python3 -c "import ctypes; ctypes.CDLL('libxcb-cursor.so.0')" 2>/dev/null; then
  if command -v apt-get >/dev/null; then sudo apt-get install -y libxcb-cursor0
  elif command -v dnf >/dev/null; then sudo dnf install -y xcb-util-cursor
  elif command -v pacman >/dev/null; then sudo pacman -S --needed --noconfirm xcb-util-cursor
  elif command -v zypper >/dev/null; then sudo zypper --non-interactive install libxcb-cursor0
  fi || true
fi
if have_qt; then echo "Window: Qt (drop files straight onto it)."
else echo "WARNING: Qt could not be installed, so the old window with a separate drop page will be used. See the errors above."; fi

cat > "$BIN/slopdrop" <<EOS
#!/bin/sh
PYTHONPATH="$APP:$APP/lib" exec python3 -m slopdrop "\$@"
EOS
chmod +x "$BIN/slopdrop"
sed "s|^Exec=.*|Exec=$BIN/slopdrop %F|" "$HERE/packaging/slopdrop.desktop" > "$DESK/slopdrop.desktop"
remove_old_name        # the old "WiFi Share" entry, command and files are replaced by this one
command -v update-desktop-database >/dev/null && update-desktop-database "$DESK" 2>/dev/null || true
command -v gtk-update-icon-cache >/dev/null && gtk-update-icon-cache -q "$HOME/.local/share/icons/hicolor" 2>/dev/null || true

# "Share with slopDrop" in the file manager's right-click menu (Files, Dolphin, Nemo, PCManFM, Thunar, Caja)
echo "Adding \"Share with slopDrop\" to your file manager's right-click menu:"
"$BIN/slopdrop" integrate || true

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
