# T03 – Heuristics: build/CI files, agent markers, bots

## Goal
Small, tested matchers used by the scanner (T04) and the classifier (T05).

## 3.1 Build/CI file patterns (`src/heuristics/build_ci.py`)
Return the category (`build`, `ci`) and the matched pattern for a repository-relative path.
Match on path segments, anywhere in the tree unless stated otherwise.

- **build – Maven:** basename `pom.xml`; any path under a `.mvn/` directory; basename `mvnw`, `mvnw.cmd`
- **build – Gradle:** basename `*.gradle`, `*.gradle.kts`, `gradle.properties`; any path under `gradle/wrapper/`;
  path ending in `gradle/libs.versions.toml`; basename `gradlew`, `gradlew.bat`
- **build – Go:** basename `go.mod`, `go.work`, `.goreleaser.yml`, `.goreleaser.yaml`
- **build – Make:** basename `Makefile`, `GNUmakefile`, `*.mk`
- **build – Containers:** basename `Dockerfile*`, `*.Dockerfile`, `docker-compose*.yml|yaml`, `compose*.yml|yaml`
- **ci:** any path under `.github/workflows/` or `.github/actions/` (root); basename `.gitlab-ci.yml`,
  `Jenkinsfile`; any path under `.circleci/`; basename `.travis.yml`, `azure-pipelines.yml`
- **never qualifies on its own:** `go.sum`

`.yaml` variants, `gradlew` and `mvnw.cmd` are small extensions of the paper's list. Mark them in the
pattern table with `extension=true` so T07 can report how many PRs qualify only through an extension.

## 3.2 Agent markers (`src/heuristics/agents.py`)
Load `external/agent-mining/heuristics-json/*.json`. Build two marker levels and record, for every hit,
`tool`, `level`, `field` (author_email, committer_email, coauthor_email, author_name, message, branch, label)
and the matched pattern.

- **strong (used for classification):**
  - exact, case-insensitive match of commit author/committer e-mail or `Co-authored-by` e-mail against
    `author_mails` of the heuristics;
  - agent GitHub accounts seen as commit author/committer/co-author, matched on the noreply e-mail form
    `<id>+<login>@users.noreply.github.com` or on `<login>[bot]` (e.g. Copilot coding agent, Devin, Jules,
    Codex connector). Build this list from the heuristics plus what you observe in the first 20 scanned repos,
    and **show it to me for approval before T04 runs on all repos**;
  - the Claude Code footer in a commit message: regex `Generated with \[?Claude Code`;
  - branch prefix from `branch_name_prefix` (only when a branch name is known, see T04).
- **weak (recorded, not used for classification):** substring matches on `author_names`
  (e.g. "Claude", "cursor", "Copilot" as a plain name). Report them in T07 as a sensitivity count.

Tools that are review assistants rather than coding agents (CodeRabbit, Sourcery, DeepSource, Qodo,
Sentry Seer) get `tool_kind = review_assistant`. Keep them out of the APR main count, count them separately,
and add the decision to `reports/open_questions.md` for the group to confirm.

## 3.3 Copilot review-suggestion pattern
A commit whose subject starts with `Apply suggestion` (covers "Apply suggestions from code review") and that
carries a Copilot co-author trailer → `copilot_review_suggestion = true`. Such a commit alone must never make
a PR an APR; it is the typical source of the **mixed** label.

## 3.4 Bots (`src/heuristics/bots.py`)
Bot if the author login/name/e-mail matches `patterns/bots.csv` (regex patterns, case-insensitive) or ends
with `[bot]` / `[bot]@users.noreply.github.com`, unless it is an agent account from 3.2 (agents first).

## Tests (`tests/test_heuristics.py`)
At least these cases:
- `pom.xml` in a sub-module → build; `.github/workflows/ci.yml` → ci; `build.gradle.kts` → build;
  `gradle/libs.versions.toml` → build; `docs/Makefile.md` → none; `go.sum` alone → none.
- Co-author `noreply@anthropic.com` → strong, Claude Code.
- Human named "Claude Martin" with a personal e-mail → weak only.
- "Apply suggestions from code review" + Copilot co-author → `copilot_review_suggestion`.
- `dependabot[bot]` → bot; `renovate[bot]` → bot.

## Acceptance criteria
- `pytest` passes.
- `reports/marker_table.csv` lists every strong and weak pattern with tool and source file.
