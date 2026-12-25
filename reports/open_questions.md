# Open questions for the group

Cases where a definition is ambiguous. Each item states the current default used by the scripts.

## Q1 – APR commit threshold: "more than half" vs "≥50%"

- **Paper:** a PR is agent-authored if its first commit or *more than half* of its commits carry commit-level markers.
- **Slide 11:** "≥50%".
- **Difference:** only PRs with an even number of commits where exactly half are marked
  (e.g. 1 of 2, 2 of 4) change label.
- **Current default:** `APR_COMMIT_THRESHOLD = "gt_half"` (paper wording). T05 computes both labels;
  T07 reports the APR count under both thresholds.
- **Decision needed:** align the slide and the paper on one wording.

## Q2 – Review assistants are not counted as APR

- **Context (T03 §3.2):** CodeRabbit, Sourcery, DeepSource, Qodo and Sentry Seer review code rather than
  author PRs.
- **Current default:** their markers get `tool_kind = review_assistant`; such PRs get the label
  `review_assistant`, are kept out of the APR count and are counted separately
  (`configs/study.toml` → `agents.review_assistant_tools`).
- **Decision needed:** confirm.

## Q3 – Gemini: coding agent vs. review assistant

- **Context:** `heuristics-json/gemini.json` lists both `gemini-cli` (a coding agent) and
  `gemini-code-assist` (Gemini Code Assist, a PR review bot) under one tool.
- **Current default:** `gemini-code-assist` is overridden to `review_assistant` in
  `configs/agent_accounts.csv`; `gemini-cli` stays a coding agent.
- **Decision needed:** confirm, or list Gemini Code Assist under Q2 as well.

## Q4 – Agent account list (strong markers) awaiting approval

- **Context (T03 §3.2):** agent GitHub accounts are strong markers. The list combines login-like
  `author_names` of the heuristics (status `derived`) with curated rows in `configs/agent_accounts.csv`
  (status `proposed`: `Copilot`, `claude[bot]`, `chatgpt-codex-connector[bot]`, `coderabbitai[bot]`,
  `gemini-code-assist`). One-word logins (`claude`, `cursor`, `aider`, `cline`, `junie`, `roomote`, `ChatGPT`)
  count only in their `[bot]` form, so a human user with that login is not matched.
- **Open point:** `cursor[bot]` is derived as the Cursor coding agent, but that app may be Cursor Bugbot
  (a reviewer). To be checked against the first 20 scanned repositories (T04).
- **First 20 repositories (2026-11-14):** observed agent identities are in
  `reports/pilot/observed_agent_identities.csv`. Added from observation: `kilo-code-bot[bot]` (coding agent),
  `cubic-dev-ai[bot]` and `qodo-code-review[bot]` (review assistants), and the Copilot code-review identity
  `175728472+Copilot` (see Q7). Seen but left as plain bots because their nature is unclear: `mendral-app[bot]`,
  `detail-app[bot]`, `grafana-assistant-ops[bot]`, and "Copilot Autofix" co-authors via
  `github-advanced-security[bot]` / `github-code-quality[bot]`. No `cursor[bot]` commits were seen.
- **Full scan (298 repositories):** added `anthropic-code-agent[bot]` / `242468646+claude` (Claude Code).
  AI-looking app identities left as plain bots because their nature is unclear (each PR they author is
  labelled `bot`): `totally-not-ai[bot]`, `bugs-buddy-jira-ai-issue-solver[bot]`, `linear-code[bot]`,
  `intentlab-ai[bot]`, `connie-from-ampersand[bot]`, `claude-configs-distributor[bot]`. Commit counts per identity
  are in `reports/pilot/observed_agent_identities.csv` (they count a commit once per PR range it appears in).
- **Process note:** the user asked to run all tasks without stopping, so the full scan continued with this list.
  Markers are recomputed at classification time, so changing the list does not require a new scan.
- **Decision needed:** approve the list (`configs/agent_accounts.csv`, `reports/pilot/marker_table.csv`).

## Q5 – T02 without the GitHub API (resolved)

- **Context:** T02 reads language, stars, fork and archived state through `gh api graphql`. `gh` is not
  available in the current environment, and git alone cannot see these fields.
- **Status:** resolved on 2026-11-14: `gh` was installed and authenticated; T02 runs through the API as
  specified. T03 had been done before T02 because it needs no network access.

## Q6 – Commit range of merged PRs (deviation from T04 §4)

- **Problem:** T04 defines `own = rev-list H --not <default tip, other branch tips, smaller PR heads>`. For a PR
  merged with a merge commit, H is already reachable from the default-branch tip, so this range is always
  empty and every such PR would be dropped as `empty_range`. Likewise, excluding a branch tip or an earlier PR
  head that *contains* H (a branch or PR stacked on top of it, a release branch that merged it) removes H itself.
- **Current implementation:** (a) if H is reachable from the default branch, the base is the first parent of
  the oldest first-parent commit of the default branch that contains H, i.e. the target branch just before the
  merge (`range_base = merge_parent`); if H itself is on the first-parent line (fast-forward or direct push),
  the base cannot be determined and the PR is `empty_range` (`range_base = on_mainline`); (b) branch tips and
  smaller PR heads that contain H are not excluded. Everything else follows T04. The T06 cross-check compares
  the result with the API commit lists.
- **Decision needed:** confirm the adaptation.

## Q7 – Copilot identities: coding agent vs. code review

- **Observation (first 20 repositories):** the login `Copilot` appears with three GitHub user ids:
  `198982749` (`copilot-swe-agent[bot]`, the coding agent; e.g. "Initial plan" commits), `223556219` (co-author
  of ordinary code commits, consistent with the Copilot CLI/IDE agent) and `175728472` (co-author of
  "Apply suggestion…", "Update <file>" and "Potential fix for pull request finding" commits, i.e. accepted Copilot
  code-review suggestions and autofixes).
- **Current implementation:** `175728472+Copilot` is the review assistant `copilot_review`; any commit it
  co-authors is flagged `copilot_review_suggestion`, regardless of the subject (T03 §3.3 only covers
  "Apply suggestion…"). The other two ids stay Copilot coding-agent markers.
- **Decision needed:** confirm; the T06 manual samples (precision, mixed) are the check.

## Q8 – Backport and branch-sync PRs inherit agent markers

- **Observation (T06 precision sample):** some APRs are mechanical copies of earlier work, e.g.
  `camunda/connectors#7805` (head `backport-7797-to-stable/8.7`: a cherry-pick of #7797 whose commit keeps the
  agent co-author/committer) and `camunda/connectors#7366` (head `reb-alpha-main`: a release-branch merge-back
  whose commits are squash commits of #7250, co-authored by Claude). The commit-level markers come from the
  original PR, not from work done in this PR.
- **Current state:** git labels them APR. In the manual check they are marked `unclear` with the note
  "backport" or "release sync" until the group decides.
- **Related point:** a human-opened PR whose commits were written with a local agent (co-author trailer)
  counts as agent-authored under the paper's definition; the manual verdicts follow that definition.
- **Decision needed:** should backport / branch-sync PRs (head names like `backport-*`, `*-to-stable/*`,
  release merge-backs) be excluded from both groups in the main study, as mixed-like duplicates?
- **Weakness found in the mixed sample (2026-11-14):** the extended rule flags *every* commit co-authored by
  `175728472+Copilot` as a review suggestion, and a flagged commit then counts as unmarked. Squash, backport and
  cherry-pick commits often carry the reviewer trailer *together with* another agent trailer (e.g.
  `zitadel/zitadel#12706`: Claude co-author + Copilot reviewer; `camunda/connectors#7061`: Copilot coding agent +
  Copilot reviewer), so the other agent's marker is masked and the PR becomes mixed instead of APR.
  **Proposed fix:** a suggestion commit only neutralises its Copilot co-author markers; markers of other agents
  (and agent author/committer identities) in the same commit still count.
- **Fix applied (2026-11-14, user-approved after a test):** a commit flagged as an accepted suggestion now
  ignores only the reviewer trailer (`copilot_review`) and, in "Apply suggestion…" commits, other Copilot
  co-author trailers; every other marker in the commit still counts (`classify.effective_hits`).
  Effect (`validation/pilot/q7_rule_change_diff.csv`): 15 in-scope PRs changed label: 13 mixed → APR
  (9 Claude Code, 3 Copilot coding agent, 1 multiple; mostly backports, see Q8), 2 mixed/suggestion → mixed/other.
  `mixed_copilot_suggestion` fell from 129 to 115; eligibility did not change. The user's independent manual
  verdict on `zitadel/zitadel#12706` ("agent") agrees with the new label. Two PRs that left the mixed population
  were moved, with their verdicts, to `validation/pilot/mixed_sample_dropped.csv`, and the sample was topped up.
- **Related leakage case:** `snowflakedb/gosnowflake#1706` targets a feature branch; git's range (8 commits vs. 1
  in the API) leaked squash commits of other PRs, which carried the Copilot traces. The PR is human-only (true
  label HPR). Non-default base branches remain the main source of commit-range errors (see the T06 report).

## Q9 – Operationalisation choices in the API flattening that go beyond the paper text

`mining/api_flatten.py` fixes several measure definitions that the paper (Section III-B) does not spell out. The
rationale is the one stated in that module's docstring; please confirm or change before the final analysis.

1. **Sync merges excluded from the commit-share rule and from follow-up counts.** Commits titled `Merge branch|
   remote-tracking branch|pull request|commit|tag ...` are left out of the first-commit / more-than-half rule and are
   never counted as follow-up commits. Rationale: it mirrors the git pilot, whose own range also omits them, and a
   branch sync is not revision work by the author.
2. **Cancelled / action_required checks are unresolved (NA).** A commit with no failing check but with checks that are
   still running or ended `cancelled`, `action_required`, `stale` or `startup_failure` is neither pass nor fail
   (`ci_*_pass` = NA). Rationale: GitHub's check-run documentation does not treat these as success or failure, and
   the paper defines pass/fail only for success/neutral/skipped vs. failure/timed out. Commits without any check are
   `no_signal` and also NA.
3. **Dependency-only definition.** A PR is dependency-only when every changed path (git scan, own range) is a
   dependency manifest (`go.mod`, `go.sum`, `go.work`, `go.work.sum`, `pom.xml`, `gradle/libs.versions.toml`) **and**
   the title contains bump / upgrade / update / pin / renovate / dep(s) / dependenc. Both components are stored
   (`deps_files_only`, `deps_title`) for sensitivity checks. Rationale: the paper names the covariate without a
   definition; requiring both file and title evidence avoids counting ordinary edits of a manifest as dependency bumps.
4. **Closed-as-draft (EC1) = `isDraft` on a closed PR.** A PR that is a draft at the time it is closed is excluded;
   later conversions to ready are not EC1. Rationale: the API reports only the current state, so draft status at
   close time is the closest observable reading of "closed as draft".

Further RQ1-analysis choices (stage `analysis`, `reports/analysis/rq1_report.md`): follow-up-commit metrics are tested
separately for agent-marked and other commits; failed checks at the last commit are compared among PRs with at least
one check; the model drops PRs with missing covariates and standardises log initial size; the strict-human
sensitivity treats an HPR author as having agent traces when the same login authored an apr / mixed /
review_assistant PR or a PR with an agent footer in the same repository (commit-level traces per author are not
available).

## Q10 – RQ2 coding design: LLM-assisted coding with human validation (decision 5, 2026-12-05)

The 3rd deliverable describes two human coders with a 20% double-coded calibration. The user decided on 2026-12-05 to
change this because of workload and because the team has three coders: an LLM coder (`claude-sonnet-5-5`) codes all 374
PRs from per-PR evidence packets, following Ahmed, Devanbu, Treude, Pradel (MSR 2025, DOI 10.1109/MSR66628.2025.00086), who
measure LLM-human agreement on a subset and use model confidence to decide which samples the LLM may annotate alone.
The frozen sample is unchanged; its seeded 20% calibration subset (75 PRs) is the validation set.

Validity safeguards: (1) the humans code the 75 validation rows blind (the LLM codes are not shown); (2) overall kappa
(human vs LLM, primary code) must be >= 0.6, otherwise the study falls back to full human coding (not implemented, `report`
stops); (3) every validation disagreement is adjudicated by a different human (rotation A->B, B->C, C->A); (4) every row
with LLM confidence `low` and a seeded 10% (rounded up) spot-check of the other rows are reviewed by humans, and the
spot-check agreement is reported with a 95% Wilson interval; (5) the prompt file hash is stored with every LLM code; (6) each
human handles disjoint rows, so no inter-human agreement is measured (stated as a limitation). The paper text (Section
III-B6, Table III workflow, threats) must be updated to this design.

Choices the specification left open: a validation disagreement means a different primary code (secondary codes are only
informational); a human proposing only an inductive `new_code` counts as the label `new_code` and so disagrees with the LLM;
the review sheets show the LLM confidence but not whether a row is a low-confidence or a spot-check row; coder sheets and
packets show only human-authored comments and reviews (bot comments are excluded), and failed checks of the first and last
commit are merged into one list.

## Q11 – RQ2 codebook gap for revised PRs (decision 6, 2026-12-05)

The Table III codebook has no code for a revised (merged) PR that nobody discussed: `abandoned_no_review` means "closed
without any human interaction" and only makes sense for rejected PRs, and `no_evidence` was defined for reviewed PRs only.
The pilot LLM coding run (prompt SHA-256 `e9005e7f...`, archived in `data/analysis/rq2/coding/llm_raw_pilot_v1/`, 374 rows)
exposed this: of 309 revised PRs, 101 were coded `abandoned_no_review` (prompt rule 1 forced it for PRs without human
interaction) and 184 of 309 had `low` confidence. Two causes: 9,197 of 10,657 revised APRs are "revised" only because
follow-up commits touched build/CI files, often with no human discussion; and the packets showed only the headlines of the
follow-up commits, not their build/CI diffs, although the method codes "revision diffs".

User decision (2026-12-05): (a) the build/CI diffs of the follow-up commits are added to the evidence (packets and sheets);
(b) `abandoned_no_review` is restricted to rejected PRs closed without any human interaction; a revised PR whose reason for the
change cannot be identified from any evidence (discussion, follow-up build/CI diffs, failed checks, logs) is `no_evidence`;
the prompt and the coding guide give guidance for revised PRs (the code is the reason the build/CI change was needed).
Codebook identifiers are unchanged.

Paper: the methodology sentence on `abandoned` / `no evidence` (Section III-B6 and Table III) must be updated: `abandoned`
applies to rejected PRs only and `no evidence` also covers revised PRs without an identifiable reason. The prompt hash
changes; the pilot run is kept as evidence only and is not read by the pipeline.

## Q12 – Follow-up commits of draft-created PRs, notably Copilot (decision 7, 2026-12-06)

Issue: `followup_commits` and everything derived from it counted commits authored after the PR `createdAt`. The Copilot
coding agent opens its PR as a draft and commits the work afterwards, so its entire change looked like follow-up work
(`initial_lines == 0` for 65.0% of Copilot APRs, `buildci_changed_review` 68.8% vs about 32% for the other agents and 24.5%
for HPRs). Example: Azure/azure-storage-fuse#2126 (created 2026-02-17T09:27:21Z, work commit e710fc70 at 09:31:17Z, ready
for review at 11:47:27Z, real follow-up 453cdf2e on 2026-02-26) was `revised` by `buildci_followup`.

Resolution (user, decision 7 in `docs/tasks/full/PLAN.md`): the follow-up split is anchored at the first
ReadyForReviewEvent for PRs created as drafts, at `createdAt` otherwise; a draft never marked ready has no follow-ups.
Data: `data/mining/processed/review_anchor.csv`; creation-anchored values remain as `*_since_creation` columns. Residual
ambiguity: a PR that was converted to draft shortly after creation and marked ready again keeps `createdAt` (it was created
ready); `isDraft` today is used only when the timeline has no events at all.

RQ2 impact (computed, not applied; the frozen sample and its coding are untouched): of the 374 sampled PRs, 127 `revised`
(basis `buildci_followup`, 108 of them Copilot) would leave the population (merged without revision); 182 stay revised (141
`buildci_followup`, 12 `both`, 6 `both` becoming `changes_requested`, 23 `changes_requested`); the 65 rejected are
unchanged. The population falls from 12,881 to 8,623 (revised 10,657 -> 6,399; rejected 2,224 unchanged), of which 11 PRs
become revised that were not before (a skipped follow-up commit without scan data was the reason for an unknown path list).
Copilot revised: 5,928 -> 2,380. The sample must be redrawn before RQ2 continues.

## Q13 - Merge commits detected by message regex instead of parent count (decision 8, 2026-12-06)

Issue: `api_flatten.SYNC_MERGE` matched only `Merge (branch|remote-tracking branch|pull request|commit|tag)`. 4,388 commit
headlines starting with "Merge " were not matched; `analysis/rq2.py` dropped every "Merge " headline, so the two disagreed.
In the RQ2 sample (N=368) 22 `revised` PRs (basis buildci_followup/both) had no build/CI diff in their packet: 20 were
explained by such merges (Automattic/vip-cli#2960 "Merge trunk into codex/dual-npm-lockfiles", github/gh-aw#32365
"Merge main and recompile lock files"); 2 were not: helixml/helix#2516 and quarkusio/quarkus#55952 have more than 100
commits and the live evidence fetch (`first:100`) missed the follow-up commit (second bug, fixed).

Resolution: merge = at least 2 parents (decision 8). All 578,613 commits of the 78,823 PRs have a parent count
(92,976 merges; 191 PRs have more than 250 commits and 46 PRs have none in the API list, as in the collection).
Follow-up commits (after the review anchor): 62,647 merges by both rules, 5,201 by parents only (newly excluded, in 2,983
PRs), 76 by the regex only (newly counted, in 40 PRs); total follow-up commits 202,955 -> 197,830.
Classification: author type changed for 113 PRs (apr->bot 15, apr->mixed 24, apr->hpr 2, bot->apr 2, mixed->apr 9,
mixed->hpr 61); `buildci_changed_review` changed for 1,824 PRs (1,761 true->false, 13 false->true); `followup_commits`
for 3,015 PRs. RQ1 (APR vs HPR): n 22,606/44,306 -> 22,578/44,363; merged 90.16% vs 87.74% -> 90.18% vs 87.74% (OR 1.281 ->
1.283); ci_first_pass p 0.0276 -> 0.0182; ci_last_pass 79.26% -> 79.24% vs 77.33% -> 77.34%; buildci_changed_review
27.66% -> 24.73% (APR), 21.53% -> 19.44% (HPR), OR 1.394 -> 1.361; follow-up commits Q3 (APR) 3 -> 2; no significance
decision changed; GLMM `merged` author_type OR 0.932 -> 0.934 (p 0.0575 -> 0.064), `ci_last_pass` OR 1.188 -> 1.183.
RQ2: population 8,623 -> 8,114 (revised 6,399 -> 5,896), target 368 -> 367; the sample was repaired (24 rows no longer
eligible dropped, 1 surplus dropped, 24 added, 9 validation rows replaced for the same coders), not redrawn. Open point:
the repaired sample is an SRS per cell, but replacement validation rows are drawn from the added rows, not from the
dropped rows' own strata.

## Q14 - Time to merge counts draft time (2026-12-25)

Issue: `time_to_merge_h` starts at PR creation, while the follow-up measures start at the review anchor (decision 7). APRs
are opened as drafts more often than HPRs, so the measure includes more pre-review work for APRs.

Effect (`reports/analysis/rq1_robustness.md`, section "Time to merge"): within repositories the APR-HPR difference is
delta 0.075 [0.035, 0.120] from creation and 0.022 [-0.011, 0.057] from ready for review. The pooled medians are 4.1 vs.
23.1 hours and 2.1 vs. 19.9 hours.

Decision needed: keep the measure from creation and report the ready-for-review variant as a sensitivity check, or change
the definition (needs group agreement and an ADR). The published outputs still use creation.
