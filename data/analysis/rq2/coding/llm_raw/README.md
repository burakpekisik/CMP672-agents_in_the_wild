# LLM coder run (decision 7 sample, N=368), 2026-12-06

- Model: claude-sonnet-5-5, one independent session per batch (`../llm_batches/batch_0*.txt`, 46 packets each), packet text only
  (sessions were told not to open any other project file, not to use the network and not to spawn agents).
- Prompt: `docs/tasks/full/RQ2_LLM_PROMPT.md`, SHA-256 `ab1e9e04f910ef1c45eb73eb0c64beefc9299b73a9064f8d38aae071f7db36e9`
  (unchanged from the superseded creation-anchored run in `../../superseded_creation_anchor/`).
- Output: `batch_0*.jsonl` (368 rows), merged by `make analysis-rq2-llm-collect` into `../coding_LLM.csv`;
  `make analysis-rq2-llm-check` passes (confidence: high 65, medium 226, low 77).
- Integrity: every session checked that each row's repo/number matches its packet title in list order and that every
  non-empty `evidence_quote` occurs verbatim in its own packet (all 8 batches passed). Batches 01 and 04 wrote the file
  in one pass at the end instead of incrementally; batch 01 did so through a scratch script holding the hand-written rows
  (inspected: rows are literal per-PR codes, no rule-based coding).
- Known issue found after the run: 22 revised PRs show no build/CI diff in their packets; 20 of them are revised only
  because sync merges with non-standard messages ("Merge main into ...", "Merge origin/main ...") were counted as
  follow-up commits by `api_flatten` (see `reports/open_questions.md` Q13).

## Sample repair (decision 8, 2026-12-06)

- After merge commits were detected by parent count, the sample was repaired (`../../sample_repair.csv`): 25 PRs
  dropped, 24 added (N=367). Same model, prompt (SHA-256 unchanged) and session rules as above.
- `batch_08.jsonl`: the 24 added PRs (high 6, medium 10, low 8).
- `batch_09_recode.jsonl`: 12 kept PRs whose follow-up or build/CI packet sections changed, re-coded blind (the
  session was told not to open earlier codes); these rows supersede the batch_0* rows of the same PRs.
- `make analysis-rq2-llm-collect` keeps only current-sample rows: 404 raw rows, 25 skipped as no longer sampled, 12
  superseded duplicates, 367 written; `make analysis-rq2-llm-check` passes (high 70, medium 219, low 78).
- All sessions verified repo/number against packet titles and verbatim quotes against their own packets.
