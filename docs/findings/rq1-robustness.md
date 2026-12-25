# RQ1 robustness checks

Do the RQ1 differences hold after accounting for repositories and for the excluded mixed PRs?

**Main finding.** One difference holds in every check: agent-authored PRs (APRs) have build/CI files edited in review more often than human-authored PRs (HPRs). The CI advantage is not significant in an average repository. The shorter merge time of APRs comes from the repositories they belong to.

These checks add to the [RQ1 findings](rq1.md) and leave the published RQ1 outputs unchanged. Every number below is in the [generated report](../../reports/analysis/rq1_robustness.md) or its [JSON source](../../reports/analysis/rq1_robustness.json).

## What was checked

| Check | Question | Method |
|---|---|---|
| Build/CI edits in review | Does the raw 24.7% versus 19.4% difference survive adjustment? | The mixed model of the paper, with the same covariates, for `buildci_changed_review` |
| Random slope | Does the APR effect hold in an average repository? | `(1 + author_type \| repo)` instead of `(1 \| repo)` |
| Repository clustering | Do the 11 metrics hold when PRs of one repository are not treated as independent? | Bootstrap over repositories (10,000 replicates) and a comparison within repositories only |
| Mixed PRs | Does excluding mixed PRs (EC3) bias the HPR group? | All mixed PRs counted as HPRs, with repository eligibility recomputed |
| Executed CI | Do passes without any successful check inflate the CI pass rates? | CI rates and models without the passes whose checks were all skipped or neutral |
| Merge time | Is the shorter merge time an agent effect? | Within-repository comparison, HPR median reweighted to the APR repositories, and time measured from ready for review |

All checks except the mixed-PR one were also run without `github/gh-aw`.

## Mixed models

Adjusted odds ratios for APRs versus HPRs, with 95% confidence intervals. The random intercept estimates one common effect for all repositories. The random slope lets the effect vary and estimates it for an average repository.

| Outcome | Random intercept | Random slope | Intercept, mixed PRs as HPRs | Slope, mixed PRs as HPRs |
|---|---|---|---|---|
| Merged | 0.934 [0.869, 1.004] | 1.004 [0.884, 1.142] | 0.949 [0.884, 1.018] | 1.039 [0.916, 1.178] |
| Last-commit CI pass | 1.183 [1.113, 1.258] | 1.052 [0.947, 1.168] | 1.185 [1.116, 1.259] | 1.078 [0.972, 1.196] |
| Build/CI edited in review | 1.277 [1.212, 1.345] | 1.260 [1.164, 1.364] | 1.146 [1.090, 1.205] | 1.164 [1.075, 1.259] |

- **The effect differs between repositories.** The random slope improves the fit for all three outcomes (likelihood-ratio p < 0.001).
- **CI.** The advantage exists across all PRs but is not established for an average repository. A nonsignificant result does not show that there is no difference.
- **Merge without `github/gh-aw`.** The random-intercept model gives a significant disadvantage (OR 0.915, p = 0.017). It disappears with a random slope (OR 0.998, p = 0.971).
- **Build/CI edits without `github/gh-aw`.** The difference persists (OR 1.284 with a random intercept, 1.269 with a random slope).

## Within-repository differences

The stratified effect compares APRs and HPRs of the same repository only. It is Cliff's delta, or the rate difference for binary metrics. Intervals come from the repository bootstrap.

| Metric | Pooled | Within repositories |
|---|---|---|
| Last-commit CI pass | 0.019 [−0.018, 0.061] | 0.022 [−0.007, 0.056] |
| Merged | 0.024 [−0.000, 0.044] | −0.008 [−0.020, 0.005] |
| Build/CI edited in review | 0.053 [0.035, 0.076] | 0.043 [0.030, 0.056] |
| Follow-up commits | 0.030 [−0.027, 0.120] | 0.089 [0.059, 0.121] |
| Lines changed in review | 0.046 [−0.003, 0.123] | 0.088 [0.060, 0.118] |
| Review comments | 0.104 [0.031, 0.159] | 0.066 [0.038, 0.092] |

Follow-up commits, changed lines, and review comments are also slightly higher for APRs within repositories, but these effects stay below the 0.147 threshold for a negligible effect. Agent-marked follow-up commits are not an independent finding, because HPRs have none by definition.

## Merge time

| Start of the clock | APR median (h) | HPR median (h) | HPR median, reweighted (h) | Within repositories |
|---|---:|---:|---:|---|
| PR creation (as in the paper) | 4.1 | 23.1 | 1.9 | 0.075 [0.035, 0.120] |
| Ready for review | 2.1 | 19.9 | 1.6 | 0.022 [−0.011, 0.057] |

- **Repository mix.** Reweighted means that each repository counts as often as it has merged APRs. The HPR median then falls from 23.1 to 1.9 hours, below the APR median. APRs are concentrated in repositories that merge quickly, above all `github/gh-aw`. Without it, the medians are 17.9 (APR), 23.3 (HPR), and 15.0 hours (HPR reweighted).
- **Draft time.** Measured from creation, APRs merge slightly later than HPRs of the same repository. Part of this is draft time, since APRs are opened as drafts more often. Measured from ready for review, the interval includes zero.
- **Supported wording.** Within repositories there is no evidence that APRs merge sooner. "Agents are slower" is not supported either.

## Mixed PRs

EC3 removed 2,710 PRs. In the pilot, 9 of 10 inspected mixed PRs were human-written. Counting all of them as HPRs is therefore an upper bound on the bias. The HPR rate of build/CI edits rises from 19.4% to 20.3%, and the adjusted OR falls from 1.28 to 1.15 but stays above 1. The pooled difference in total follow-up commits disappears (Holm p = 0.885).

## Executed CI

The CI rule counts success, neutral, and skipped checks as passing. A PR whose checks were all skipped therefore counts as a pass although nothing ran. The raw API responses show that this is rare at the last commit: 71 of the 13,869 APR passes and 80 of the 29,781 HPR passes.

| Last commit | APR pass rate | HPR pass rate | OR, random intercept | OR, random slope |
|---|---:|---:|---|---|
| All passes (as in the paper) | 79.2% | 77.3% | 1.183 [1.113, 1.258] | 1.052 [0.947, 1.168] |
| Passes with a successful check | 79.2% | 77.3% | 1.188 [1.117, 1.264] | 1.053 [0.947, 1.170] |

- **First commit.** The pattern is the same, with 60 APR and 170 HPR passes dropped and an unadjusted OR of 1.06.
- **Unresolved checks.** Another 694 APRs and 1,034 HPRs have checks at the last commit but neither a pass nor a failure, because a check was cancelled, still running, or similar. They have no pass/fail value but do have a failed-check count, which explains the two denominators in the main table.
- **Missing covariates.** The complete-case drops of the models (451 PRs for merge, 404 for CI) all lack the dependency-only status.

## Limits

- The study is observational, so these are associations.
- The models use Wald intervals, and the p-values of these checks are not corrected for multiple testing.
- Within-repository effects are not adjusted for PR size, category, or author association.
- CI results cover only PRs with a usable CI signal. A successful check can also be a non-build check, such as a license agreement or a label check.

## Verification

- The refitted published models agree with the paper: OR 0.934 for merge and 1.183 for CI. The merge p-value is 0.066 instead of 0.064 because of a newer `lme4` (2.1.0 instead of 1.1.38).
- All 22 models converged without warnings.
- On 2026-12-25 the 18 models of the "Mixed models" section and its variant without `github/gh-aw` were refitted once with a second package, `glmmTMB`. The odds ratios agreed within 0.003. Its random-slope intervals were slightly wider and led to the same conclusions. This refit is not part of the repository.
- The CI states and check counts were rebuilt from the raw API responses and equal the published columns for all 78,823 PRs. The successful checks were also counted with separate code and matched.
- The pooled effects equal the published values for all 11 metrics. The within-repository effects were recomputed with separate code and matched.

Run `make analysis-rq1-robustness` to regenerate the report. `make mining-ci-conclusions` rebuilds the check counts and needs the raw API responses in `data/mining/raw/api/`, which are not in Git. The report needs R with `lme4` and `jsonlite` and takes roughly 15 to 20 minutes. The results here used R 4.6.2 in the `rocker/r2u:24.04` container. [Analysis code](../../src/agents_in_the_wild/analysis/rq1_robustness.py) · [Parameters](../../configs/analysis.toml)
