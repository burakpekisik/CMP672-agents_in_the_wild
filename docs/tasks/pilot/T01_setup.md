# T01 – Environment and inputs

## Goal
A reproducible project skeleton with the pinned sampling frame and heuristics.

## Steps
1. Create the directory layout from `CLAUDE.md`. Use Python ≥ 3.11 with a virtual environment
   (`uv` or `venv`). Keep dependencies minimal: standard library, `pandas`, `pytest`.
   Write them to `requirements.txt` with pinned versions.
2. Check prerequisites and stop with a clear message if one is missing:
   - `git` ≥ 2.30 (partial clone with `--filter=blob:none` and `--shallow-since`)
   - `gh` installed and authenticated (`gh auth status`); do not print the token.
   - Free disk space ≥ 20 GB (clones are deleted after scanning, but large repos are fetched one at a time).
3. Clone `https://github.com/labri-progress/agent-mining` into `external/agent-mining` and check out
   commit `7641d3a`. Verify that `projects_with_agent_traces.csv` has 10,278 data rows and that
   `heuristics-json/`, `patterns/bots.csv`, `patterns/branches.csv`, `patterns/labels.csv` exist.
   Do not modify this clone.
4. Write `src/config.py` with the parameters in `CLAUDE.md`.
5. Write `reports/environment.txt`: OS, Python, git, gh versions, agent-mining commit, date of run.
6. Create an empty `reports/open_questions.md` and add the "more than half" vs "≥50%" discrepancy.

## Acceptance criteria
- `python -c "import src.config"` works; `pytest` runs (no tests yet is fine).
- The row count check of the CSV prints 10,278.
- `reports/environment.txt` exists and contains no secrets.
