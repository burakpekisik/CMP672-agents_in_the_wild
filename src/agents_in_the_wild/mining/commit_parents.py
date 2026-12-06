"""Parent count of every commit of every PR in api_prs.csv.gz (GraphQL), for merge-commit detection.

Why: the follow-up measures exclude merge commits (>= 2 parents; see `common.merge_commits`). The commit
message regex missed e.g. "Merge main into X", so upstream changes merged into a branch counted as follow-ups.

Query: one `repository(owner,name){ pN: pullRequest(number:N){ commits(first:100){ pageInfo
    nodes{commit{oid parents{totalCount}}} } } }` alias per PR, batched; PRs with more than 100 commits are
    paginated (`max_pages`).
Output: data/mining/raw/commit_parents/<owner>__<name>.jsonl (git-ignored) + `.done` marker per repository,
    then data/mining/processed/commit_parents.csv.gz (repo, number, oid, parent_count; committed).
Usage: python -m agents_in_the_wild.mining.commit_parents [--measure] [--repos owner/name ...] [--table-only]
Resumable: PR numbers already in a repository's file are skipped. Cost log: raw/logs/api_cost.csv (kind
    `parents`).
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pandas as pd

from agents_in_the_wild import config
from agents_in_the_wild.mining.api_collect import (
    COST_CSV,
    Budget,
    Collector,
    Transient,
    log,
    slug,
)

P = config.API
RAW_DIR = config.MINING_RAW / "commit_parents"
LOG_DIR = config.MINING_RAW / "logs"
API_DIR = config.MINING_RAW / "api"
API_PRS = config.MINING_PROCESSED / "api_prs.csv.gz"
PARENTS_CSV = config.MINING_PROCESSED / "commit_parents.csv.gz"
PAGE = 100
BATCH = 20
NODES = "pageInfo{hasNextPage endCursor} nodes{commit{oid parents{totalCount}}}"


def block(number: int) -> str:
    return f"p{number}: pullRequest(number:{number}){{ number commits(first:{PAGE}){{totalCount {NODES}}}}}"


def batch_query(owner: str, name: str, numbers: list[int]) -> str:
    blocks = " ".join(block(n) for n in numbers)
    return (
        f'query{{rateLimit{{cost remaining resetAt}} repository(owner:"{owner}",name:"{name}"){{{blocks}}}}}'
    )


def fetch_batch(col: Collector, owner: str, name: str, numbers: list[int]) -> dict[int, dict | None]:
    repo = f"{owner}/{name}"
    body = col.run(batch_query(owner, name, numbers), repo, "parents", len(numbers))
    data = (body.get("data") or {}).get("repository") or {}
    failed, missing = set(), set()
    for err in body.get("errors") or []:
        path = err.get("path") or []
        alias = path[1] if len(path) > 1 else None
        if err.get("type") == "NOT_FOUND" and alias:
            missing.add(alias)
        elif alias:
            failed.add(alias)
        else:
            raise Transient(f"{err.get('type')}: {str(err.get('message'))[:120]}")
    if failed:
        raise Transient(f"{len(failed)} aliases failed: {sorted(failed)[:3]}")
    return {n: (None if f"p{n}" in missing else data.get(f"p{n}")) for n in numbers}


def complete(col: Collector, repo: str, pr: dict) -> dict:
    """Stored record of one PR: [oid, parent_count] of all its commits (paginated beyond PAGE)."""
    owner, name = repo.split("/")
    c = pr["commits"]
    nodes, truncated = list(c["nodes"]), False
    cursor, more, pages = c["pageInfo"]["endCursor"], c["pageInfo"]["hasNextPage"], 0
    while more:
        pages += 1
        if pages > P["max_pages"]:
            truncated = True
            break
        q = (
            f'query{{rateLimit{{cost remaining resetAt}} repository(owner:"{owner}",name:"{name}")'
            f'{{pullRequest(number:{pr["number"]}){{commits(first:{PAGE}, after:"{cursor}")'
            f"{{{NODES}}}}}}}}}"
        )
        body = col.run(q, repo, "parents:page", 1)
        cc = body["data"]["repository"]["pullRequest"]["commits"]
        nodes += cc["nodes"]
        more, cursor = cc["pageInfo"]["hasNextPage"], cc["pageInfo"]["endCursor"]
    return {
        "number": pr["number"],
        "total": c["totalCount"],
        "truncated": truncated,
        "commits": [[n["commit"]["oid"], n["commit"]["parents"]["totalCount"]] for n in nodes],
    }


def done_numbers(path) -> set[int]:
    out: set[int] = set()
    if path.exists():
        for line in path.open(encoding="utf-8"):
            try:
                r = json.loads(line)
                if "error" not in r:
                    out.add(r["number"])
            except (json.JSONDecodeError, KeyError):
                pass  # torn last line of an interrupted run: fetched again
    return out


def collect_repo(col: Collector, repo: str, numbers: list[int], mark_done: bool = True) -> dict:
    owner, name = repo.split("/")
    path, marker = RAW_DIR / f"{slug(repo)}.jsonl", RAW_DIR / f"{slug(repo)}.done"
    todo = sorted(set(numbers) - done_numbers(path))
    stats = {"repo": repo, "prs": len(numbers), "fetched": 0, "missing": 0, "errors": 0}
    size, i = BATCH, 0
    with open(path, "a", encoding="utf-8") as out:
        while i < len(todo):
            chunk = todo[i : i + size]
            try:
                res = fetch_batch(col, owner, name, chunk)
                lines = []
                for n in chunk:
                    if res[n] is None:
                        stats["missing"] += 1
                        lines.append({"number": n, "missing": True})
                    else:
                        lines.append(complete(col, repo, res[n]))
                        stats["fetched"] += 1
                for rec in lines:
                    out.write(json.dumps(rec) + "\n")
                out.flush()
                i += len(chunk)
            except Transient as exc:
                if size > 1:
                    size = max(1, size // 2)
                    log(f"{repo}: {exc}; shrinking batch to {size}")
                    continue
                log(f"{repo}#{chunk[0]}: {exc}; recording error")
                out.write(json.dumps({"number": chunk[0], "error": str(exc)[:300]}) + "\n")
                out.flush()
                stats["errors"] += 1
                i += 1
    if mark_done and stats["errors"] == 0:
        marker.write_text(f"{dt.datetime.now(dt.UTC):%Y-%m-%dT%H:%M:%SZ}\n", encoding="utf-8")
    return stats


# --- processed table ---------------------------------------------------------------------------------
def build_table(prs: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    """commit_parents.csv.gz rows (repo, number, oid, parent_count) and a consistency summary against the
    raw API collection (commit counts per PR)."""
    rows, summary = [], {"prs_with_record": 0, "prs_without_record": 0, "count_mismatch": 0, "truncated": 0}
    for repo, g in prs.groupby("repo"):
        path = RAW_DIR / f"{slug(repo)}.jsonl"
        recs: dict[int, dict] = {}
        if path.exists():
            for line in path.open(encoding="utf-8"):
                try:
                    r = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if "commits" in r:
                    recs[r["number"]] = r
        for n, k in zip(g["number"], g["commit_total"], strict=True):
            r = recs.get(int(n))
            if r is None:
                summary["prs_without_record"] += 1
                continue
            summary["prs_with_record"] += 1
            summary["truncated"] += bool(r["truncated"])
            if len(r["commits"]) != min(int(k), 250):  # GitHub lists at most 250 commits per PR
                summary["count_mismatch"] += 1
            rows += [(repo, int(n), oid, pc) for oid, pc in r["commits"]]
    return pd.DataFrame(rows, columns=["repo", "number", "oid", "parent_count"]), summary


def load_scope() -> dict[str, list[int]]:
    prs = pd.read_csv(API_PRS, usecols=["repo", "number"])
    return {r: sorted(g["number"].tolist()) for r, g in prs.groupby("repo")}


def measure(col: Collector, scope: dict[str, list[int]]) -> None:
    """Cost of a small batch: 3 repositories x 40 PRs, extrapolated to the whole scope."""
    import random

    rng = random.Random(config.SEED)
    repos = rng.sample(sorted(scope), 3)
    pts = prs = 0
    t0 = time.time()
    for repo in repos:
        nums = rng.sample(scope[repo], min(40, len(scope[repo])))
        before = len(pd.read_csv(COST_CSV)) if COST_CSV.exists() else 0
        collect_repo(col, repo, nums, mark_done=False)
        c = pd.read_csv(COST_CSV).iloc[before:]
        c = c[c["kind"].str.startswith("parents")]
        pts += int(c["cost"].sum())
        prs += len(nums)
    total = sum(map(len, scope.values()))
    sec = time.time() - t0
    log(
        f"measured {prs} PRs: {pts} points, {sec:.0f}s -> extrapolated {total} PRs: "
        f"{pts / prs * total:.0f} points, {sec / prs * total / 3600 / P['workers']:.2f} h wall clock"
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--measure", action="store_true")
    ap.add_argument("--repos", nargs="*")
    ap.add_argument("--table-only", action="store_true", help="only rebuild commit_parents.csv.gz")
    args = ap.parse_args()
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    scope = load_scope()
    log(f"scope: {sum(map(len, scope.values()))} PRs in {len(scope)} repositories")
    col = Collector(Budget(P["reserve_points"]))
    if args.measure:
        measure(col, scope)
        return
    if not args.table_only:
        repos = [
            r
            for r in scope
            if (not args.repos or r in args.repos) and not (RAW_DIR / f"{slug(r)}.done").exists()
        ]
        repos.sort(key=lambda r: -len(scope[r]))
        log(f"{len(repos)} repositories to collect")
        t0, done, lock = time.time(), 0, threading.Lock()

        def work(repo: str) -> None:
            nonlocal done
            try:
                s = collect_repo(col, repo, scope[repo])
            except Exception as exc:  # keep going; the repository stays without a marker
                log(f"{repo}: FAILED {type(exc).__name__}: {str(exc)[:200]}")
                return
            with lock:
                done += 1
                log(
                    f"[{done}/{len(repos)}] {repo}: {s['fetched']} fetched, {s['missing']} missing, "
                    f"{s['errors']} errors (budget {col.budget.remaining}, {time.time() - t0:.0f}s)"
                )

        with ThreadPoolExecutor(max_workers=P["workers"]) as ex:
            list(ex.map(work, repos))
    prs = pd.read_csv(API_PRS, usecols=["repo", "number", "commit_total"])
    table, summary = build_table(prs)
    table.to_csv(PARENTS_CSV, index=False, compression={"method": "gzip", "mtime": 0})
    log(f"commit_parents.csv.gz: {len(table)} commits; {summary}")
    log(f"merge commits (>= 2 parents): {int((table['parent_count'] >= 2).sum())}")


if __name__ == "__main__":
    main()
