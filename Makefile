# Pipeline entry points. Run `make help` for the list.
PY := uv run python
AGENT_MINING_URL := https://github.com/labri-progress/agent-mining
AGENT_MINING_COMMIT := 7641d3a

.PHONY: help setup external check test lint pilot-markers pilot-select

help:  ## Show available targets
	@grep -E '^[a-z_-]+:.*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-16s %s\n", $$1, $$2}'

setup: external  ## Install the environment (uv) and the pinned agent-mining clone
	uv sync

external:  ## Clone agent-mining at the pinned commit into external/ (read-only)
	@test -d external/agent-mining/.git || git clone -q $(AGENT_MINING_URL) external/agent-mining
	git -C external/agent-mining checkout -q $(AGENT_MINING_COMMIT)

check:  ## T01: verify prerequisites and inputs, write reports/environment.txt
	$(PY) -m agents_in_the_wild.setup_check

test:  ## Run unit tests
	uv run pytest -q

lint:  ## Lint and check formatting
	uv run ruff check src tests
	uv run ruff format --check src tests

pilot-markers:  ## T03: write reports/pilot/marker_table.csv
	$(PY) -m agents_in_the_wild.pilot.marker_table

pilot-select:  ## T02: repository metadata (GraphQL) -> funnel, java_go_repos.csv, pilot_order.csv
	$(PY) -m agents_in_the_wild.pilot.select_repos
