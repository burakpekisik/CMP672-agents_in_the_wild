"""T04 checks: example PR records, own-range subjects of random PRs, observed agent/bot identities.

Usage: python -m agents_in_the_wild.pilot.scan.inspect_scan [--max-rank N]   (or: make pilot-inspect)

Writes reports/pilot/observed_agent_identities.csv: every commit identity (author, committer, co-author) that
is an agent account, matches an agent e-mail, or looks like a GitHub App (`[bot]`). Human identities are not
written (privacy); weak name-only matches are counted per tool instead.
"""

from __future__ import annotations

import argparse
import collections
import json
import random

import pandas as pd

from agents_in_the_wild import config
from agents_in_the_wild.heuristics.agents import STRONG, default_markers
from agents_in_the_wild.heuristics.bots import default_bots
from agents_in_the_wild.pilot.scan.scan_repo import SCAN_DIR, repo_slug


def load_prs(max_rank: int) -> list[tuple[int, str, dict]]:
    order = pd.read_csv(config.PILOT_PROCESSED / "pilot_order.csv")
    out = []
    for r in order[order["rank"] <= max_rank].itertuples():
        f = SCAN_DIR / f"{repo_slug(r.owner, r.name)}.jsonl"
        if f.exists():
            for line in f.open(encoding="utf-8"):
                out.append((r.rank, f"{r.owner}/{r.name}", json.loads(line)))
    return out


def compact(pr: dict) -> dict:
    keep = {k: v for k, v in pr.items() if k not in ("commits", "changed_paths")}
    keep["changed_paths_sample"] = pr["changed_paths"][:5]
    keep["commits"] = [
        {
            k: c[k]
            for k in (
                "sha",
                "author_date",
                "subject",
                "parent_count",
                "path_count",
                "marker_hits",
                "copilot_review_suggestion",
            )
        }
        for c in pr["commits"][:3]
    ]
    return keep


def observed_identities(prs) -> pd.DataFrame:
    markers, bots = default_markers(), default_bots()
    counts: collections.Counter = collections.Counter()
    repos: dict = collections.defaultdict(set)
    for _, repo, pr in prs:
        for c in pr["commits"]:
            ids = [
                ("author", c["author_name"], c["author_email"]),
                ("committer", c["committer_name"], c["committer_email"]),
            ]
            ids += [("coauthor", n, e) for n, e in c["coauthors"]]
            for role, n, e in ids:
                hits = [h for h in markers.identity_hits(n, e, role) if h.level == STRONG]
                looks_app = "[bot]" in (n or "").lower() or "[bot]" in (e or "").lower()
                if not hits and not looks_app:
                    continue
                key = (
                    role,
                    n,
                    e.lower(),
                    hits[0].tool if hits else "",
                    hits[0].tool_kind if hits else "",
                    bots.match(n, e).pattern if bots.match(n, e) else "",
                )
                counts[key] += 1
                repos[key].add(repo)
    rows = [
        {
            "role": k[0],
            "name": k[1],
            "email": k[2],
            "agent_tool": k[3],
            "tool_kind": k[4],
            "bot_pattern": k[5],
            "commits": v,
            "repos": len(repos[k]),
        }
        for k, v in counts.items()
    ]
    cols = ["role", "name", "email", "agent_tool", "tool_kind", "bot_pattern", "commits", "repos"]
    return pd.DataFrame(rows, columns=cols).sort_values(["agent_tool", "commits"], ascending=[True, False])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--max-rank", type=int, default=config.PILOT_N)
    ap.add_argument("--examples", type=int, default=3)
    args = ap.parse_args()
    prs = load_prs(args.max_rank)
    rng = random.Random(config.SEED)
    print(f"{len(prs)} PR records from {len({r for _, r, _ in prs})} repositories\n")

    with_commits = [p for p in prs if p[2]["commits"]]
    print(f"=== {args.examples} example PR records ===")
    for rank, repo, pr in rng.sample(with_commits, min(args.examples, len(with_commits))):
        print(f"\n# rank {rank} {repo} #{pr['number']}")
        print(json.dumps(compact(pr), indent=1, ensure_ascii=False)[:3000])

    print("\n=== own-range subjects of 5 random PRs from different repositories ===")
    by_repo = collections.defaultdict(list)
    for p in with_commits:
        by_repo[p[1]].append(p)
    for repo in rng.sample(sorted(by_repo), min(5, len(by_repo))):
        rank, _, pr = rng.choice(by_repo[repo])
        print(
            f"\n{repo}#{pr['number']} base={pr['range_base']} own={pr['commit_count']} "
            f"naive={pr['naive_commit_count']} merged_proxy={pr['merged_proxy_reason']}"
        )
        for c in pr["commits"][:15]:
            print(f"   {c['sha'][:9]} {c['author_date'][:10]} {c['subject'][:90]}")

    ident = observed_identities(prs)
    out = config.PILOT_REPORTS / "observed_agent_identities.csv"
    ident.to_csv(out, index=False)
    print(f"\n=== observed agent / app identities ({out.relative_to(config.ROOT)}) ===")
    print(ident.to_string(index=False, max_colwidth=45) if len(ident) else "none")


if __name__ == "__main__":
    main()
