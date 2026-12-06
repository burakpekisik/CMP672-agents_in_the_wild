"""Merge-commit predicate shared by the flattening (api_flatten) and the RQ2 evidence (analysis.rq2).

A merge commit is a commit with at least two parents (`parents{totalCount}` of the GraphQL commit, collected
by `mining.commit_parents` into data/mining/processed/commit_parents.csv.gz). The study counts only
*non-merge* commits as follow-ups, so a merge commit is excluded regardless of any extra edits in it:
conflict resolution cannot be separated from the upstream changes the merge brings in.

The old message regex (`Merge branch|remote-tracking branch|pull request|commit|tag ...`) missed messages
such as "Merge main into X"; it is only a fallback when the parent count of a commit is unknown (the
fallbacks are counted in `STATS`).
"""

from __future__ import annotations

import re
from collections import Counter
from functools import lru_cache
from pathlib import Path

import pandas as pd

from agents_in_the_wild import config

PARENTS_CSV = config.MINING_PROCESSED / "commit_parents.csv.gz"
SYNC_MERGE_MESSAGE = re.compile(
    r"^Merge (branch|remote-tracking branch|pull request|commit|tag)\b", re.IGNORECASE
)
STATS: Counter = Counter()  # by_parents / fallback_regex: how each is_merge_commit decision was made


def is_merge_commit(parent_count: int | None, headline: str | None) -> bool:
    """True if the commit has >= 2 parents; with an unknown parent count, the old message regex decides."""
    if parent_count is None or pd.isna(parent_count):
        STATS["fallback_regex"] += 1
        return bool(SYNC_MERGE_MESSAGE.match(headline or ""))
    STATS["by_parents"] += 1
    return int(parent_count) >= 2


@lru_cache(maxsize=2)
def _load(path: Path) -> dict[str, int]:
    if not path.exists():
        return {}
    df = pd.read_csv(path, usecols=["oid", "parent_count"])
    return dict(zip(df["oid"], df["parent_count"].astype(int), strict=True))


def load_parent_counts(path: Path | None = None) -> dict[str, int]:
    """oid -> parent count of every collected PR commit (empty if the table does not exist yet)."""
    return _load(path or PARENTS_CSV)
