#!/bin/bash
# Builds dist/Deskhand.app, a double-click launcher for this project folder.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
APP="$ROOT/dist/Deskhand.app"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources" "$TMP/icon.iconset"
swiftc -O "$ROOT/macos/main.swift" -o "$APP/Contents/MacOS/Deskhand"
swiftc "$ROOT/macos/icon.swift" -o "$TMP/icon" && "$TMP/icon" "$TMP/icon.png"
for s in 16 32 128 256 512; do
  sips -z $s $s "$TMP/icon.png" --out "$TMP/icon.iconset/icon_${s}x${s}.png" >/dev/null
  sips -z $((s * 2)) $((s * 2)) "$TMP/icon.png" --out "$TMP/icon.iconset/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$TMP/icon.iconset" -o "$APP/Contents/Resources/icon.icns"
PLIST="$APP/Contents/Info.plist"
plutil -create xml1 "$PLIST"
set_key() { plutil -insert "$1" "-$2" "$3" "$PLIST"; }
set_key CFBundleName string Deskhand
set_key CFBundleIdentifier string local.deskhand.app
set_key CFBundleExecutable string Deskhand
set_key CFBundlePackageType string APPL
set_key CFBundleShortVersionString string 1.0.0
set_key CFBundleIconFile string icon
set_key LSMinimumSystemVersion string 14.0
set_key NSHighResolutionCapable bool true
set_key DeskhandRoot string "$ROOT"
set_key NSAppleEventsUsageDescription string "Deskhand adds reminders and events, and reads the document you have open, when you ask it to."
set_key NSAppTransportSecurity json '{"NSAllowsLocalNetworking": true}'
codesign --force --sign - "$APP" 2>/dev/null
echo "Built $APP"
