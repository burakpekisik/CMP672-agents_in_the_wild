"""T03: write reports/pilot/marker_table.csv (every build/CI, strong, weak and bot pattern with its source).

Usage: python -m agents_in_the_wild.pilot.marker_table   (or: make pilot-markers)
"""

from __future__ import annotations

import collections

import pandas as pd

from agents_in_the_wild import config
from agents_in_the_wild.heuristics import build_ci
from agents_in_the_wild.heuristics.agents import default_markers
from agents_in_the_wild.heuristics.bots import default_bots


def main() -> None:
    rows = build_ci.pattern_rows() + default_markers().marker_rows() + default_bots().pattern_rows()
    df = pd.DataFrame(rows)
    out = config.PILOT_REPORTS / "marker_table.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(out, index=False)
    print(f"wrote {out.relative_to(config.ROOT)}: {len(df)} rows")
    for (level, field), n in sorted(collections.Counter(zip(df.level, df.field, strict=True)).items()):
        print(f"  {level:9} {field:35} {n}")


if __name__ == "__main__":
    main()
