# T06 – Validation

## 6.1 APR precision (manual, by me)
1. Draw `PRECISION_SAMPLE` APRs at random (seed 672) from `pr_classified.csv` and write
   `validation/apr_precision_sample.csv`: `pr_url, repo, number, agent_tool, marker_evidence`
   (the strong markers that fired, with commit sha), and empty columns `verdict` (`agent`, `not_agent`, `unclear`)
   and `note`.
2. To speed up my check, add read-only API evidence per PR with `gh api repos/<o>/<r>/pulls/<n>`:
   author login, head ref name, labels, and whether the body contains an agent footer. Do **not** fill `verdict`;
   I fill it after opening each PR.
3. After I fill it: `precision = agent / (agent + not_agent)` with a Wilson 95% interval; report `unclear`
   separately. Save to `validation/apr_precision_result.json`.

## 6.2 Git vs. API cross-check (automatic)
Sample `LEAKAGE_SAMPLE` build/CI PRs (25 APR, 25 HPR; seed 672). For each, call
`gh api repos/<o>/<r>/pulls/<n>` and `gh api repos/<o>/<r>/pulls/<n>/commits --paginate`, cache the JSON in
`validation/api_cache/`, and compare:
- **commit range:** commits in git `own` vs. API list → extra (leaked) and missing commits, for the leakage-safe
  range and for the naive range (`naive_commit_count`). Report the share of PRs with leakage under each.
- **state proxies:** `has_merge_ref` vs. API `state`; `merged_proxy` vs. API `merged`;
  `first_commit_author_date` vs. API `created_at` (share inside the study window under both);
  `draft` share (cannot be seen in git).
- **target branch:** share of PRs whose API `base.ref` is not the default branch.
- **PR-level markers missed by git:** API author is an agent account, head ref has an agent prefix, or an agent
  label/footer exists, while git labelled the PR HPR or mixed.

## 6.3 Mixed category check
List all PRs labelled mixed with subtype `copilot_review_suggestion`; sample up to 10 into
`validation/mixed_sample.csv` for my manual confirmation (same verdict columns as 6.1).

## Output
`reports/validation_report.md` with the tables above, the precision result (or "pending manual verdicts"),
and one paragraph per slide-13 insight (squash-merge leakage, reviewer-suggestion noise) stating what the
numbers show. Use API calls only for the sampled PRs.
