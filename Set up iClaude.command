#!/bin/bash
# Double-click this once. It:
#   1. installs pywebview into this project's .venv only (so iClaude opens in its own window),
#   2. points the launcher at that window and rebuilds iClaude.app,
#   3. checks the window package loads,
#   4. adds iClaude.app to your Dock (the app stays in this folder).
cd "$(dirname "$0")" || exit 1
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
PROJECT="$(pwd)"
APP_PATH="$PROJECT/iClaude.app"

fail() {
  echo
  echo "Setup failed: $1"
  echo "Nothing after that step was changed. You can close this window."
  read -r -p "Press Enter to close..."
  exit 1
}

echo "Setting up iClaude in: $PROJECT"
echo
command -v uv >/dev/null 2>&1 || fail "uv is not installed."

echo "Step 1/4: Installing pywebview into this project's .venv ..."
uv sync --extra desktop || fail "uv sync --extra desktop did not succeed (see above)."

echo
echo "Step 2/4: Pointing the launcher at the app window and rebuilding iClaude.app ..."
# Idempotent: only adds --extra desktop if it is not there yet.
sed -i '' 's/exec uv run --offline iclaude/exec uv run --offline --extra desktop iclaude/' launcher/make_app.sh
grep -q -- '--offline --extra desktop iclaude' launcher/make_app.sh || fail "could not update launcher/make_app.sh."
./launcher/make_app.sh || fail "could not rebuild iClaude.app."
grep -q -- '--extra desktop iclaude' "$APP_PATH/Contents/MacOS/iClaude" || fail "the rebuilt app does not use the app window."

echo
echo "Step 3/4: Checking the window package works ..."
uv run --offline --extra desktop python -c "import webview; print('pywebview', getattr(webview, '__version__', 'ok'))" \
  || fail "pywebview is installed but could not be imported."

echo
echo "Step 4/4: Adding iClaude to your Dock ..."
APP_URL="file://$(printf '%s' "$APP_PATH" | sed 's/ /%20/g')/"
if defaults read com.apple.dock persistent-apps 2>/dev/null | grep -qF "$APP_URL"; then
  echo "iClaude is already in your Dock."
else
  defaults write com.apple.dock persistent-apps -array-add \
    "<dict><key>tile-data</key><dict><key>file-data</key><dict><key>_CFURLString</key><string>$APP_URL</string><key>_CFURLStringType</key><integer>15</integer></dict></dict></dict>" \
    || fail "could not add iClaude to the Dock."
  killall Dock
fi

echo
echo "Done. iClaude is in your Dock. Click it to open."
read -r -p "Press Enter to close..."
