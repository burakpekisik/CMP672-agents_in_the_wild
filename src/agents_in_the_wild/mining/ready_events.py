"""Decision 7: collect the draft / ready-for-review timeline of every PR in api_prs.csv.gz (GraphQL).

Why: the Copilot coding agent opens its PR as a draft and commits the actual work afterwards, so "commits
authored after `createdAt`" counted its whole change as follow-up. The review anchor (see
`review_anchor`) is the first ReadyForReviewEvent when the PR was created as a draft, else `createdAt`.

Query: one `repository(owner,name){ pullRequest(number) ... }` alias per PR, batched; per PR the
    READY_FOR_REVIEW_EVENT and CONVERT_TO_DRAFT_EVENT timeline items (first 50; `pageInfo.hasNextPage`
    triggers follow-up pages; `timelineItems.totalCount` ignores the itemTypes filter and is not used).
Output: data/mining/raw/ready_events/<owner>__<name>.jsonl (git-ignored) + `.done` marker per repository,
    then data/mining/processed/review_anchor.csv (committed).
Usage: python -m agents_in_the_wild.mining.ready_events [--measure] [--repos owner/name ...] [--table-only]
Resumable: PR numbers already in a repository's file are skipped. Cost log: raw/logs/api_cost.csv (kind
    `ready`).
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
RAW_DIR = config.MINING_RAW / "ready_events"
LOG_DIR = config.MINING_RAW / "logs"
API_PRS = config.MINING_PROCESSED / "api_prs.csv.gz"
ANCHOR_CSV = config.MINING_PROCESSED / "review_anchor.csv"
PAGE = 50
BATCH = 40
EVENT_TYPES = "[READY_FOR_REVIEW_EVENT, CONVERT_TO_DRAFT_EVENT]"
ANCHOR_COLUMNS = [
    "repo",
    "number",
    "created_at",
    "is_draft_now",
    "first_ready_at",
    "first_convert_to_draft_at",
    "created_as_draft",
    "anchor_at",
    "anchor_basis",
    "events_truncated",
]


# --- the rule (pure, unit-tested) -------------------------------------------------------------------
def review_anchor(created_at: str, is_draft_now: bool, events: list[dict]) -> dict:
    """Review anchor of one PR from its draft timeline events ([{type, createdAt}], any order).

    Created as draft <=> (a ReadyForReviewEvent exists and no ConvertToDraftEvent precedes the first one)
    or (no events at all and the PR is a draft now). Anchor: first ReadyForReviewEvent (`ready_for_review`);
    `never_ready` (anchor_at empty = +infinity) for a draft never marked ready; else `createdAt`
    (`created`). A PR with only ConvertToDraft events was created ready (it was converted later).
    """
    ready = sorted(e["createdAt"] for e in events if e["type"] == "ReadyForReviewEvent")
    conv = sorted(e["createdAt"] for e in events if e["type"] == "ConvertToDraftEvent")
    first_ready = ready[0] if ready else None
    first_conv = conv[0] if conv else None
    if first_ready:
        created_as_draft = not (first_conv and first_conv < first_ready)
    elif not events:
        created_as_draft = bool(is_draft_now)
    else:  # only ConvertToDraft events: it was ready first, then converted
        created_as_draft = False
    if created_as_draft and first_ready:
        anchor_at, basis = first_ready, "ready_for_review"
    elif created_as_draft:
        anchor_at, basis = None, "never_ready"
    else:
        anchor_at, basis = created_at, "created"
    return {
        "first_ready_at": first_ready,
        "first_convert_to_draft_at": first_conv,
        "created_as_draft": created_as_draft,
        "anchor_at": anchor_at,
        "anchor_basis": basis,
    }


# --- queries ---------------------------------------------------------------------------------------
TIMELINE_NODES = (
    "nodes{__typename ... on ReadyForReviewEvent{createdAt} ... on ConvertToDraftEvent{createdAt}}"
)


def block(number: int) -> str:
    return (
        f"p{number}: pullRequest(number:{number}){{ number isDraft createdAt "
        f"timelineItems(first:{PAGE}, itemTypes:{EVENT_TYPES}){{pageInfo{{hasNextPage endCursor}} "
        f"{TIMELINE_NODES}}}}}"
    )


def batch_query(owner: str, name: str, numbers: list[int]) -> str:
    blocks = " ".join(block(n) for n in numbers)
    return (
        f'query{{rateLimit{{cost remaining resetAt}} repository(owner:"{owner}",name:"{name}"){{{blocks}}}}}'
    )


def fetch_batch(col: Collector, owner: str, name: str, numbers: list[int]) -> dict[int, dict | None]:
    repo = f"{owner}/{name}"
    body = col.run(batch_query(owner, name, numbers), repo, "ready", len(numbers))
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
    """Stored record of one PR: events from all pages (a PR with > PAGE events is paginated)."""
    owner, name = repo.split("/")
    t = pr["timelineItems"]
    nodes, truncated = list(t["nodes"]), False
    cursor = t["pageInfo"]["endCursor"]
    more, pages = t["pageInfo"]["hasNextPage"], 0
    while more:
        pages += 1
        if pages > P["max_pages"]:
            truncated = True
            break
        q = (
            f'query{{rateLimit{{cost remaining resetAt}} repository(owner:"{owner}",name:"{name}")'
            f"{{pullRequest(number:{pr['number']}){{timelineItems(first:{PAGE}, itemTypes:{EVENT_TYPES}, "
            f'after:"{cursor}"){{pageInfo{{hasNextPage endCursor}} {TIMELINE_NODES}}}}}}}}}'
        )
        body = col.run(q, repo, "ready:page", 1)
        c = body["data"]["repository"]["pullRequest"]["timelineItems"]
        nodes += c["nodes"]
        more, cursor = c["pageInfo"]["hasNextPage"], c["pageInfo"]["endCursor"]
    return {
        "number": pr["number"],
        "isDraft": pr["isDraft"],
        "createdAt": pr["createdAt"],
        "events": [{"type": n["__typename"], "createdAt": n["createdAt"]} for n in nodes],
        "truncated": truncated,
    }


# --- per repository ----------------------------------------------------------------------------------
def done_numbers(path) -> set[int]:
    out: set[int] = set()
    if path.exists():
        for line in path.open(encoding="utf-8"):
            try:
                out.add(json.loads(line)["number"])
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


# --- processed table -----------------------------------------------------------------------------------
def build_table(prs: pd.DataFrame) -> pd.DataFrame:
    """review_anchor.csv rows for every PR of `prs` (repo, number) that has a raw record."""
    rows = []
    for repo, g in prs.groupby("repo"):
        path = RAW_DIR / f"{slug(repo)}.jsonl"
        if not path.exists():
            continue
        recs = {}
        for line in path.open(encoding="utf-8"):
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            if "events" in r:
                recs[r["number"]] = r
        for n in g["number"]:
            r = recs.get(int(n))
            if r is None:
                continue
            a = review_anchor(r["createdAt"], r["isDraft"], r["events"])
            rows.append(
                {
                    "repo": repo,
                    "number": int(n),
                    "created_at": r["createdAt"],
                    "is_draft_now": r["isDraft"],
                    **a,
                    "events_truncated": r["truncated"],
                }
            )
    return pd.DataFrame(rows, columns=ANCHOR_COLUMNS)


def load_scope(all_labels: bool = True) -> dict[str, list[int]]:
    prs = pd.read_csv(API_PRS, usecols=["repo", "number", "analysis_group"])
    if not all_labels:
        prs = prs[prs["analysis_group"].isin(["apr", "hpr"])]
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
        c = c[c["kind"].str.startswith("ready")]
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
    ap.add_argument("--apr-hpr-only", action="store_true", help="restrict to analysis_group apr/hpr")
    ap.add_argument("--table-only", action="store_true", help="only rebuild review_anchor.csv")
    args = ap.parse_args()
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    scope = load_scope(not args.apr_hpr_only)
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
    prs = pd.read_csv(API_PRS, usecols=["repo", "number"])
    table = build_table(prs)
    table.to_csv(ANCHOR_CSV, index=False)
    log(
        f"review_anchor.csv: {len(table)} of {len(prs)} PRs; "
        f"basis {table['anchor_basis'].value_counts().to_dict()}"
    )
    log(f"events truncated: {int(table['events_truncated'].sum())}")


if __name__ == "__main__":
    main()
