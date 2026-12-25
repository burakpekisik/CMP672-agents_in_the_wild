"""F4: check conclusions per PR, to tell a CI pass with a successful check from one where nothing succeeded.

Usage: python -m agents_in_the_wild.mining.ci_conclusions   (or: make mining-ci-conclusions)

Reads the raw GraphQL responses in data/mining/raw/api. The rules of `api_flatten.ci_state` count success,
neutral and skipped as passing, so a commit whose checks were all skipped or neutral is a `pass`. This file
keeps the counts behind that decision; api_prs.csv.gz is not changed.

Output: data/mining/processed/ci_conclusions.csv.gz with repo, number and, for the first and last commit,
`state`, `checks`, `succeeded`, `neutral`, `skipped` (latest run per check; `succeeded` includes commit
statuses).
"""

from __future__ import annotations

import json
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pandas as pd

from agents_in_the_wild import config
from agents_in_the_wild.mining.api_flatten import API_DIR, ci_state, rollup_of

OUT = config.MINING_PROCESSED / "ci_conclusions.csv.gz"
FIELDS = ("state", "checks", "succeeded", "neutral", "skipped")


def pr_row(repo: str, pr: dict) -> dict:
    row = {"repo": repo, "number": pr["number"]}
    for key, tag in (("firstCommit", "first"), ("lastCommit", "last")):
        st = ci_state(rollup_of(pr, key))
        row |= {f"ci_{tag}_{f}": st[f] for f in FIELDS}
    return row


def file_rows(path: Path) -> list[dict]:
    repo = path.stem.replace("__", "/", 1)
    with path.open(encoding="utf-8") as f:
        recs = [json.loads(line) for line in f if line.strip()]
    return [pr_row(repo, r["pr"]) for r in recs if "pr" in r]


def main() -> None:
    files = sorted(API_DIR.glob("*.jsonl"))
    if not files:
        raise SystemExit(f"no raw API files in {API_DIR}: run `make mining-api` first")
    with ProcessPoolExecutor(8) as ex:
        rows = [r for part in ex.map(file_rows, files) for r in part]
    df = pd.DataFrame(rows).sort_values(["repo", "number"], ignore_index=True)
    df.to_csv(OUT, index=False, compression={"method": "gzip", "mtime": 0})
    print(f"{len(df)} PRs in {df['repo'].nunique()} repositories -> {OUT.relative_to(config.ROOT)}")


if __name__ == "__main__":
    main()
