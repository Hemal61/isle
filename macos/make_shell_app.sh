#!/bin/bash
# Builds the native shell (macos/build/Isle.app) with xcodebuild, ad-hoc signed.
# It does not touch the Dock. launcher/install_native.sh puts it at ../Isle.app (the Dock's Isle).
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
PROJECT="$(cd "$HERE/.." && pwd)"
cd "$HERE"
xcodebuild -scheme IsleShell -destination 'platform=macOS' -configuration Release \
  -derivedDataPath .build-xcode build -quiet
BIN="$HERE/.build-xcode/Build/Products/Release/IsleShell"
APP="$HERE/build/Isle.app"
VERSION="$(grep -m1 '^version' "$PROJECT/pyproject.toml" | cut -d'"' -f2)"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp "$BIN" "$APP/Contents/MacOS/Isle"
cp "$PROJECT/assets/logo/AppIcon.icns" "$APP/Contents/Resources/AppIcon.icns"
# rollback.sh rides along, so a self-update that breaks the code can still be rolled back
cp "$PROJECT/launcher/rollback.sh" "$APP/Contents/Resources/rollback.sh"
chmod +x "$APP/Contents/Resources/rollback.sh"
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>Isle</string>
  <key>CFBundleDisplayName</key><string>Isle</string>
  <key>CFBundleIdentifier</key><string>com.hemal.isle</string>
  <key>CFBundleVersion</key><string>$VERSION</string>
  <key>CFBundleShortVersionString</key><string>$VERSION</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleExecutable</key><string>Isle</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>LSMinimumSystemVersion</key><string>14.0</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSPrincipalClass</key><string>NSApplication</string>
  <key>IsleProjectDir</key><string>$PROJECT</string>
  <key>IsleShell</key><true/>
  <key>NSAppTransportSecurity</key>
  <dict><key>NSAllowsLocalNetworking</key><true/></dict>
</dict>
</plist>
PLIST
codesign --force --sign - --timestamp=none "$APP" >/dev/null 2>&1 || echo "note: ad-hoc signing failed (the app still runs locally)"
echo "Built $APP"
