# LLM coder run (decision 6), 2026-12-05

- Model: claude-sonnet-5-5, one independent session per batch (`../llm_batches/batch_0*.txt`), packet text only.
- Prompt: `docs/tasks/full/RQ2_LLM_PROMPT.md`, SHA-256 `ab1e9e04f910ef1c45eb73eb0c64beefc9299b73a9064f8d38aae071f7db36e9`.
- Output: `batch_0*.jsonl` (374 rows, one per sampled PR), merged by `make analysis-rq2-llm-collect` into
  `../coding_LLM.csv`; `make analysis-rq2-llm-check` passes.
- Deviation, batch 01: the session printed packets 11-47 of its list without the "CI log excerpt" section. Checked
  afterwards: none of those 37 packets contains a CI-log excerpt (all "(none)"), so no evidence was withheld.
- Integrity check of `evidence_quote` (whitespace-normalised substring of the row's own packet): 309 of 309 non-empty
  quotes come from their own packet; 6 differ only in formatting (line breaks inside diffs, doubled backticks,
  ellipses) and were located manually in their own packet. No row is paired with another PR's packet.
- Compared with the superseded pilot run (`../llm_raw_pilot_v1/`): revised PRs coded `abandoned_no_review` 101 -> 0;
  revised PRs with `low` confidence 184 of 309 -> 70 of 309.
