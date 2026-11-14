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
- **Decision needed:** approve the list after the first 20 repositories of T04 (`reports/pilot/marker_table.csv`).

## Q5 – T02 without the GitHub API (resolved)

- **Context:** T02 reads language, stars, fork and archived state through `gh api graphql`. `gh` is not
  available in the current environment, and git alone cannot see these fields.
- **Status:** resolved on 2026-11-14: `gh` was installed and authenticated; T02 runs through the API as
  specified. T03 had been done before T02 because it needs no network access.
