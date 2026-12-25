# Pipeline entry points. Run `make help` for the list.
PY := uv run python
AGENT_MINING_URL := https://github.com/labri-progress/agent-mining
AGENT_MINING_COMMIT := 7641d3a

.PHONY: help setup external check test lint pilot-markers pilot-select pilot-scan pilot-inspect pilot-classify pilot-validate pilot-verdicts pilot-report pilot mining-scan mining-classify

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

pilot-scan:  ## T04: git-only PR scan of the first PILOT_N repositories (resumable)
	$(PY) -m agents_in_the_wild.pilot.scan.run_scan

pilot-inspect:  ## T04: example PR records, own-range subjects, observed agent identities
	$(PY) -m agents_in_the_wild.pilot.scan.inspect_scan

pilot-classify:  ## T05: classify PRs, repo summary, eligibility curve
	$(PY) -m agents_in_the_wild.pilot.classify

pilot-validate:  ## T06: validation samples, git-vs-API cross-check, precision
	$(PY) -m agents_in_the_wild.pilot.validate

pilot-verdicts:  ## T06: (re)create the Excel verdict sheets if missing (never overwrites)
	$(PY) -m agents_in_the_wild.pilot.verdict_sheets export

pilot-report:  ## T07: pilot_summary.json, pilot_report.md, figure, paper paragraph
	$(PY) -m agents_in_the_wild.pilot.report

mining-scan:  ## F2: git-only PR scan of all selected repositories into data/mining (resumable)
	AITW_STAGE=mining $(PY) -m agents_in_the_wild.pilot.scan.run_scan

mining-classify:  ## F2: classify the mining scan, repo summary, eligibility
	AITW_STAGE=mining $(PY) -m agents_in_the_wild.pilot.classify

pilot: pilot-markers pilot-select pilot-scan pilot-classify pilot-validate pilot-report  ## Whole pilot, in order

.PHONY: mining-ci-logs
mining-ci-logs:  ## F1: archive failed PR workflow-run logs of Sept 2026 (API, resumable)
	$(PY) -m agents_in_the_wild.mining.ci_logs

.PHONY: mining-api mining-api-measure mining-flatten
mining-api:  ## F4: collect authoritative PR data via GraphQL for the candidate PRs (resumable; background: nohup)
	$(PY) -m agents_in_the_wild.mining.api_collect

mining-api-measure:  ## F3: measure GraphQL cost on 20 repositories and extrapolate
	$(PY) -m agents_in_the_wild.mining.api_collect --measure

mining-flatten:  ## F4: flatten raw API data into data/mining/processed/api_prs.csv.gz, eligibility_api.csv
	$(PY) -m agents_in_the_wild.mining.api_flatten

.PHONY: mining-ready
mining-ready:  ## Decision 7: draft/ready-for-review events of every PR -> data/mining/processed/review_anchor.csv (resumable)
	$(PY) -m agents_in_the_wild.mining.ready_events

.PHONY: mining-ci-conclusions
mining-ci-conclusions:  ## F4: success/neutral/skipped check counts per PR from raw/api -> data/mining/processed/ci_conclusions.csv.gz
	$(PY) -m agents_in_the_wild.mining.ci_conclusions

.PHONY: mining-parents
mining-parents:  ## Decision 8: parent count of every PR commit -> data/mining/processed/commit_parents.csv.gz (resumable)
	$(PY) -m agents_in_the_wild.mining.commit_parents

.PHONY: analysis-rq1
analysis-rq1:  ## F5: RQ1 tests, mixed models (R), breakdowns, sensitivity, report and Table V
	$(PY) -m agents_in_the_wild.analysis.rq1

.PHONY: analysis-rq1-robustness
analysis-rq1-robustness:  ## F5: RQ1 robustness (build/CI-edit model, random slopes, cluster bootstrap, mixed PRs as HPR)
	$(PY) -m agents_in_the_wild.analysis.rq1_robustness

.PHONY: analysis-rq2-repair-sample
analysis-rq2-repair-sample:  ## Decision 8: repair the frozen RQ2 sample after the merge-commit fix (keeps kept rows, never redraws)
	$(PY) -m agents_in_the_wild.analysis.rq2 repair-sample

.PHONY: analysis-rq2-sample analysis-rq2-evidence analysis-rq2-diffs analysis-rq2-assign analysis-rq2-packets analysis-rq2-llm-batches analysis-rq2-llm-collect analysis-rq2-llm-check analysis-rq2-sheets-validation analysis-rq2-sheets-review analysis-rq2-kappa analysis-rq2-report
analysis-rq2-sample:  ## F6: RQ2 population and frozen stratified sample (never overwrites; --force to redraw)
	$(PY) -m agents_in_the_wild.analysis.rq2 sample

analysis-rq2-evidence:  ## F6: RQ2 evidence per sampled PR (GraphQL cache + archived CI logs; resumable)
	$(PY) -m agents_in_the_wild.analysis.rq2 evidence

analysis-rq2-diffs:  ## F6: build/CI diffs of the follow-up commits of the sampled PRs (REST, resumable)
	$(PY) -m agents_in_the_wild.analysis.rq2 diffs

analysis-rq2-assign:  ## F6: seeded disjoint split of the validation rows among coders A/B/C (never overwrites)
	$(PY) -m agents_in_the_wild.analysis.rq2 assign

analysis-rq2-packets:  ## F6: one evidence packet per sampled PR for the LLM coder (resumable, never overwrites)
	$(PY) -m agents_in_the_wild.analysis.rq2 packets

analysis-rq2-llm-batches:  ## F6: fixed LLM batch lists (coding/llm_batches/batch_*.txt; never overwrites)
	$(PY) -m agents_in_the_wild.analysis.rq2 llm-batches

analysis-rq2-llm-collect:  ## F6: merge the LLM coder's batch outputs (coding/llm_raw/*.jsonl) into coding_LLM.csv
	$(PY) -m agents_in_the_wild.analysis.rq2 llm-collect

analysis-rq2-llm-check:  ## F6: validate coding_LLM.csv (rows, codebook, confidence, prompt hash)
	$(PY) -m agents_in_the_wild.analysis.rq2 llm-check

analysis-rq2-sheets-validation:  ## F6: blind validation sheets of the human coders (.xlsx never overwritten) + import
	$(PY) -m agents_in_the_wild.analysis.rq2 sheets --phase validation

.PHONY: analysis-rq2-sheets-human
analysis-rq2-sheets-human:  ## RQ2: export and import blind full human coding sheets after failed validation
	$(PY) -m agents_in_the_wild.analysis.rq2 sheets --phase human

analysis-rq2-sheets-review:  ## F6: review assignment + review sheets showing the LLM code (needs coding_LLM.csv) + import
	$(PY) -m agents_in_the_wild.analysis.rq2 sheets --phase review

analysis-rq2-kappa:  ## F6: human-vs-LLM kappa on the validation rows, disagreements and adjudication template
	$(PY) -m agents_in_the_wild.analysis.rq2 kappa

analysis-rq2-report:  ## F6: final codes with precedence, rq2_summary.json, rq2_report.md and Table VI
	$(PY) -m agents_in_the_wild.analysis.rq2 report
