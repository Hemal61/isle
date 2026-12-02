#!/bin/bash
# Roll iClaude's code back to the last good tag after a self-update failed to start.
# Uses only git and the shell, so it works even if the new Python code is broken.
# Usage: rollback.sh <project folder> <data folder>
set -u
PROJECT="$1"
DATA="$2"
PENDING="$DATA/self-updates/pending"
[ -f "$PENDING" ] || exit 0
TAG=$(sed -n 's/^TAG=//p' "$PENDING")
MERGED=$(sed -n 's/^MERGED=//p' "$PENDING")
case "$TAG" in iclaude-good-*) ;; *) echo "bad pending marker"; exit 1 ;; esac
HEAD=$(git -C "$PROJECT" rev-parse HEAD 2>/dev/null)
if [ "$HEAD" = "$MERGED" ]; then
  git -C "$PROJECT" reset --hard "$TAG" >/dev/null || exit 1
fi
echo "The last self-update didn't start, so iClaude rolled back to $TAG automatically." > "$DATA/self-updates/rolled-back"
rm -f "$PENDING"
exit 0
