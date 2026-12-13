# Common tasks. Run `make help` to list them.
.DEFAULT_GOAL := help
UV ?= uv

.PHONY: help setup lint format typecheck test cov eval eval-hard app run shell shell-test native clean

help: ## List the tasks
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  \033[36m%-10s\033[0m %s\n", $$1, $$2}'

setup: ## Install dependencies (asks nothing, changes only .venv)
	$(UV) sync --group ci --extra desktop --inexact  # --inexact keeps mlx-vlm ("Enable image understanding")

lint: ## ruff check, ruff format --check and mypy
	$(UV) run ruff check .
	$(UV) run ruff format --check .
	$(UV) run --group ci mypy

format: ## Auto-fix lint and formatting
	$(UV) run ruff check --fix .
	$(UV) run ruff format .

typecheck: ## mypy only
	$(UV) run --group ci mypy

test: ## Run the test suite
	$(UV) run pytest -q

cov: ## Tests with a coverage report
	$(UV) run --group ci pytest -q --cov --cov-report=term

.PHONY: ui-test check
ui-test: ## Browser tests of the web UI (Playwright + Chromium, installed into .venv and its cache)
	$(UV) run --group ui playwright install chromium
	$(UV) run --group ui pytest tests/ui -q

check: lint cov ui-test ## Everything CI checks, before you push

eval: ## Run the 20-task basic agent eval against the configured model
	$(UV) run isle-eval

eval-hard: ## Run the 20 harder tasks, 3 times each (reports pass rate and pass-every-run)
	$(UV) run isle-eval --suite hard --repeat 3

app: ## Build Isle.app (the double-click launcher)
	./launcher/make_app.sh

native: ## Make the Dock's Isle the native app (keeps "Isle (legacy).app"; never quits a running Isle)
	./launcher/install_native.sh

shell: ## Build the native Swift shell (macos/build/Isle.app, ad-hoc signed)
	./macos/make_shell_app.sh

.PHONY: shell-ui-test
shell-ui-test: ## UI tests of the native app (XCUITest; needs `brew install xcodegen`; never touches your real Isle)
	./macos/run_ui_tests.sh

shell-test: ## Swift unit tests for the native shell
	cd macos && xcodebuild -scheme IsleShell -destination 'platform=macOS' -derivedDataPath .build-xcode test -quiet

run: ## Start Isle in its window
	$(UV) run --extra desktop isle

clean: ## Remove caches
	rm -rf .pytest_cache .ruff_cache .mypy_cache .coverage coverage.xml macos/build macos/.build-xcode
