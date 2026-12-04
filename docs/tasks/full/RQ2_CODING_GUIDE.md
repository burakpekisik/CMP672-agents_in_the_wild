# RQ2 coding guide (coders A and B)

Goal: for each sampled agent-authored (APR) build/CI PR that was **rejected** (closed unmerged) or **revised**
(merged after a CHANGES_REQUESTED review or a follow-up commit touching build/CI files), code the reason why
maintainers rejected or asked for changes. Each sampled PR gets one primary code and, if needed, one secondary code.

## Codes (initial scheme, Table III of the paper)

| Code | Definition | Example |
|---|---|---|
| `toolchain_environment` | A missing or wrong toolchain or environment setting (DevOps-Gym: toolchain and environment limitations). | An unsupported JDK or Go version. |
| `multi_step_planning` | A change that is only partially propagated (DevOps-Gym: multi-step planning failures). | A version bumped in one module but not in the others. |
| `domain_knowledge` | A misuse of build-system semantics (DevOps-Gym: domain knowledge gaps). | A wrong Maven scope or Gradle configuration. |
| `abandoned_no_review` | Field-only: closed without any human interaction. | Agent PR closed after weeks with no review. |
| `duplicate_alternative` | Field-only: the PR is a duplicate, or another solution was adopted. | "Closing in favour of #123". |
| `unwanted_reviewer_misalignment` | Field-only: the change is not wanted, or the reviewer expected something else. | "We do not want this dependency bump." |
| `project_policy` | Field-only: a project rule or process blocks it (licence, CLA, branching, contribution policy). | "Agent-authored PRs are not accepted here." |
| `no_evidence` | The PR was reviewed but no reason can be identified from any evidence. | Closed after review without a stated or observable reason. |

DevOps-Gym build error types (optional, column **Build error type**, only with a DevOps-Gym code):
`dependency_version_conflict`, `build_misconfiguration`, `compilation_error`, `toolchain_mismatch`,
`unavailable_dependency_resource`. The error type says *what broke*; the code says *which failure category it belongs to*.

Rules: code the reason that decided the outcome (rejected) or that triggered the change request or build/CI fix (revised).
Use the evidence in the sheet in this order: reviewer and thread text, follow-up commits, failed checks and annotations,
archived CI-log excerpt, PR description. Open the PR link when the sheet text is not enough. `no_evidence` is only for
reviewed PRs; a PR without any human interaction is `abandoned_no_review`. A reason that fits no code goes into
**New code (inductive)** as short free text with the primary code left empty; use **Note** for doubts.

## Filling the sheet

1. Open `data/analysis/rq2/coding/coding_<A|B>.xlsx`; edit only the yellow columns (PRIMARY CODE, Secondary code,
   Build error type, New code, Note). Codes come from drop-downs. Never rename or reorder PRs.
2. Save as `.xlsx` and run `make analysis-rq2-sheets`; it copies the codes into the CSV next to the sheet and never
   overwrites a sheet that already exists.
3. Code independently. Do not look at the other coder's sheet before the calibration is closed.

## Calibration and agreement

1. Rows marked YES in **Calibration** (a seeded 20% subset) are in both sheets and come first. Both coders code only these first.
2. Run `make analysis-rq2-kappa`: it reports Cohen's kappa per code and overall (primary code) and writes
   `rq2_disagreements.csv` plus the template `rq2_adjudication.csv`.
3. Rule: overall kappa >= 0.6. If it is lower, the coders and the third author discuss the disagreements, refine the code
   definitions in this guide, and recode the calibration rows in fresh sheets (keep the old CSVs). Repeat until kappa >= 0.6.
4. The third author fills `final_primary` / `final_secondary` for every row of `rq2_adjudication.csv`.
5. Only then code the remaining PRs: each remaining PR is assigned to one coder (`assigned_to` in `rq2_sample.csv`).
6. `make analysis-rq2-report` merges agreed, adjudicated and single-coder codes into the summary, report and Table VI.
