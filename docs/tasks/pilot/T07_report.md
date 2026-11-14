# T07 – Pilot report and slide numbers

## Goal
One summary file with every number the slides and the paper need, each traceable to a data file.

## Outputs
1. `reports/pilot_summary.json`
   ```json
   {
     "run": {"date": "...", "agent_mining_commit": "7641d3a", "seed": 672, "pilot_n": 300,
             "apr_threshold": "gt_half"},
     "funnel": {"listed": 0, "unique": 0, "reachable": 0, "java_or_go": 0, "not_fork": 0,
                "not_archived": 0, "stars_ge_10": 0, "java_go_selected": 0,
                "selected_java": 0, "selected_go": 0},
     "scan": {"repos_attempted": 0, "repos_ok": 0, "repos_failed": 0},
     "prs": {"apr_build_ci": 0, "hpr_build_ci": 0, "mixed": 0, "mixed_copilot_suggestion": 0, "bot": 0,
             "review_assistant": 0, "apr_build_ci_ge_half": 0, "hpr_with_weak_marker": 0,
             "extension_only": 0, "by_category": {}, "apr_by_agent": {}},
     "eligibility": {"repos_inspected": 0, "eligible": 0, "curve_file": "data/processed/eligibility_curve.csv"},
     "validation": {"apr_precision": null, "apr_precision_ci95": null, "precision_n": 0,
                    "leakage_share_safe": null, "leakage_share_naive": null}
   }
   ```
   (zeros are placeholders for the schema; fill every field from the data or set it to null with a reason).
2. `reports/pilot_report.md`
   - **Slide fill-in table:** for each placeholder of slides 2, 10, 13 and 18 (see `CLAUDE.md`), the value and the
     file it comes from. Include the ready sentence for slide 2:
     "Git Pilot: N₁ agent PRs & N₂ human PRs across N₃ eligible repos (P% precision)."
     and for slide 13: "N₃ repos in the first N₄ inspected already meet the 3 APR & 3 HPR threshold."
   - Funnel, filter counts, APR by agent, build vs. CI split, mixed and bot counts.
   - Eligibility curve as a small table (every 25 repos) and as `reports/eligibility_curve.png`.
   - Validation summary (from T06).
   - Sensitivity: APR count under `ge_half`; HPRs with weak markers; PRs that qualify only through extension
     patterns; review-assistant PRs.
   - Limitations (from `CLAUDE.md`) and deviations from the paper's definitions.
3. `reports/paper_pilot_paragraph.md`: an English paragraph for the paper's "Pilot and Feasibility" section,
   with the same structure as the current one (frame, reachable, Java/Go, repos inspected, APR/HPR counts,
   eligible repos, precision check, the two pitfalls, and the feasibility caveat), filled only with computed
   numbers. Mention that the inspected repos are a seeded random sample, not the first ones in list order.

## Acceptance criteria
- A script `src/report.py` regenerates all three files from `data/` and `validation/` without manual edits.
- Every number in `pilot_report.md` appears in `pilot_summary.json`.
- `reports/open_questions.md` is up to date (threshold wording, review assistants, any ambiguous cases met).
