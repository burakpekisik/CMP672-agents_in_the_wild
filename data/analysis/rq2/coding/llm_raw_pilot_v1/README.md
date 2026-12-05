# Pilot LLM coding run (superseded)

Raw outputs of the first LLM coding run over the 374 sampled PRs, made with the prompt of SHA-256 `e9005e7f...`
(`docs/tasks/full/RQ2_LLM_PROMPT.md` before decision 6). It coded 101 of 309 revised PRs as `abandoned_no_review`
and 184 of 309 as `low` confidence; decision 6 (2026-12-05, `docs/tasks/full/PLAN.md`, `reports/open_questions.md` Q11)
changed the evidence (build/CI diffs of follow-up commits) and the prompt, so this run is superseded.

Kept as evidence only. The pipeline does not read this directory: `llm-collect` reads `coding/llm_raw/` only.
