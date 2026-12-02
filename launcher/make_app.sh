#!/bin/bash
# Builds iClaude.app (the double-click launcher) next to this project.
# Usage: ./launcher/make_app.sh            -> creates ./iClaude.app
# You can then drag iClaude.app to your Dock or Applications folder; it remembers where the project lives.
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
APP="$HERE/iClaude.app"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp "$HERE/assets/logo/AppIcon.icns" "$APP/Contents/Resources/AppIcon.icns"
# A copy of the rollback script lives in the app, so a broken self-update can't break it.
cp "$HERE/launcher/rollback.sh" "$APP/Contents/Resources/rollback.sh"
chmod +x "$APP/Contents/Resources/rollback.sh"
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>iClaude</string>
  <key>CFBundleDisplayName</key><string>iClaude</string>
  <key>CFBundleIdentifier</key><string>local.iclaude.app</string>
  <key>CFBundleVersion</key><string>0.1.0</string>
  <key>CFBundleShortVersionString</key><string>0.1.0</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleExecutable</key><string>iClaude</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>LSMinimumSystemVersion</key><string>13.0</string>
  <key>NSHighResolutionCapable</key><true/>
</dict>
</plist>
PLIST
cat > "$APP/Contents/MacOS/iClaude" <<SCRIPT
#!/bin/bash
# iClaude launcher: starts the server, the model and the window. Quitting stops them all.
PROJECT="$HERE"
export PATH="\$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:\$PATH"
LOGDIR="\${ICLAUDE_HOME:-\$HOME/Library/Application Support/iClaude}/logs"
mkdir -p "\$LOGDIR"
LOG="\$LOGDIR/launcher.log"
# keep the log small: start over when it passes 1 MB
[ -f "\$LOG" ] && [ "\$(stat -f%z "\$LOG")" -gt 1048576 ] && mv -f "\$LOG" "\$LOG.old"
if ! cd "\$PROJECT" 2>/dev/null; then
  osascript -e "display alert \"iClaude\" message \"Can't find the iClaude project at \$PROJECT. Rebuild the launcher with launcher/make_app.sh.\""
  exit 1
fi
if ! command -v uv >/dev/null 2>&1; then
  osascript -e 'display alert "iClaude" message "uv is not installed, so iClaude cannot start."'
  exit 1
fi
DATA="\${ICLAUDE_HOME:-\$HOME/Library/Application Support/iClaude}"
PENDING="\$DATA/self-updates/pending"
echo "=== \$(date) launching iClaude" >> "\$LOG"
if [ ! -f "\$PENDING" ]; then
  exec uv run --offline --extra desktop iclaude >> "\$LOG" 2>&1
fi
# First start after a self-update: check it comes up within 60 s, or roll back automatically.
PORT=\$(grep -o '"port": *[0-9]*' "\$DATA/config.json" 2>/dev/null | grep -o '[0-9]*\$')
PORT=\${PORT:-8770}
echo "checking the first start after a self-update (port \$PORT)" >> "\$LOG"
uv run --offline --extra desktop iclaude >> "\$LOG" 2>&1 &
PID=\$!
OK=0
for i in \$(seq 1 60); do
  sleep 1
  if [ "\$(curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:\$PORT/" 2>/dev/null)" = "200" ]; then OK=1; break; fi
  kill -0 \$PID 2>/dev/null || break
done
if [ "\$OK" = "1" ]; then
  rm -f "\$PENDING"
  echo "self-update started fine" >> "\$LOG"
  wait \$PID
  exit \$?
fi
echo "self-update failed to start: rolling back" >> "\$LOG"
pkill -TERM -P \$PID 2>/dev/null; kill \$PID 2>/dev/null
"\$(dirname "\$0")/../Resources/rollback.sh" "\$PROJECT" "\$DATA" >> "\$LOG" 2>&1
osascript -e 'display notification "The last update did not start, so iClaude went back to the previous version." with title "iClaude"' 2>/dev/null
exec uv run --offline --extra desktop iclaude >> "\$LOG" 2>&1
SCRIPT
chmod +x "$APP/Contents/MacOS/iClaude"
# Refresh the Finder icon cache for this bundle.
touch "$APP"
echo "Built $APP"
