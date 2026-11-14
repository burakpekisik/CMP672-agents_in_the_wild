# Study protocol

Study: **"Do AI Agents Fail in the Wild? An Empirical Study of AI Agents vs. Humans in Build and CI Tasks"**
(CMP 672, Hacettepe University).

This file is the versioned source of the study's fixed definitions. The numeric parameters live in
`configs/study.toml` and `configs/pilot.toml`. A definition changes only after group agreement, recorded as an
ADR in `docs/decisions/`. Ambiguous cases met during the work are collected in `reports/open_questions.md`.

## Stages

| Stage | Goal | Code | Outputs |
|---|---|---|---|
| Pilot (git-only) | Estimate whether enough data exists; validate the classification rules. Does **not** answer RQ1/RQ2. | `src/agents_in_the_wild/pilot/` | `data/pilot/`, `validation/pilot/`, `reports/pilot/` |
| Mining (GitHub API) | Collect the final sample. | `src/agents_in_the_wild/mining/` | `data/mining/`, … |
| Analysis | Answer RQ1/RQ2. | `src/agents_in_the_wild/analysis/` | `reports/analysis/` |

## Ground rules

1. **No invented numbers.** Every reported number is computed by a script from files in `data/` or
   `validation/`. If a number cannot be computed, report `NOT AVAILABLE` and say why.
2. **Pilot PR data comes from git only** (`refs/pull/*/head`). The GitHub API is used only for repository
   metadata and small validation samples, via `gh api` / `gh api graphql`, read-only. Tokens are never
   printed, logged or saved.
3. **Reproducibility.** Agent Mining Repository pinned to commit `7641d3a`; random seed `672` everywhere;
   tool versions recorded in `reports/environment.txt`.
4. **Resumable and bounded.** Long steps write per-repository outputs and a done-marker; clones are deleted
   after scanning; errors and timeouts are logged and the run continues.

## Fixed definitions

- **Sampling frame:** `projects_with_agent_traces.csv` of the Agent Mining Repository (10,278 repos;
  columns `github_url, file_heuristics, git_ignore_file_heuristics, commit_pr_heuristtics` – note the typo).
- **Repository selection:** primary language reported by GitHub is Java or Go; not a fork; not archived;
  at least 10 stars.
- **Study window:** PRs created between 2026-01-01 and 2026-09-30 (inclusive). In the git pilot, the
  creation date is approximated by the author date of the PR's first own commit.
- **Closed PRs only.** In the git pilot, a PR that still has a `refs/pull/<n>/merge` ref is treated as open
  and excluded (proxy, validated in T06). Draft state cannot be observed in git.
- **Build/CI PR:** modifies at least one file matching the patterns in `docs/tasks/pilot/T03_heuristics.md`.
  A change to `go.sum` alone does not qualify.
- **Author type:**
  - **APR (agent-authored):** a PR-level agent marker (agent account as author, agent branch prefix such as
    `codex/`, `copilot/`, `cursor/`, `claude/`, the "Generated with Claude Code" footer, or an agent label),
    **or** its first commit or more than half of its commits carry commit-level markers (agent author
    accounts or co-author e-mails such as `noreply@anthropic.com`, `cursoragent@cursor.com`).
    E-mail and account heuristics are preferred over name-based ones (Robbes et al.).
  - **HPR (human-authored):** no agent marker and the author is not a bot (bot list of the Agent Mining
    Repository, or a `[bot]` suffix, e.g. Dependabot, Renovate).
  - **Mixed:** agent traces that do not meet the APR definition (e.g. a human PR in which a reviewer's
    Copilot suggestion was accepted). Excluded from both groups, but counted.
  - **Bot:** authored by a bot. Excluded, but counted.
- **Eligible repository:** at least 3 APR **and** at least 3 HPR build/CI PRs in the study window.

**Known discrepancy:** the paper says "more than half" of the commits, slide 11 says "≥50%". The threshold
is a parameter (`gt_half` default, `ge_half` alternative); both counts are reported (open question Q1).

## Limitations (state in every report)

Git cannot see: PR author account, title/body, labels, draft state, open/closed state, base branch,
CI results, reviews and comments. Branch names are visible only when the PR's head branch still exists in
the repository. Stars and language are read at collection time, not at PR time. The pilot's counts are a
feasibility estimate; the final sample is collected through the API.
