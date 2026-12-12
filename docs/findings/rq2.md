# RQ2 findings

Why were agent-authored build/CI pull requests rejected or revised, and how often did the reasons map to DevOps-Gym’s technical failure types?

**Main finding.** DevOps-Gym categories accounted for 31.5% of the 365 coded PRs. Project- or review-specific reasons accounted for 35.6%, and the available evidence left the reason unclear for 32.9%. Field-only reasons dominated rejections, while technical failure types were the largest group among revisions.

## Sample and coding

The RQ2 population contained **8,114 agent-authored PRs** from the RQ1 analysis set. Of these, 2,218 were rejected and 5,896 were revised. We sampled 367 PRs, stratified by agent and, where the allocation allowed, by outcome. The sample comprised 101 rejected and 266 revised PRs. Two deliberate abstentions remained in the sample ledger, leaving 101 rejected and 264 revised PRs in the reason counts. [Sampling and final counts](../../reports/analysis/rq2_summary.json)

The LLM coded each PR from its evidence packet. Three humans coded separate portions of a 74-PR validation subset without seeing the LLM codes. Two documented abstentions left 72 evaluable pairs. The human and LLM primary codes agreed in 51 pairs (70.8%), and κ = 0.655 passed the 0.60 gate. A different human coder resolved each of the 21 disagreements. The 293 PRs outside validation retained their LLM codes at every confidence level. [Agreement report](../../data/analysis/rq2/rq2_kappa.json) · [Validation record](../decisions/0002-rq2-validation-abstentions.md) · [Coding outside validation](../decisions/0003-rq2-no-additional-review.md)

## Reasons by outcome

Each PR contributes one primary code. Percentages use the coded counts in the column headings.

| Reason | Rejected (101) | Revised (264) | Total (365) |
|---|---:|---:|---:|
| **DevOps-Gym technical failures** | **5 (5.0%)** | **110 (41.7%)** | **115 (31.5%)** |
| Toolchain and environment | 1 (1.0%) | 29 (11.0%) | 30 (8.2%) |
| Multi-step planning | 1 (1.0%) | 32 (12.1%) | 33 (9.0%) |
| Domain knowledge | 3 (3.0%) | 49 (18.6%) | 52 (14.2%) |
| **Field-only reasons** | **70 (69.3%)** | **60 (22.7%)** | **130 (35.6%)** |
| Abandoned without human interaction | 36 (35.6%) | 0 (0.0%) | 36 (9.9%) |
| Duplicate or alternative adopted | 18 (17.8%) | 0 (0.0%) | 18 (4.9%) |
| Unwanted change or reviewer mismatch | 13 (12.9%) | 58 (22.0%) | 71 (19.5%) |
| Project policy | 3 (3.0%) | 2 (0.8%) | 5 (1.4%) |
| **No identifiable reason** | **26 (25.7%)** | **94 (35.6%)** | **120 (32.9%)** |

Abandonment without human interaction was the most frequent identified rejection reason (36 PRs). Among revisions, reviewer mismatch or an unwanted change was the most frequent identified individual reason (58 PRs). Domain knowledge was the most frequent technical code overall (52 PRs). The percentages indicate how often the benchmark taxonomy maps to the observed field reasons. [Final reason counts](../../reports/analysis/rq2_summary.json) · [Coding guide](../tasks/full/RQ2_CODING_GUIDE.md)

## Examples from the coded sample

- **Rejected, duplicate or alternative adopted.** In `bytechefhq/bytechef#5655`, a maintainer explained that PR `#5656` superseded the change and carried the same two commits. [Sample evidence index](../../data/analysis/rq2/rq2_evidence_index.csv)
- **Revised, multi-step planning.** In `Azure/azure-dev#9825`, follow-up commits after a gRPC upgrade aligned OpenTelemetry versions and updated embedded Go scaffold dependencies. The changes required coordinated updates across dependency declarations. [Sample evidence index](../../data/analysis/rq2/rq2_evidence_index.csv)

Archived CI logs were available for 14 of the 367 sampled PRs (3.8%). The coding also drew on reviews, follow-up diffs, and check annotations. Agreement was measured between the LLM and each assigned human. The three humans coded disjoint validation rows, so their assignments do not provide an inter-human agreement estimate. [Evidence coverage and coding sources](../../reports/analysis/rq2_report.md)

Run `make analysis-rq2-kappa` and `make analysis-rq2-report` from the repository root to regenerate the results from the recorded decisions. [Final PR-level codes](../../data/analysis/rq2/rq2_final_codes.csv) · [Full generated report](../../reports/analysis/rq2_report.md) · [LaTeX table](../../reports/analysis/table_rq2.tex)
