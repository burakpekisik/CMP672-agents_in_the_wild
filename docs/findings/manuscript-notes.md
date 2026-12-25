# Manuscript writing notes

The working LaTeX source is `.tmp/deliverable3/main.tex`. The Results section already contains the RQ1 and RQ2 tables. Use the sources below to align Methods with the executed analysis and to write Discussion, Threats to Validity, and Conclusion. [RQ1 findings](rq1.md) · [RQ2 findings](rq2.md) · [Deliverable plan](../tasks/full/PLAN.md)

## Methods to align with the results

| Manuscript location | Description supported by the analysis |
|---|---|
| Search strategy and selection | Use Git as the candidate scan across 1,202 selected repositories. Use GitHub GraphQL PR records to apply final labels and eligibility. The analysis starts from 78,823 retrieved PR records and ends with 66,941 APRs and HPRs in 424 eligible repositories. |
| RQ1 data and measures table | Anchor follow-up and initial size at the first ready-for-review event for PRs opened as drafts and at creation for PRs opened ready. Detect merge commits by parent count and exclude them from follow-up counts. Report agent-marked and other follow-up commits separately. |
| RQ1 outcomes and models | Use the GitHub `merged` flag for acceptance and elapsed time from creation to merge for merged PRs. Report CI outcomes for PRs with a usable signal. Fit two repository-random-intercept models for merge and last-commit CI pass, using author type, change category, dependency-only status, standardized log initial lines, and author association. |
| RQ2 data and coding | Describe the stratified sample of 367 PRs from 8,114 rejected or revised APRs. The LLM coded the evidence packets. Three humans coded disjoint portions of a 74-PR blind validation subset. There were 51 agreements in 72 evaluable pairs (κ = 0.655). |
| RQ2 adjudication and counts | A different human adjudicated each of the 21 disagreements. Two documented abstentions stayed uncoded. The 293 PRs outside validation retained their LLM codes at every confidence level. The reason table uses the 365 coded PRs. |

[Mining data dictionary](../../data/README.md#mining-stage-datamining) · [Analysis and measurement decisions](../../reports/open_questions.md) · [Validation record](../decisions/0002-rq2-validation-abstentions.md) · [Coding outside validation](../decisions/0003-rq2-no-additional-review.md)

## Discussion

- **CI and integration measure different outcomes.** The adjusted last-commit CI estimate favored APRs (OR 1.18, 95% CI 1.11–1.26). The adjusted merge estimate was close to one and its interval included one (OR 0.934, 95% CI 0.868–1.004). Use this distinction to explain why passing checks and being accepted by a project are separate outcomes. [RQ1 model estimates](../../data/analysis/processed/rq1_models.csv)
- **Merge-time and revision patterns depend on what is measured.** Among merged PRs, the median was 4.1 hours for APRs and 23.1 for HPRs. Excluding the largest APR-contributing repository narrowed the gap to 17.9 versus 23.3 hours. Total follow-up and review-comment effects were negligible, while the agent-marked and other follow-up distributions differed in opposite directions. Use the marker split when discussing whose work was recorded. [RQ1 findings and sensitivity](rq1.md)
- **Benchmarks cover part of the field evidence.** Technical categories accounted for 41.7% of coded revisions and 5.0% of coded rejections. Field-only reasons accounted for 69.3% of rejections. The comparison concerns whether field observations fit the DevOps-Gym categories. The 32.9% with no identifiable reason remains a separate share in the denominator. [RQ2 findings and examples](rq2.md)

## Claims to revise after the robustness checks

These follow from the [RQ1 robustness checks](rq1-robustness.md). The manuscript has not been changed yet.

| Current claim | What the analysis supports |
|---|---|
| APRs pass CI more often, even after adjustment | True across all PRs (OR 1.18), but not significant in an average repository (OR 1.05, 95% CI 0.95–1.17). Report both estimates and state that the effect differs between repositories. |
| Without `github/gh-aw`, merge odds are slightly but significantly lower for APRs | This holds only with a random intercept (OR 0.92). With a random slope it disappears (OR 1.00, 95% CI 0.88–1.13). |
| APRs merge much sooner | The gap comes from which repositories the APRs belong to. Within repositories there is no evidence that APRs merge sooner. |
| APRs edit build/CI files in review more often (unadjusted) | The difference persists after adjustment (OR 1.28, 95% CI 1.21–1.34) and can be added to the model table. |
| All-success, neutral, or skipped checks count as a CI pass | State that passes without any successful check are rare (71 APRs and 80 HPRs at the last commit) and that dropping them leaves the CI results unchanged (OR 1.19, 95% CI 1.12–1.26). |
| CI denominators differ between rows (17,502 / 38,507 and 18,196 / 39,541) | Explain that 694 APRs and 1,034 HPRs have an unresolved check and no failure, so they have a failed-check count but no pass/fail value. |
| Complete cases of the models | Explain that the 451 and 404 dropped PRs lack the dependency-only status. |
| Mixed PRs are excluded (EC3) | State the count (2,710) and the sensitivity check: the build/CI-edit OR falls to 1.15 (95% CI 1.09–1.21). |
| APRs have more agent-marked and fewer other follow-up commits | Descriptive only. HPRs cannot have agent-marked commits by definition. |

## Threats to validity and replication

| Threat | What to report |
|---|---|
| Construct | APR and HPR labels depend on observable agent markers. The strict-human sensitivity restricts the HPR group using repository-level author traces. The Git candidate scan can miss PRs before API verification. Follow-up commit markers are a proxy for who did the work. |
| Internal | The study is observational. The repository random intercept and measured covariates account for some differences between groups. Merge time is observed only among merged PRs, and CI availability differs by group. |
| Conclusion | Interpret effect sizes alongside corrected p-values. Agent and change-category breakdowns are exploratory. Human–LLM agreement was measured on the validation subset. Archived CI logs cover 14 of 367 sampled PRs, which limits attribution from CI evidence. |
| External | The frame covers GitHub repositories with observed agent traces, Java or Go as the primary language, and the study's selection filters. One repository contributes 31.9% of APRs. The exclusion sensitivity shows how several results change without it. |

[Study protocol](../protocol.md) · [RQ1 sensitivity report](../../reports/analysis/rq1_report.md) · [RQ2 evidence coverage](../../reports/analysis/rq2_report.md)

The replication inputs include the [flattened API PR data](../../data/mining/processed/api_prs.csv.gz), [RQ2 frozen sample](../../data/analysis/rq2/rq2_sample.csv), [RQ2 evidence index](../../data/analysis/rq2/rq2_evidence_index.csv), and [final RQ2 codes](../../data/analysis/rq2/rq2_final_codes.csv). The analysis targets are `make analysis-rq1`, `make analysis-rq1-robustness`, `make analysis-rq2-kappa`, and `make analysis-rq2-report`. The mixed-effects models use R and `lme4`. The data dictionary describes which raw caches are Git-ignored and where the reports and LaTeX tables are written. [Artifact layout](../../data/README.md) · [RQ1 LaTeX table](../../reports/analysis/table_rq1.tex) · [RQ2 LaTeX table](../../reports/analysis/table_rq2.tex)

## Conclusion and individual contributions

A conclusion can summarize the two findings together. Agent-authored build/CI PRs showed higher adjusted last-commit CI odds, while the adjusted merge estimate was close to one. Field-only reasons explained most coded rejections, and technical failure types were the largest category among coded revisions. These results describe the observed Java and Go GitHub sample and show why both technical evidence and project review decisions matter.

Confirm individual contributions with the authors. Describe who led the sampling and collection, analysis and coding, and manuscript writing or review. The deliverable plan calls for Discussion, Threats to Validity, Conclusion, and Individual Contributions, plus generated tables and a replication package, in a version without an abstract. [Deliverable plan](../tasks/full/PLAN.md)
