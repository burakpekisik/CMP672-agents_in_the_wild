# Pilot validation report (T06)

All numbers are computed by `python -m agents_in_the_wild.pilot.validate` from `data/pilot/` and
`validation/pilot/`. API calls were made only for the sampled PRs (read-only, cached in
`validation/pilot/api_cache/`).

## 6.1 APR precision (manual)

Sample: 30 APRs drawn with seed 672 (`validation/pilot/apr_precision_sample.csv`).
The sample mirrors the APR population, which is concentrated in few repositories; repositories in the sample:
github/gh-aw (21), helixml/helix (2), camunda/connectors (2), hephaestus-build/Hephaestus (1), Azure/fleet-networking (1), hapifhir/hapi-fhir (1), devantler-tech/ksail (1), stolostron/multicluster-global-hub (1).

Precision = agent / (agent + not_agent): **100.0%** (Wilson 95% CI 88.6%–100.0%), n = 30 (agent 30, not_agent 0); unclear 0. 11 of the 30 verdicts were pre-filled by Claude from API evidence (author account and head branch) instead of opening the PR; see the Note column.

## 6.2 Git vs. API cross-check

Sample: 50 in-scope build/CI PRs (25 APR, 25 HPR; seed 672;
`validation/pilot/crosscheck.csv`). API errors: 0.

### Commit range

| Range | PRs with extra (leaked) commits | PRs with missing commits |
|---|---|---|
| Leakage-safe (`own`) | 4.0% | 2.0% |
| Naive (`H --not default tip`, size only) | 12.0% | 6.0% |

Exact commit-set match of the leakage-safe range: 94.0%.
PRs whose API commit list hit the 250-commit cap: 0.
For the naive range only the size is known, so "extra" means more commits than the API lists.

### State proxies

| Check | Value |
|---|---|
| API `state = closed` among PRs without a merge ref | 100.0% |
| `merged_proxy` agrees with API `merged` | 84.0% (TP 27, FP 0, FN 8, of which 7 merged into a non-default branch) |
| Inside the study window by first commit author date (git) | 100.0% |
| Inside the study window by API `created_at` | 98.0% |
| Agreement of the two window decisions | 98.0% |
| Median days from first commit to PR creation | 0 |
| Draft PRs (not visible in git) | 12.0% |
| Base branch is not the default branch | 14.0% |

### PR-level agent markers missed by git

PRs labelled HPR or mixed by git whose API data show an agent author account, an agent head-ref prefix,
an agent label or an agent footer in the body: **1**
(HPR 1, mixed 0).

| pr_url | git_label | api_author_login | api_head_ref | api_agent_labels | api_body_agent_footer |
|---|---|---|---|---|---|
| https://github.com/devantler-tech/ksail/pull/5697 | hpr | devantler | claude/ssh-remote-exec |  | False |

## 6.3 Mixed PRs from Copilot review suggestions

Mixed PRs of subtype `copilot_review_suggestion` among in-scope build/CI PRs: **115**;
10 sampled into `validation/pilot/mixed_sample.xlsx` for manual confirmation
(PRs that left the population after the Q7 rule fix are kept in `validation/pilot/mixed_sample_dropped.csv`).
Verdicts: not_agent (human PR, mixed label confirmed) 9, agent 1, unclear 0,
missing 0; 9 of them were filled in by Claude from git and API evidence (see the Note column).

## Slide 13 insights

**Squash-merge leakage.** With the naive range (PR head minus the default-branch tip), 12.0% of the sampled PRs contain more commits than the API lists; with the leakage-safe range (also excluding other branch tips and earlier PR heads, and using the pre-merge target state for merged PRs) the share is 4.0%. The naive range also misses commits in 6.0% of the PRs (3 of these 3 are merge-committed PRs whose head is already on the default branch, giving an empty naive range), versus 2.0% for the leakage-safe range. 2 PR(s) still show extra commits with the leakage-safe range; 2 of them target a branch other than the default branch, which git cannot see (`validation/pilot/crosscheck.csv`).

**Reviewer-suggestion noise.** 115 in-scope build/CI PRs carry a Copilot co-author trailer only through accepted review suggestions (`Apply suggestion…` commits, and "Update <file>" or "Potential fix for pull request finding" commits co-authored by the Copilot code-review identity; open question Q7). Counting such commits as agent markers would turn these human-authored PRs into agent PRs; the pilot labels them mixed and excludes them from both groups. The manual sample in `validation/pilot/mixed_sample.xlsx` confirms or refutes this reading.

## Limitations

Git cannot see: PR author account, title/body, labels, draft state, open/closed state, base branch, CI results,
reviews and comments. Branch names are visible only when the PR's head branch still exists in the repository.
Stars and language are read at collection time, not at PR time. The pilot's counts are a feasibility estimate;
the final sample is collected through the API. The cross-check sample is small; shares are indicative only.
