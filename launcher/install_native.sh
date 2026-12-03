#!/bin/bash
# Makes the native shell the Isle you open: builds it and puts it at ./Isle.app, the path the Dock
# entry already points to. The pywebview launcher is kept as "./Isle (legacy).app"
# (bundle id com.hemal.isle.legacy), so you can still open it.
#
# Safe while Isle is open: it never quits a running Isle. A running old Isle keeps working; the
# native app opens the next time you start Isle from the Dock.
# Usage: ./launcher/install_native.sh      (or: make native)
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
APP="$HERE/Isle.app"
LEGACY="$HERE/Isle (legacy).app"
BUILT="$HERE/macos/build/Isle.app"
PLIST=/usr/libexec/PlistBuddy

is_shell() { [ "$("$PLIST" -c 'Print :IsleShell' "$1/Contents/Info.plist" 2>/dev/null)" = "true" ]; }

echo "1/4 Building the native app (xcodebuild) ..."
"$HERE/macos/make_shell_app.sh"

echo "2/4 Keeping the pywebview launcher as 'Isle (legacy).app' ..."
if [ -d "$APP" ] && ! is_shell "$APP"; then
  if [ -d "$LEGACY" ]; then
    rm -rf "$APP"  # a generated bundle; the legacy copy already exists
  else
    mv "$APP" "$LEGACY"
    "$PLIST" -c 'Set :CFBundleIdentifier com.hemal.isle.legacy' "$LEGACY/Contents/Info.plist"
    "$PLIST" -c 'Set :CFBundleDisplayName Isle (legacy)' "$LEGACY/Contents/Info.plist" 2>/dev/null || true
  fi
fi
[ -d "$LEGACY" ] || "$HERE/launcher/make_app.sh"

echo "3/4 Installing the native app at $APP ..."
rm -rf "$APP"
ditto "$BUILT" "$APP"
touch "$APP" "$LEGACY"
LSREG=/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister
if [ -x "$LSREG" ]; then
  "$LSREG" -f "$APP" "$LEGACY" >/dev/null 2>&1 || true  # so macOS sees the new bundle ids now
fi

echo "4/4 Checking the Dock ..."
APP_URL="file://$(printf '%s' "$APP" | sed 's/ /%20/g')/"
if defaults read com.apple.dock persistent-apps 2>/dev/null | grep -qF "$APP_URL"; then
  echo "The Dock's Isle already points at $APP: it now opens the native app."
else
  defaults write com.apple.dock persistent-apps -array-add \
    "<dict><key>tile-data</key><dict><key>file-data</key><dict><key>_CFURLString</key><string>$APP_URL</string><key>_CFURLStringType</key><integer>15</integer></dict></dict></dict>"
  killall Dock
  echo "Added Isle to the Dock."
fi

if lsof -nP -iTCP:"${ISLE_PORT:-8770}" -sTCP:LISTEN -t >/dev/null 2>&1; then
  echo
  echo "Isle is running right now and was left alone. Quit it when you're ready (Isle > Quit, or ⌘Q),"
  echo "then click Isle in the Dock to open the native app."
fi
echo "Done."
