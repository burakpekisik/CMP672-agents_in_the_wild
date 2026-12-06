# Full study (4th deliverable) – plan and fixed decisions

Branch: `feature/ali.pekisik/2026-12-04-full-study`. Deadline: 4th deliverable 2026-12-12, revised 2026-12-26.
Paper source (3rd deliverable, IEEE LaTeX): `.tmp/deliverable3/main.tex` (course material, not tracked).

## Ground rules (in addition to `docs/protocol.md` and `CONTRIBUTING.md`)

- No assumed numbers: every number comes from a script and a data file; unverifiable → `NOT AVAILABLE` + reason.
- GitHub API read-only, through `gh api` / `gh api graphql`; never print or save the token. Keep at least 500 core
  requests / 500 GraphQL points in reserve; respect `retry-after`; one process per API job.
- Resumable: per-repository outputs + done-markers; bulky raw data under `data/*/raw/` stays git-ignored.
- Reuse the pilot code (`src/agents_in_the_wild/`); generalise it instead of copying it. Tests and `make lint` pass.
- Stage layout (ADR 0001): git + API collection = stage `mining` (`src/agents_in_the_wild/mining/`, `data/mining/`,
  `reports/mining/`); RQ1/RQ2 = stage `analysis` (`src/.../analysis/`, `data/analysis/`, `reports/analysis/`).
  Parameters in `configs/mining.toml` / `configs/analysis.toml`.
- One-sentence Conventional Commits; commit only the paths you own (`git add <paths>`); retry on `index.lock`.

## Verified facts (2026-12-04) that shape the design

- Workflow-run logs older than ~90 days return `410 Gone` (tested Apr/Jul/Aug 2026 runs; a 2026-09-22 run still
  served). Logs of September 2026 runs disappear day by day until ~2026-12-29.
- Check runs and their conclusions of Mar–Sep 2026 commits are still served; check-run annotations are served but
  often generic ("Process completed with exit code 2").
- REST 5,000 req/h, GraphQL 5,000 points/h, secondary per-minute limits. PR files endpoint returns ≤ 3,000 files.
  The "250 commits per PR" REST cap is NOT yet verified – verify before relying on it.
- No R and no scipy/statsmodels in the environment yet.

## Decisions (user, 2026-12-04)

1. Archive the still-available CI logs of failed PR-triggered September 2026 runs now (F1).
2. RQ2 evidence: code every sampled PR from review discussion, revision diffs and check-run annotations; use CI logs
   where archived; report the share of PRs with log evidence (minimise data loss).
3. Mixed-effects logistic regression with R `lme4::glmer` (frequentist, as in the paper); the user installs R.
4. Page limit is handled later by the user; implement completely.

## Decisions (user, 2026-12-05)

5. RQ2 coding becomes LLM-assisted coding with human validation (Ahmed, Devanbu, Treude, Pradel, "Can LLMs Replace Manual
   Annotation of Software Engineering Artifacts?", MSR 2025, DOI 10.1109/MSR66628.2025.00086) instead of two human coders:
   the LLM codes all 368 sampled PRs (redrawn 2026-12-06 after decision 7; the 374-PR sample is archived in `data/analysis/rq2/superseded_creation_anchor/`); three human coders (A, B, C), each on different rows, code the 74 calibration rows
   blind as the validation set (kappa human vs LLM >= 0.6, else fall back to full human coding), a different human
   adjudicates each disagreement (rotation), and humans review all low-confidence LLM codes plus a seeded 10% spot-check.
   The frozen sample is unchanged. See `RQ2_CODING_GUIDE.md`, `RQ2_LLM_PROMPT.md`, `reports/open_questions.md` Q10.

## Decisions (user, 2026-12-05, after the pilot LLM coding run)

6. A pilot run (archived in `data/analysis/rq2/coding/llm_raw_pilot_v1/`, 374 rows) coded 101 of the 309 revised (merged)
   PRs as `abandoned_no_review` and 184 of 309 as `low` confidence. Causes: 9,197 of 10,657 revised APRs are revised only
   because follow-up commits touched build/CI files, often without any human discussion, and the packets showed only
   follow-up commit headlines, not the build/CI diffs (the method codes "revision diffs"). Changes: (a) the build/CI diffs of
   the follow-up commits are collected (`make analysis-rq2-diffs`, REST `commits/{sha}`, build/CI files only) and rendered in
   packets and sheets (patch <= 1,500 characters per file, section <= 6,000 per PR); (b) `abandoned_no_review` is restricted
   to rejected PRs; a revised PR without an identifiable reason is `no_evidence`; the prompt gains guidance for revised PRs.
   The prompt SHA-256 changes (intended); the codebook identifiers are unchanged. See `reports/open_questions.md` Q11.

## Decisions (user, 2026-12-06, after the Copilot follow-up check)

7. **Review anchor for follow-up commits.** The follow-up split anchored at the PR `createdAt` counted the whole work of
   the GitHub Copilot coding agent as follow-up: the agent opens its PR as a draft and commits afterwards. Evidence
   (`api_prs.csv.gz` before the fix): `initial_lines == 0` for 65.0% of Copilot APRs (3-9% for Claude Code, Codex and
   Cursor; 5.9% of HPRs) and `buildci_changed_review` for 68.8% of Copilot APRs (about 32% for the others, 24.5% for
   HPRs). Example: Azure/azure-storage-fuse#2126 was created 2026-02-17T09:27:21Z; its work commit e710fc70 (go.mod
   toolchain bump) was authored 09:31:17Z; the PR was marked ready at 11:47:27Z; the only real follow-up is 453cdf2e
   (2026-02-26), yet the PR was `revised` (basis `buildci_followup`).
   Rule (same for APRs and HPRs): follow-up commits are non-merge, non-sync-merge commits authored strictly after the
   **review anchor**. Created as a draft <=> (a ReadyForReviewEvent exists and no ConvertToDraftEvent precedes the first
   one) or (no such events and `isDraft` is true now). Created as a draft and later marked ready: anchor = first
   ReadyForReviewEvent (`anchor_basis = ready_for_review`); created as a draft and never marked ready: no follow-up
   commits (`never_ready`); otherwise anchor = `createdAt` (`created`). Initial commits = authored at or before the
   anchor. Collected with `make mining-ready` (GraphQL, 2,189 points for 78,823 PRs, about 16 minutes) into
   `data/mining/processed/review_anchor.csv`; `api_prs.csv.gz` keeps the creation-anchored values as `*_since_creation`
   columns (sensitivity check). `ci_first_*` is defined by the first commit of the PR, not by the split, and is unchanged.
   See `reports/open_questions.md` Q12. RQ2 is not re-sampled yet (impact numbers in Q12).

## Decisions (user, 2026-12-06, after the merge-commit check)

8. **Merge commits by parent count; RQ2 sample repaired, not redrawn.** The follow-up split excluded sync merges only by
   the message regex `^Merge (branch|remote-tracking branch|pull request|commit|tag)`. Messages such as "Merge main into
   X", "Merge trunk into codex/y" or "Merge main and recompile lock files" slipped through, so upstream build/CI changes
   brought in by a merge made PRs `revised`. The stated definition is "non-merge commit", i.e. a commit with at least two
   parents (`common/merge_commits.py::is_merge_commit`; regex only as a fallback when the parent count is missing - 0
   fallbacks in the final run). A merge is excluded from follow-ups regardless of extra edits in it: conflict resolution
   cannot be separated from the upstream changes. Parent counts: `make mining-parents` (GraphQL, 4,928 points, 100 min
   wall clock, 0 errors, 578,613 commits of 78,823 PRs, 92,976 merges) -> `data/mining/processed/commit_parents.csv.gz`.
   `api_flatten` (follow-ups, initial commits, first-commit / commit-share rule) and `analysis/rq2.py` (`normalise_evidence`)
   share the predicate. RQ1 was re-run; see `reports/open_questions.md` Q13 for the old-vs-new numbers.
   RQ2: the sample is **repaired**, not redrawn (`rq2.py repair-sample`), because human coders may already have typed into
   the validation sheets. Justification: an SRS restricted to the eligible units is an SRS of the eligible part of the
   stratum, and extending it by an SRS of the eligible non-sampled units gives an SRS of the target size, so the
   stratified design stays valid. Rules: recompute population and Cochran + FPC target with unchanged parameters;
   drop sampled PRs that left the population; keep all others with their calibration flag and assignment; per cell fill
   a deficit by seeded SRS (seed 672) from the eligible non-sampled units and drop a surplus by seeded SRS among the
   non-validation rows only; replace every dropped validation row by a newly drawn row of the same coder. Log:
   `data/analysis/rq2/sample_repair.csv`; human sheets are not regenerated (`coding/sheet_changes.csv` lists the rows
   to remove / add); LLM: the raw outputs stay, `batch_08.txt` codes the added PRs, `batch_09_recode.txt` lists kept PRs
   whose follow-up / build/CI packet sections changed.
   Second finding: the live RQ2 evidence fetch read only the first 100 commits of a PR, so late follow-ups of PRs with
   more than 100 commits were missing (helixml/helix#2516, quarkusio/quarkus#55952). The fetch now follows the commit pages
   and the cached follow-up lists were recomputed from the collection (`rq2.py evidence --refresh-followups`).

## Phases

- **F0 Reproduce the pilot numbers from the repository** (current code includes the merge-path fix of 279a55b).
  The 3rd-deliverable numbers come from `.tmp/pilot-retry-2026-11-21/retry_summary.json`
  (`combined_feasibility`: 53,740 build/CI, APR 12,545, HPR 19,279, eligible 128 of 300), produced by scripts that
  are not in the repository. Re-scan ranks 1–300 with the current code as part of F2 and report the differences.
- **F1 CI log archive** (urgent, API): failed / timed-out runs of `pull_request` and `pull_request_target` events
  created 2026-09-01..2026-09-30 in all 1,202 selected repositories; oldest first.
- **F2 Git candidate scan of all 1,202 repositories** (no API): scan + classify with the validated pipeline;
  candidates = in-window APR/HPR build/CI PRs; eligibility per repository.
- **F3 API cost measurement** on 20 repositories → decision: all eligible repositories or a seeded sample.
- **F4 API collection** for candidates: PR state, draft, author/association, base, labels, body, commits, files,
  reviews and review comments, check runs at first and last commit; final labels (EC1–EC3) from API evidence.
- **F5 RQ1 analysis** (Table V of the paper): Fisher + OR, Mann–Whitney U + Cliff's δ, Holm; glmer with
  `(1 | repo)`; per agent, per change category; strict-human sensitivity.
- **F6 RQ2 coding**: rejected + revised APRs, sample stratified by agent (95% / 5%); Excel coding sheets with
  evidence; LLM coder + three human coders (validation, adjudication, review; decision 5), Cohen's κ ≥ 0.6 human vs LLM.
- **F7 Paper**: Results, Discussion, Threats (Wohlin), Conclusion, Individual contributions; no abstract;
  generated tables; replication package.
