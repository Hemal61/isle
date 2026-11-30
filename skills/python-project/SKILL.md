---
name: python-project
description: Use when creating or changing a Python project, package or script with tests.
---
1. Look first: read pyproject.toml / requirements and the files you will touch.
2. Keep functions small and typed (type hints on parameters and returns).
3. Put tests in tests/ (or test_*.py next to the code) using plain pytest functions.
4. After each change run the tests with run_tests and fix failures before moving on.
5. If the project uses uv, run tools with `uv run …`; never install packages without asking.
6. Finish with a short summary: files changed, how to run it, test result.
