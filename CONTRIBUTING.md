# Contributing

## Workflow

1. Never commit to `main` directly. Every change goes through a pull request.
2. Branch from `main` with the pattern `<type>/<name.surname>/<YYYY-MM-DD>-<topic>`,
   e.g. `feature/ali.pekisik/2026-11-14-pilot-study`.
3. Before opening a PR: `make lint test` must pass. CI runs the same checks.
4. At least one other group member reviews each PR.

## Commits

[Conventional Commits](https://www.conventionalcommits.org/), one sentence, imperative mood, in English:

```
feat: add leakage-safe commit range for PR scans
fix: exclude go.sum-only changes from build/CI hits
docs: record review-assistant decision in open questions
test: cover Copilot review-suggestion pattern
chore | refactor | data: …
```

Use `data:` for commits that only add or update generated data or reports.

## Research rules

- Definitions are fixed in `docs/protocol.md`. Changing one requires group agreement and a new ADR in
  `docs/decisions/`.
- Every reported number must be produced by a script from `data/` or `validation/`. Never edit generated
  files by hand. Manual verdict columns in `validation/` are the only exception.
- Parameters go into `configs/*.toml`, not into code.
- Record ambiguous cases in `reports/open_questions.md`.
- Never commit tokens or personal credentials. The GitHub API is used read-only.

## Layout

See `README.md` and `docs/decisions/0001-repository-layout.md`.
