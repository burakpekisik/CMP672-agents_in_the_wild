# T05 – Classification and aggregation

## Goal
Turn the raw scan into APR / HPR / mixed / bot build/CI PRs and repository eligibility.

## Steps (`src/classify.py`)
1. **Scope filters**, in this order, counting what each removes:
   `empty_range` → `has_merge_ref` (open-PR proxy) → `first_commit_author_date` outside
   [WINDOW_START, WINDOW_END] → not a build/CI PR (no build/CI hit; `go.sum`-only counts as no hit).
2. **Author type** for each remaining PR, using strong markers only:
   - `own_branch` matches an agent `branch_name_prefix` → APR (PR-level marker; branch known).
   - else first commit has a strong marker, or the share of commits with a strong marker satisfies
     `APR_COMMIT_THRESHOLD` → APR. Commits flagged `copilot_review_suggestion` do not count as marked.
   - else first commit author is a bot (T03 §3.4) → bot.
   - else any commit has a strong marker or `copilot_review_suggestion` → mixed
     (subtype `copilot_review_suggestion` or `other`).
   - else → HPR; set `weak_marker = true` if any weak marker fired.
   Compute the APR decision for **both** thresholds (`gt_half`, `ge_half`) and keep both columns;
   the main label uses the configured one.
   - `agent_tool`: tool of the first strong marker; `multiple` if strong markers name different tools.
   - Review-assistant tools (T03 §3.2) → label `review_assistant`, not APR.
3. **Change category:** `build`, `ci`, or `both`; `extension_only = true` if the PR qualifies only through an
   extension pattern.

## Outputs
- `data/processed/pr_classified.csv`: one row per PR after step 1 with all labels and the filter that removed it
  (if any). Include `pr_url = https://github.com/<owner>/<name>/pull/<n>`.
- `data/processed/repo_summary.csv`: per repo `rank, apr, hpr, mixed, bot, review_assistant, eligible`
  (eligible = apr ≥ MIN_APR and hpr ≥ MIN_HPR), plus the same counts for build-only and ci-only.
- `data/processed/eligibility_curve.csv`: `repos_inspected, eligible_so_far` in rank order, counting only
  repos with scan status `ok`.
- `data/processed/apr_by_agent.csv`, `data/processed/filter_counts.csv`.

## Acceptance criteria
- Label counts add up: every in-scope PR has exactly one label.
- Print the headline numbers: repos inspected (ok / failed), APR, HPR, mixed, bot, review assistant,
  eligible repos, and APR under the alternative threshold.
