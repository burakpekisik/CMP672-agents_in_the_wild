# Pilot task specifications (T01–T07)

The task files are kept verbatim as written for the pilot. They assume a flat layout; the repository uses
the layout of [ADR 0001](../../decisions/0001-repository-layout.md). Read the paths in the task files through
this mapping (`pkg` = `src/agents_in_the_wild`):

| Path in task files | Path in the repository |
|---|---|
| `CLAUDE.md` (definitions, limitations) | `docs/protocol.md` |
| `tasks/` | `docs/tasks/pilot/` |
| `src/config.py` (parameters) | `configs/study.toml`, `configs/pilot.toml`, loaded by `pkg/config.py` |
| `python -c "import src.config"` | `uv run python -c "import agents_in_the_wild.config"` |
| `src/heuristics/` | `pkg/heuristics/` |
| `src/scan/` | `pkg/pilot/scan/` |
| `src/classify.py`, `src/report.py` | `pkg/pilot/classify.py`, `pkg/pilot/report.py` |
| `tests/test_heuristics.py` | `tests/heuristics/` |
| `data/raw/…`, `data/processed/…` | `data/pilot/raw/…`, `data/pilot/processed/…` |
| `validation/…` | `validation/pilot/…` |
| `reports/pilot_summary.json`, `pilot_report.md`, `validation_report.md`, `marker_table.csv`, `eligibility_curve.png`, `paper_pilot_paragraph.md` | `reports/pilot/…` (figures in `reports/pilot/figures/`) |
| `reports/environment.txt`, `reports/open_questions.md` | unchanged (shared) |

All paths are defined once in `pkg/config.py` (`PILOT_RAW`, `PILOT_PROCESSED`, `PILOT_VALIDATION`,
`PILOT_REPORTS`, `REPORTS_DIR`).
