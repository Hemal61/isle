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

# XCUITest drives the real keyboard and mouse, and the fake backend needs its port: two runs at
# once (two checkouts, two sessions) break each other. One run at a time per Mac.
LOCK="${TMPDIR:-/tmp}/isle-ui-tests.lock"
for i in $(seq 1 360); do
  if mkdir "$LOCK" 2>/dev/null; then echo $$ >"$LOCK/pid"; trap 'rm -rf "$LOCK"' EXIT; break; fi
  holder="$(cat "$LOCK/pid" 2>/dev/null || true)"
  if [ -n "$holder" ] && ! kill -0 "$holder" 2>/dev/null; then rm -rf "$LOCK"; continue; fi  # stale
  [ "$i" = 1 ] && echo "Another UI test run is going on this Mac (pid ${holder:-?}); waiting for it…" >&2
  sleep 5
done
[ -d "$LOCK" ] && [ "$(cat "$LOCK/pid" 2>/dev/null)" = "$$" ] || { echo "Gave up waiting for the other UI test run." >&2; exit 1; }

IDLE=$(ioreg -c IOHIDSystem | awk '/HIDIdleTime/ && !seen {print int($NF/1000000000); seen=1}')
if [ "${IDLE:-999}" -lt 30 ]; then
  echo "Note: this Mac was used ${IDLE}s ago. Keep hands off the keyboard and mouse until the UI tests finish." >&2
fi

cd "$ROOT"
ISLE_HOME="$HOME_DIR" uv run --offline python macos/UITests/fake_backend.py --port "$PORT" \
  >"$HOME_DIR/backend.log" 2>&1 &
BACKEND=$!
# The generated Xcode project is removed afterwards: left in macos/, it would make a later
# `make shell-test` (plain xcodebuild in that folder) pick it instead of Package.swift.
trap 'kill $BACKEND 2>/dev/null || true; wait $BACKEND 2>/dev/null || true; rm -rf "$HERE/IsleUITests.xcodeproj" "$LOCK"' EXIT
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
