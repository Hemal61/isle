#!/bin/bash
# Double-click this once to give iClaude its own app window (instead of a browser tab).
# It installs pywebview into this project's .venv only, then rebuilds iClaude.app.
cd "$(dirname "$0")" || exit 1
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"

fail() {
  echo
  echo "Setup failed: $1"
  echo "Nothing else was changed. You can close this window."
  read -r -p "Press Enter to close..."
  exit 1
}

echo "Setting up the iClaude app window in: $(pwd)"
echo
command -v uv >/dev/null 2>&1 || fail "uv is not installed."

echo "1/3 Installing pywebview into this project's .venv ..."
uv sync --extra desktop || fail "uv sync --extra desktop did not succeed (see above)."

echo
echo "2/3 Pointing the launcher at the app window and rebuilding iClaude.app ..."
# Idempotent: only adds --extra desktop if it is not there yet.
sed -i '' 's/exec uv run --offline iclaude/exec uv run --offline --extra desktop iclaude/' launcher/make_app.sh
grep -q -- '--offline --extra desktop iclaude' launcher/make_app.sh || fail "could not update launcher/make_app.sh."
./launcher/make_app.sh || fail "could not rebuild iClaude.app."

echo
echo "3/3 Checking the window package works ..."
uv run --offline --extra desktop python -c "import webview; print('pywebview', getattr(webview, '__version__', 'ok'))" \
  || fail "pywebview is installed but could not be imported."

echo
echo "Done. Double-click iClaude.app to open iClaude in its own window."
echo "You can close this window."
read -r -p "Press Enter to close..."
