# T02 – Repository selection (GitHub GraphQL, metadata only)

## Goal
Reproduce the funnel on slide 10: 10,278 listed → reachable → Java/Go, non-fork, non-archived, ≥10 stars.

## Steps
1. Parse `owner/name` from `github_url` (strip trailing `/`, `.git`, case-insensitive dedupe; report duplicates).
2. Query GitHub GraphQL with `gh api graphql` in batches of 50 aliased `repository(owner:, name:)` lookups.
   Fields: `nameWithOwner, isFork, isArchived, isPrivate, stargazerCount, primaryLanguage { name },
   defaultBranchRef { name }, createdAt, pushedAt, diskUsage`, plus build-file presence on the default branch:
   `pom: object(expression: "HEAD:pom.xml") { id }`, `gradle: object(expression: "HEAD:build.gradle") { id }`,
   `gradleKts: object(expression: "HEAD:build.gradle.kts") { id }`, `gomod: object(expression: "HEAD:go.mod") { id }`.
3. Handle failures per repo, not per batch: a `NOT_FOUND` / null result → `status = unreachable`;
   if the returned `nameWithOwner` differs from the listed one → `renamed = true` (keep it, dedupe on the
   returned name). Respect rate limits: read `rateLimit { remaining resetAt }` in each query and sleep when low.
   Cache raw responses in `data/raw/repo_meta/batch_XXXX.json` so a rerun does not re-query.
4. Write `data/raw/repos_metadata.csv` (one row per listed URL, all fields + `status`, `renamed`).
5. Apply the selection rule and write `data/processed/java_go_repos.csv`.
   Do **not** filter on build-file presence; only report how many selected repos lack a root build file.
6. Write the pilot order: shuffle `java_go_repos.csv` with seed 672 and save
   `data/processed/pilot_order.csv` (`rank, owner, name, default_branch, primary_language, stars`).

## Output: funnel counts (save to `data/processed/funnel.json`)
`listed, unique, reachable, renamed, java_or_go, not_fork, not_archived, stars_ge_10, java_go_selected,
 selected_java, selected_go, selected_without_root_build_file`
Apply the filters in this order and report the count after each one.

## Acceptance criteria
- Every listed URL appears exactly once in `repos_metadata.csv`.
- `funnel.json` counts are monotonically non-increasing along the filter chain.
- Print the funnel and compare it with the slide (10,278 → 1,269). A different final number is acceptable
  (stars and languages change over time); explain the difference in the T02 summary, do not tune filters
  to hit 1,269.
