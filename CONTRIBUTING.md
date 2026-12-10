# Contributing

## Set up

```bash
uv sync --extra desktop     # Python 3.12+ and every dependency, into .venv only
```

`uv` is the only tool needed. Don't install packages globally.

## Run

```bash
uv run isle                                          # with the native window
uv run isle --no-window --no-model --port 8771       # headless, for API work
ISLE_HOME=/tmp/isle-dev uv run isle --port 8771  # throwaway data folder
```

Never point experiments at the real data folder (`~/Library/Application Support/Isle`). Use `ISLE_HOME`.

## Before every commit

```bash
make lint     # ruff check, ruff format --check, mypy
make test     # or: make cov (fails under 75% coverage)
make ui-test  # browser tests of the web UI (Playwright + Chromium)
make check    # everything CI checks
```

- **Tests** use fake models (`providers/fake.py`), fake MCP servers (`tests/fixtures/`), fake memory snapshots and a throwaway git repo. They must not need a GPU, the network or the real Keychain (`conftest.py` swaps in an in-memory store).
- **UI changes** get a browser test in `tests/ui/` (real Chromium against the real server with a scripted model). Any console error or uncaught exception on the page fails the test.
- **New behaviour** gets a test. Bugs get a test that fails first.
- **UI changes:** check them in a headless instance with a throwaway `ISLE_HOME`, and look at the result.

## Style

- Python 3.12, type hints everywhere, ruff (line length 110).
- Small, focused modules; docstrings explain *why*.
- User-facing text is plain language: say what happened and what to do next.
- Never weaken: destructive-action prompts, the shell sandbox, Keychain storage, OAuth checks, the request guard, or self-update safeguards.

## Commits

- One feature or fix per commit. The subject line is imperative and under 72 characters (for example "Add model pool with LRU eviction"), and the body explains what and why.
- Commits made with Claude end with a `Co-Authored-By:` line.
- Don't commit generated or personal files. `.gitignore` covers `.venv`, `Isle.app`, model weights, logs, data and notes.

## Docs

Update `README.md`, `docs/FEATURES.md` and `CHANGELOG.md` when you add or change a feature.
