# Treat documented RQ2 abstentions as uncoded

- **Date** 2026-12-12
- **Status** Applied

The repaired RQ2 sample contains 74 validation PRs. Two PRs were recorded as abstentions because no code fit.
`data/analysis/rq2/rq2_validation_abstentions.csv` identifies the rows and their assigned validator. The 72 evaluable
PRs supply the human–LLM primary-code pairs. Their agreement is 51 of 72 and Cohen's κ is 0.655, above the 0.60 gate.
The earlier complete annotation set gave κ = 0.581. The reported κ uses the revised annotations and excludes the two
documented abstentions.

The abstained PRs stay in the frozen sample and in the final code ledger with source `validation_abstained`. They receive no
final code and stay outside the reason-frequency denominators. Only an explicit, justified abstention can close a blank
validation row. The remaining disagreements follow the existing adjudication rules. The later decision about review outside
the validation subset is recorded in [decision 0003](0003-rq2-no-additional-review.md).
