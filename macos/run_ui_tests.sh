#!/bin/bash
# UI tests for the native shell (XCUITest): starts a scripted backend on a spare port with a
# throwaway ISLE_HOME, generates the Xcode project, runs the tests, then stops the backend.
# Your real Isle (its data, port 8770, the Dock app) is never touched.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
PORT="${ISLE_UITEST_PORT:-8779}"
HOME_DIR="$(mktemp -d -t isle-uitest)"
RESULTS="${ISLE_UITEST_RESULTS:-$HERE/.build-xcode/UITests.xcresult}"

if ! command -v xcodegen >/dev/null; then
  echo "xcodegen is needed to make the Xcode project: brew install xcodegen" >&2
  exit 1
fi

cd "$ROOT"
ISLE_HOME="$HOME_DIR" uv run --offline python macos/UITests/fake_backend.py --port "$PORT" \
  >"$HOME_DIR/backend.log" 2>&1 &
BACKEND=$!
# The generated Xcode project is removed afterwards: left in macos/, it would make a later
# `make shell-test` (plain xcodebuild in that folder) pick it instead of Package.swift.
trap 'kill $BACKEND 2>/dev/null || true; wait $BACKEND 2>/dev/null || true; rm -rf "$HERE/IsleUITests.xcodeproj"' EXIT
for _ in $(seq 1 100); do
  [ -s "$HOME_DIR/session-token" ] && curl -sf "http://127.0.0.1:$PORT/" >/dev/null && break
  if ! kill -0 $BACKEND 2>/dev/null; then cat "$HOME_DIR/backend.log"; exit 1; fi
  sleep 0.2
done

cd "$HERE"
xcodegen --spec project.yml --quiet
rm -rf "$RESULTS"
TEST_RUNNER_ISLE_HOME="$HOME_DIR" TEST_RUNNER_ISLE_PORT="$PORT" \
  xcodebuild test -project IsleUITests.xcodeproj -scheme IsleShellUITests \
  -destination 'platform=macOS' -derivedDataPath .build-xcode -resultBundlePath "$RESULTS" -quiet
