# T04 – Git-only PR scan

## Goal
For each repository in `pilot_order.csv` (first `PILOT_N` ranks), extract every PR that may fall in the
study window, with its own commits and changed files, **using git only**.

## Per-repository procedure (`src/scan/scan_repo.py`)
1. `git ls-remote` the repo for `refs/pull/*/head`, `refs/pull/*/merge`, `refs/heads/*` and `HEAD`.
   Record: number of PR refs, which PRs have a `merge` ref, all branch tips, default branch.
2. **Find the first relevant PR number.** PR numbers grow with creation time. Binary-search the PR numbers by
   fetching single heads with `--depth=1` and reading the committer date; find the smallest number whose head
   date is ≥ `PROBE_FROM`, then subtract a safety margin of 5% of the PR count (min 20).
   Log the probe steps.
3. Init a bare repo and fetch with `--filter=blob:none --shallow-since=SHALLOW_SINCE`:
   the default branch, all `refs/heads/*`, and the PR heads from the first relevant number upwards
   (refspecs in chunks of 200, into `refs/pr/<n>`).
4. **Commit range of PR n (leakage-safe).**
   `own = git rev-list --reverse --topo-order H --not <EXCLUDE>` where `H` is the PR head and `EXCLUDE` is:
   - the default branch tip,
   - every other branch tip **except** branches whose tip equals `H` (the PR's own branch, if still present),
   - the heads of all other PRs with a smaller number.
   Also compute the naive range `git rev-list H --not <default branch tip>` and store only its size
   (`naive_commit_count`) for the leakage check in T06.
   If `own` is empty, set `empty_range = true` and do not fall back silently.
   *Why:* without the target branch, commits of earlier squash-merged PRs and of long-lived branches leak
   into the range (slide 13, "Squash-Merge Leakage").
5. Per commit in `own`: sha, author name/e-mail/date, committer name/e-mail/date, subject, full message
   trailers (`Co-authored-by`), parent count, changed paths (`git diff-tree --no-commit-id --name-only -r <sha>`;
   for merge commits diff against the first parent: `git diff-tree --name-only -r <sha>^1 <sha>`), and the marker hits from T03.
6. Per PR: `number, head_sha, has_merge_ref, own_branch` (name of a branch whose tip equals `H`, else null),
   `commit_count, naive_commit_count, empty_range, first_commit_author_date, last_commit_author_date,
   changed_paths` (union), `build_ci_hits` (path, category, pattern, extension flag),
   `merged_proxy` (H reachable from the default branch, or a default-branch commit subject ending in `(#n)`
   or equal to `Merge pull request #n …`), and the per-commit list.
7. Write `data/raw/pr_scan/<owner>__<name>.jsonl` (one PR per line), then `.done`. Delete the clone.

## Driver (`src/scan/run_scan.py`)
- Process repos in rank order with `WORKERS` parallel workers; skip repos with a `.done` marker.
- Per repo timeout `REPO_TIMEOUT_MIN`; on timeout or error write a row to `data/raw/scan_log.csv`
  (`rank, repo, status [ok|timeout|error|unreachable], pr_refs, prs_in_scope, seconds, error`) and continue.
- Run the first 20 ranks, stop, and show me: scan log, 3 example PR records, the observed agent accounts for
  the strong-marker list (T03 §3.2). Continue to `PILOT_N` only after my approval.

## Acceptance criteria
- For 5 random PRs from different repos, print `own` commit subjects next to each other so I can eyeball them.
- No clone directories remain after the run; `scan_log.csv` has one row per attempted repo.
