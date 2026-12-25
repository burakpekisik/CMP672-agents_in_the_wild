# RQ1 findings

How do agent-authored and human-authored build/CI pull requests differ in CI outcome, acceptance, and revision effort?

**Main finding.** Agent-authored PRs (APRs) passed CI slightly more often in the API data and merged sooner among PRs that merged. The adjusted merge odds ratio was close to one and its confidence interval included one. The adjusted last-commit CI result still favored APRs.

**Read with the robustness checks.** The CI advantage is not significant in an average repository, and the shorter merge time reflects which repositories the APRs come from. The build/CI-edit difference persists after adjustment. [RQ1 robustness](rq1-robustness.md)

## Analysis set and measures

The GitHub API dataset contained 78,823 candidate PR records. PR-level eligibility left 67,842 APRs and human-authored PRs (HPRs) in 440 repositories. Requiring at least three APRs and three HPRs per repository yielded **22,578 APRs and 44,363 HPRs in 424 repositories**. The analysis covers closed, non-draft build/CI PRs created between January 1 and September 30, 2026. `github/gh-aw` contributed 31.9% of the APRs. [RQ1 population and metrics](../../reports/analysis/rq1_summary.json)

For PRs opened as drafts, follow-up measures start at the first ready-for-review event. For PRs opened ready, they start at creation. Merge commits, identified by parent count, are excluded from follow-up measures. The last column below reports an odds ratio (OR) and 95% confidence interval for binary outcomes or Cliff’s delta (δ) for continuous outcomes. An OR above 1 or a positive δ indicates a higher value for APRs. Holm correction covers all 11 comparisons in the table. [Review anchor and merge-commit decisions](../../reports/open_questions.md#q12--follow-up-commits-of-draft-created-prs-notably-copilot-decision-7-2026-12-06)

## Main comparisons

The APR and HPR columns report percentages for binary outcomes and medians for other measures. The observed counts are the denominators used in each test.

| Measure | APR | HPR | Observed APR / HPR | Holm p | Effect |
|---|---:|---:|---:|---:|---|
| First-commit CI pass | 63.8% | 62.5% | 10,276 / 27,225 | 0.018 | OR 1.06 [1.01, 1.11] |
| Last-commit CI pass | 79.2% | 77.3% | 17,502 / 38,507 | <0.001 | OR 1.12 [1.07, 1.17] |
| Failed checks at last commit | 0 | 0 | 18,196 / 39,541 | <0.001 | δ −0.02 |
| Merged | 90.2% | 87.7% | 22,578 / 44,363 | <0.001 | OR 1.28 [1.22, 1.35] |
| Follow-up commits | 1 | 0 | 22,578 / 44,363 | <0.001 | δ 0.03 |
| Agent-marked follow-up commits | 0 | 0 | 22,578 / 44,363 | <0.001 | δ 0.41 |
| Other follow-up commits | 0 | 0 | 22,578 / 44,363 | <0.001 | δ −0.28 |
| Lines changed in review | 1 | 0 | 22,578 / 44,363 | <0.001 | δ 0.05 |
| Build/CI edited in review | 24.7% | 19.4% | 22,382 / 43,925 | <0.001 | OR 1.36 [1.31, 1.41] |
| Review comments per PR | 1 | 0 | 22,578 / 44,363 | <0.001 | δ 0.10 |
| Time to merge in hours | 4.1 | 23.1 | 20,360 / 38,924 | <0.001 | δ −0.23 |

All 11 comparisons met the 0.05 threshold after correction. The effects for failed checks, total follow-up commits, lines changed, and review comments were negligible. The follow-up split showed more agent-marked commits and fewer other commits on APRs. The merge-time comparison is conditional on a PR having merged. [Main metrics and test denominators](../../data/analysis/processed/rq1_metrics_main.csv)

## Adjusted outcomes and sensitivity

The mixed-effects models include a repository random intercept and adjust for change category, dependency-only updates, initial PR size, and author association. Estimates compare APRs with HPRs after adjustment.

| Model outcome | Complete cases | Adjusted OR | 95% CI | p |
|---|---:|---:|---:|---:|
| Merged | 66,490 | 0.934 | [0.868, 1.004] | 0.064 |
| Last-commit CI pass | 55,605 | 1.183 | [1.113, 1.258] | <0.001 |

- Restricting the comparison to 18,494 HPRs whose authors had no observed agent traces in the same repository made both unadjusted CI comparisons nonsignificant after Holm correction. The adjusted last-commit CI estimate remained above 1 (OR 1.10, p = 0.025). [Sensitivity metrics](../../data/analysis/processed/rq1_sensitivity.csv)
- Excluding `github/gh-aw` narrowed the median merge-time gap to 17.9 versus 23.3 hours. The adjusted merge OR was 0.92 (p = 0.017). Using an APR commit-marker threshold of at least half instead of more than half yielded 426 eligible repositories and adjusted ORs of 0.94 for merge and 1.19 for last-commit CI. [Model estimates](../../data/analysis/processed/rq1_models.csv)

## Differences by agent and change category

Among PRs with a last-commit CI signal, pass rates were 81.0% for Claude Code, 82.4% for Codex, 85.5% for Cursor, and 74.8% for Copilot, against 77.3% for HPRs. Copilot had a 91.7% merge rate and Cursor had an 82.1% merge rate, against 87.7% for HPRs. Each agent comparison uses all HPRs as the reference group. The comparisons are exploratory. [Per-agent results](../../data/analysis/processed/rq1_by_agent.csv)

Last-commit CI pass rates were 80.3% versus 77.6% in build-only PRs and 78.5% versus 75.7% in CI-only PRs. Both differences met the Holm-corrected threshold. The corresponding rates for PRs touching both were 79.3% and 78.2% (Holm p = 0.258). [Per-category results](../../data/analysis/processed/rq1_by_category.csv)

CI estimates describe PRs with observable signals, and first-commit CI coverage differs between APRs and HPRs. Agent labels depend on detectable markers, and the study is observational. Interpret the differences as associations within the analyzed repositories.

Run `make analysis-rq1` from the repository root to regenerate the analysis. The mixed-effects models use R with `lme4`. [Full generated report](../../reports/analysis/rq1_report.md) · [LaTeX table](../../reports/analysis/table_rq1.tex)
