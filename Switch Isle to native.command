#!/bin/bash
# Double-click to make the Dock's Isle open the native macOS app.
#   1. checks that pull requests #4 and #5 (the native app) are merged on GitHub,
#   2. brings this folder up to date: git switch main && git pull,
#   3. builds the native app into Isle.app (the path the Dock points to) and keeps the old
#      pywebview app as "Isle (legacy).app".
# It never quits a running Isle: quit Isle first (⌘Q) if you want the switch to show right away.
#
# Test without changing anything: ISLE_DRY_RUN=1 "./Switch Isle to native.command"
# (ISLE_ASSUME_MERGED=1 as well pretends the PRs are merged, to see the remaining steps.)

# Everything runs inside main(), which bash reads in full before starting. "git switch" below
# rewrites this very file, and bash would otherwise keep reading the new copy mid-run.
main() {
  cd "$(dirname "$0")" || return 1
  export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
  local repo="Hemal61/isle" dry="${ISLE_DRY_RUN:-}" n merged

  step() { if [ -n "$dry" ]; then echo "  (dry run) would run: $*"; else "$@"; fi; }
  stop() { echo; echo "Stopped: $1"; echo "Nothing was changed."; return 1; }

  echo "1/3 Checking the native app's pull requests are merged ..."
  command -v gh >/dev/null 2>&1 || { stop "the GitHub CLI (gh) isn't available, so I can't check the pull requests."; return 1; }
  for n in 4 5; do
    if [ -n "${ISLE_ASSUME_MERGED:-}" ] && [ -n "$dry" ]; then
      merged=true
    else
      merged=$(gh api "repos/$repo/pulls/$n" --jq .merged 2>/dev/null)
    fi
    case "$merged" in
      true) echo "  #$n is merged." ;;
      false) stop "pull request #$n isn't merged yet: https://github.com/$repo/pull/$n
Merge #4 first, then #5 (Squash and merge), then double-click this again."; return 1 ;;
      *) stop "I couldn't ask GitHub about #$n (offline, or gh isn't signed in)."; return 1 ;;
    esac
  done

  echo "2/3 Updating this folder to main ..."
  if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    stop "this folder has changes that aren't committed, so switching branches could lose them:
$(git status --short --untracked-files=no)"
    return 1
  fi
  step git switch main || { stop "git switch main didn't work (see above)."; return 1; }
  step git pull --ff-only || { stop "git pull didn't work (see above)."; return 1; }

  echo "3/3 Building the native app and pointing the Dock's Isle at it ..."
  step ./launcher/install_native.sh || { echo "Something went wrong (see above)."; return 1; }
  [ -n "$dry" ] && echo "Dry run finished: nothing was changed."
  return 0
}

# One compound command, so bash has read all of it before git touches this file.
{ main; status=$?; echo; read -r -p "Press Enter to close..."; exit $status; }
