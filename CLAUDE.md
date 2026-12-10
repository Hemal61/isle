# Notes for AI coding agents (Claude Code and others)

Read CONTRIBUTING.md first; it is the source of truth. The rules that matter most:

- **If any CI check or test fails (unit, web UI, native UI, lint, types, coverage), fix it.** Find the
  root cause and push the fix to the same PR. Never skip, disable or weaken a test, and never lower
  the coverage floor, to get green. Re-run a job only once, and only for an infrastructure error.
  A failure that's already on `main` gets fixed too, in the PR that finds it.
- Run `make check` before pushing (lint, tests with coverage, browser tests). For the native app:
  `make shell-test` and `make shell-ui-test` on a Mac.
- UI changes get a browser test in `tests/ui/`; native-shell changes get an XCUITest in `macos/UITests/`.
- Tests never use a real model, the network, the real Keychain or the real data folder
  (use the fake provider and a throwaway `ISLE_HOME`).
- Ask before installing anything outside `.venv` or touching files outside this repository.
