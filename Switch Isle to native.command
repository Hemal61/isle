#!/bin/bash
# Double-click to make the Dock's Isle open the native macOS app.
# Keeps the old pywebview app as "Isle (legacy).app". Never quits a running Isle.
cd "$(dirname "$0")" || exit 1
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
./launcher/install_native.sh || echo "Something went wrong (see above). Nothing else was changed."
echo
read -r -p "Press Enter to close..."
