# Open questions for the group

Cases where a definition is ambiguous. Each item states the current default used by the scripts.

## Q1 – APR commit threshold: "more than half" vs "≥50%"

- **Paper:** a PR is agent-authored if its first commit or *more than half* of its commits carry commit-level markers.
- **Slide 11:** "≥50%".
- **Difference:** only PRs with an even number of commits where exactly half are marked
  (e.g. 1 of 2, 2 of 4) change label.
- **Current default:** `APR_COMMIT_THRESHOLD = "gt_half"` (paper wording). T05 computes both labels;
  T07 reports the APR count under both thresholds.
- **Decision needed:** align the slide and the paper on one wording.
