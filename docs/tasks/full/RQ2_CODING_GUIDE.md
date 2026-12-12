# RQ2 coding guide (LLM coder, human coders A, B and C)

Design (decision 5, 2026-12-05): LLM-assisted coding with human validation, after Ahmed, Devanbu, Treude, Pradel, "Can LLMs
Replace Manual Annotation of Software Engineering Artifacts?", MSR 2025 (DOI 10.1109/MSR66628.2025.00086): the LLM codes
every PR, humans measure LLM-human agreement on a subset and use the LLM's confidence to decide which codes a human must
review. The LLM instructions are `docs/tasks/full/RQ2_LLM_PROMPT.md`.

Goal: for each sampled agent-authored (APR) build/CI PR that was **rejected** (closed unmerged) or **revised**
(merged after a CHANGES_REQUESTED review or a follow-up commit touching build/CI files), code the reason why
maintainers rejected or asked for changes. Each sampled PR gets one primary code and, if needed, one secondary code.

## Codes (initial scheme, Table III of the paper)

| Code | Definition | Example |
|---|---|---|
| `toolchain_environment` | A missing or wrong toolchain or environment setting (DevOps-Gym: toolchain and environment limitations). | An unsupported JDK or Go version. |
| `multi_step_planning` | A change that is only partially propagated (DevOps-Gym: multi-step planning failures). | A version bumped in one module but not in the others. |
| `domain_knowledge` | A misuse of build-system semantics (DevOps-Gym: domain knowledge gaps). | A wrong Maven scope or Gradle configuration. |
| `abandoned_no_review` | Field-only, rejected PRs only: closed without any human interaction. | Agent PR closed after weeks with no review. |
| `duplicate_alternative` | Field-only: the PR is a duplicate, or another solution was adopted. | "Closing in favour of #123". |
| `unwanted_reviewer_misalignment` | Field-only: the change is not wanted, or the reviewer expected something else. | "We do not want this dependency bump." |
| `project_policy` | Field-only: a project rule or process blocks it (licence, CLA, branching, contribution policy). | "Agent-authored PRs are not accepted here." |
| `no_evidence` | No reason can be identified from any evidence: a rejected PR that a human reviewed or discussed, or a revised PR whose reason for the change cannot be identified. | Closed after review without a stated reason; a cosmetic follow-up build/CI edit without a visible problem. |

DevOps-Gym build error types (optional, column **Build error type**, only with a DevOps-Gym code):
`dependency_version_conflict`, `build_misconfiguration`, `compilation_error`, `toolchain_mismatch`,
`unavailable_dependency_resource`. The error type says *what broke*; the code says *which failure category it belongs to*.

Rules: code the reason that decided the outcome (rejected) or that triggered the change request or build/CI fix (revised).
Use the evidence in the sheet (or packet) in this order: reviewer and thread text, follow-up commits and their build/CI diffs,
failed checks and annotations, archived CI-log excerpt, PR description. Open the PR link when the sheet text is not enough.
`abandoned_no_review` is only for **rejected** PRs closed without any human interaction, never for revised (merged) PRs
(decision 6). A rejected PR that was reviewed or discussed without an identifiable reason, and a revised PR whose reason
for the change cannot be identified from any evidence, are `no_evidence`.

Revised PRs: the code is the reason the build/CI change was needed. Read the follow-up build/CI diffs together with the failed
checks: a Go/JDK/toolchain version or CI runner fix -> `toolchain_environment`; completing a change in other modules or files
that the first commit missed -> `multi_step_planning`; correcting build-system semantics (scopes, plugin configuration,
dependency declarations) -> `domain_knowledge`; a human asking for a different approach -> `unwanted_reviewer_misalignment`.
A cosmetic or unrelated build/CI edit without a visible problem is `no_evidence`. A reason that fits no code goes into
**New code (inductive)** as short free text with the primary code left empty; use **Note** for doubts.

## Workflow

Roles: the LLM coder (`LLM`) and three human coders A, B, C. Every human works on **different, non-overlapping** rows.

1. **LLM coding.** `make analysis-rq2-diffs` collects the build/CI diffs of the follow-up commits (REST, cached in
   `data/analysis/rq2/commit_diffs/`); `make analysis-rq2-packets` writes one evidence packet per sampled PR to
   `data/analysis/rq2/packets/` (exactly the evidence of the human sheet, limits stated at the top). The LLM codes every
   packet with the prompt file, in the fixed batches listed in `data/analysis/rq2/coding/llm_batches/` (one
   independent LLM session per batch, packet text only); the raw answers are kept in `coding/llm_raw/batch_*.jsonl`.
   `make analysis-rq2-llm-collect` merges them into `data/analysis/rq2/coding/coding_LLM.csv`
   (columns repo, number, primary_code, secondary_code, confidence, rationale, evidence_quote, model, prompt_sha256)
   and refuses to write an invalid file; `make analysis-rq2-llm-check` verifies it again.
2. **Validation set.** `make analysis-rq2-assign` splits the calibration rows (the seeded 20% of the frozen sample)
   disjointly among A, B, C into `rq2_assignment.csv`. The repaired sample assigns 74 rows (25, 25 and 24).
3. **Blind human coding.** `make analysis-rq2-sheets-validation` creates `coding_<X>.xlsx` with your assigned rows. The sheet
   does not show the LLM's codes: do not look them up. Edit only the yellow columns (PRIMARY CODE, Secondary code, Build error
   type, New code, Note); codes come from drop-downs. Save as `.xlsx` and run the same make target again: it copies the codes
   into `coding_<X>.csv` and never overwrites a sheet that exists.
4. **Agreement.** `make analysis-rq2-kappa` computes Cohen's kappa human vs LLM on the primary code over the validation rows
   (overall: the decision statistic; per human coder and per code presence: informational) and writes `rq2_kappa.json`,
   `rq2_disagreements.csv`. **Rule: overall kappa >= 0.6.** If it is lower, the LLM-assisted design is not accepted and the
   study falls back to full human coding. Keep the completed blind validation codes and run
   `make analysis-rq2-sheets-human` for the remaining PRs. This creates `rq2_human_assignment.csv` and
   `human_<X>.xlsx`, with a seeded split that accounts for the validation workload. Use the same blind coding
   rules and rerun the target to import the filled sheets. The LLM review and adjudication steps apply when
   validation passes.
   The two documented abstentions are excluded from agreement and final reason counts. See
   [the decision record](../../decisions/0002-rq2-validation-abstentions.md).
5. **Adjudication.** When validation passes, the kappa step writes `rq2_adjudication.csv` with one row per disagreement
   (human primary differs from LLM primary). A different human resolves it by rotation, A's rows by B, B's by C, C's by A.
   Fill `final_primary` or `final_new_code` for an inductive reason, with an optional `final_secondary` and `note`.
6. **Optional review of the other PRs.** The analysis uses LLM codes directly for PRs outside validation. [Coding outside validation](../../decisions/0003-rq2-no-additional-review.md)

   When enabled, `make analysis-rq2-sheets-review` writes
   `rq2_review_assignment.csv`: every PR the LLM coded with `confidence = low`, plus a seeded spot-check of 10% (rounded up) of
   the remaining PRs, split disjointly and evenly among A, B, C. Your sheet `review_<X>.xlsx` shows the LLM code, confidence,
   rationale and quote next to the evidence. Fill **REVIEW DECISION**: `agree` (leave the code columns empty) or `override`
   (fill PRIMARY CODE and, if needed, Secondary code, Build error type, New code, Note). Run the make target again to import.
7. **Final codes.** `make analysis-rq2-report` assigns the final code per PR with the precedence adjudicated (validation
   disagreement) > agreed in validation > review override > review agree > LLM accepted, and reports counts by source, the
   validation kappa(s), the spot-check agreement rate with a 95% Wilson confidence interval, `rq2_summary.json` and Table VI.

A reason that fits no code goes into **New code (inductive)** as short free text with the primary code left empty (a human
only; the LLM must use the codebook). Use **Note** for doubts.
