#!/usr/bin/env bash
# Builds "slopDrop.app" and can INSTALL / UPDATE it in /Applications. Needs only the Xcode Command Line Tools
# (xcode-select --install): no Xcode app, no Apple Developer account, no Homebrew.
#   ./build-app.sh              build into ./build/
#   ./build-app.sh --install    build, then install or update /Applications/slopDrop.app and open it
set -euo pipefail
cd "$(dirname "$0")"
command -v swift >/dev/null || { echo "Swift not found. Run:  xcode-select --install"; exit 1; }
NAME="slopDrop"
VERSION="$(tr -d '[:space:]' < VERSION)"
BUILD="$(date +%s)"
IDENTITY="slopDrop Local Signing"
DEST="/Applications/$NAME.app"

swift build -c release
APP="build/$NAME.app"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp .build/release/slopDrop "$APP/Contents/MacOS/slopDrop"
cp packaging/Info.plist "$APP/Contents/Info.plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleShortVersionString $VERSION" "$APP/Contents/Info.plist"
/usr/libexec/PlistBuddy -c "Set :CFBundleVersion $BUILD" "$APP/Contents/Info.plist"

# icon: iconset from the 1024 px picture
ICONSET="$(mktemp -d)/AppIcon.iconset"; mkdir -p "$ICONSET"
for s in 16 32 128 256 512; do
  sips -z $s $s packaging/icon1024.png --out "$ICONSET/icon_${s}x${s}.png" >/dev/null
  sips -z $((s*2)) $((s*2)) packaging/icon1024.png --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$ICONSET" -o "$APP/Contents/Resources/AppIcon.icns" || echo "(icon skipped)"

# ---- signing. The SAME certificate on every build lets macOS keep your Bluetooth / Location / Local Network
# permissions when you update. An ad-hoc signature is different on every build, so macOS would ask again.
have_identity() { security find-identity -v -p codesigning 2>/dev/null | grep -q "$IDENTITY"; }
make_identity() {
  local d; d="$(mktemp -d)"
  cat > "$d/ssl.cnf" <<EOC
[req]
distinguished_name = dn
x509_extensions = ext
prompt = no
[dn]
CN = $IDENTITY
[ext]
keyUsage = critical, digitalSignature
extendedKeyUsage = critical, codeSigning
basicConstraints = critical, CA:false
EOC
  openssl req -x509 -newkey rsa:2048 -nodes -keyout "$d/k.pem" -out "$d/c.pem" -days 36500 -config "$d/ssl.cnf" 2>/dev/null &&
  openssl pkcs12 -export -inkey "$d/k.pem" -in "$d/c.pem" -out "$d/id.p12" -passout pass:wifishare 2>/dev/null &&
  security import "$d/id.p12" -k "$HOME/Library/Keychains/login.keychain-db" -P wifishare -T /usr/bin/codesign >/dev/null &&
  security add-trusted-cert -r trustRoot -p codeSign -k "$HOME/Library/Keychains/login.keychain-db" "$d/c.pem"   # asks for your password once
}
if ! have_identity; then
  echo "Creating a local signing certificate so updates keep their permissions (macOS may ask for your password once)..."
  make_identity || echo "(couldn't create it)"
fi
if have_identity; then
  codesign --force --deep --sign "$IDENTITY" "$APP"
  echo "Signed with \"$IDENTITY\"."
else
  codesign --force --deep --sign - "$APP"
  echo "Signed ad-hoc (macOS will ask for Bluetooth/Location permission again after each update)."
fi
echo "Built: $APP  (version $VERSION)"

if [ "${1:-}" = "--install" ]; then
  OLD="$(defaults read "$DEST/Contents/Info" CFBundleShortVersionString 2>/dev/null || true)"
  # quit the running copy first so the new one replaces it cleanly
  if pgrep -x slopDrop >/dev/null 2>&1; then
    osascript -e "tell application \"$NAME\" to quit" >/dev/null 2>&1 || true
    for _ in 1 2 3 4 5 6 7 8 9 10; do pgrep -x slopDrop >/dev/null 2>&1 || break; sleep 0.5; done
    pkill -x slopDrop 2>/dev/null || true
  fi
  # the previous name: quit and remove "WiFi Share.app" so there aren't two copies of the same program
  OLD_APP="/Applications/WiFi Share.app"
  HAD_OLD_NAME=0
  if [ -d "$OLD_APP" ]; then
    HAD_OLD_NAME=1
    OLD_NAME_VERSION="$(defaults read "$OLD_APP/Contents/Info" CFBundleShortVersionString 2>/dev/null || true)"
    osascript -e 'tell application "WiFi Share" to quit' >/dev/null 2>&1 || true
    pkill -x WiFiShare 2>/dev/null || true
    rm -rf "$OLD_APP"
  fi
  rm -rf "$DEST.new"; cp -R "$APP" "$DEST.new"      # copy first, then swap: never a half-installed app
  rm -rf "$DEST"; mv "$DEST.new" "$DEST"
  if [ "$HAD_OLD_NAME" = 1 ]; then echo "Replaced WiFi Share ${OLD_NAME_VERSION:-} with $NAME $VERSION in /Applications."
  elif [ -z "$OLD" ]; then echo "Installed $NAME $VERSION in /Applications."
  elif [ "$OLD" = "$VERSION" ]; then echo "$NAME $VERSION was already installed: reinstalled it."
  else echo "Updated $NAME $OLD -> $VERSION in /Applications."; fi
  open "$DEST"
fi
