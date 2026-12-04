"""F3/F4: collect authoritative PR data for the candidate PRs through the GitHub GraphQL API (read-only).

Candidates: in-scope APR / HPR / mixed PRs of eligible repositories in
    data/mining/processed/pr_classified.csv.gz.
Query: one `repository(owner,name){ pullRequest(number) ... }` alias per PR, batched; every query also reads
    `rateLimit{cost remaining resetAt}`. Connections that exceed their page (commits, reviews, review threads,
    labels, check contexts) are paginated with follow-up queries; a truncation flag is stored only when the
    page cap (`max_pages`) was hit.
Check data: `statusCheckRollup.contexts` of the FIRST and the LAST commit (check runs and legacy status
    contexts in one connection), plus `isRequired` for the PR.
Output: data/mining/raw/api/<owner>__<name>.jsonl (one JSON line per PR; git-ignored) and `.done` markers.
Usage: python -m agents_in_the_wild.mining.api_collect [--measure] [--repos owner/name ...]
Resumable: PR numbers already in a repository's file are skipped; a repository is finished by its `.done`
    marker.
Budget: keeps `reserve_points` GraphQL points in reserve, sleeps until reset, backs off on secondary limits
    and shrinks the batch on timeouts / resource-limit errors.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import random
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd

from agents_in_the_wild import config
from agents_in_the_wild.common.gh import GhError, graphql

P = config.API
API_DIR = config.MINING_RAW / "api"
LOG_DIR = config.MINING_RAW / "logs"
COST_CSV = LOG_DIR / "api_cost.csv"
COST_FIELDS = ["ts", "repo", "kind", "n_prs", "cost", "seconds", "remaining", "ok"]
CLASSIFIED = config.MINING_PROCESSED / "pr_classified.csv.gz"
REPO_SUMMARY = config.MINING_PROCESSED / "repo_summary.csv"
CANDIDATE_LABELS = ("apr", "hpr", "mixed")

PERSON = "name email user{login}"
COMMIT_NODE = (
    "nodes{commit{oid committedDate authoredDate additions deletions messageHeadline message "
    f"author{{{PERSON}}} committer{{{PERSON}}}}}}}"
)
PAGE_INFO = "pageInfo{hasNextPage endCursor}"
REVIEW_NODE = "nodes{state submittedAt body author{login}}"
THREAD_NODE = "nodes{isResolved isOutdated comments(first:1){totalCount}}"
LABEL_NODE = "nodes{name}"


def log(msg: str) -> None:
    print(f"{dt.datetime.now(dt.UTC):%Y-%m-%d %H:%M:%S}Z {msg}", flush=True)


def slug(repo: str) -> str:
    return repo.replace("/", "__")


def contexts_fragment(number: int, after: str | None = None) -> str:
    aft = f', after:"{after}"' if after else ""
    return (
        f"contexts(first:{P['contexts_page']}{aft}){{totalCount {PAGE_INFO} nodes{{__typename "
        "... on CheckRun{name status conclusion startedAt completedAt databaseId "
        f"isRequired(pullRequestNumber:{number}) "
        "checkSuite{app{slug} workflowRun{databaseId event runNumber workflow{name}}}} "
        f"... on StatusContext{{context state createdAt isRequired(pullRequestNumber:{number})}}}}}}"
    )


def rollup_fragment(number: int) -> str:
    return f"nodes{{commit{{oid statusCheckRollup{{state {contexts_fragment(number)}}}}}}}"


def pr_block(alias: str, number: int) -> str:
    return (
        f"{alias}: pullRequest(number:{number}){{ number title body state isDraft createdAt closedAt "
        "mergedAt merged "
        "mergedBy{login __typename} author{login __typename} authorAssociation baseRefName headRefName "
        "headRepository{nameWithOwner} additions deletions changedFiles "
        f"labels(first:{P['labels_page']}){{totalCount {PAGE_INFO} {LABEL_NODE}}} "
        "comments{totalCount} "
        f"reviewThreads(first:{P['threads_page']}){{totalCount {PAGE_INFO} {THREAD_NODE}}} "
        f"reviews(first:{P['reviews_page']}){{totalCount {PAGE_INFO} {REVIEW_NODE}}} "
        f"commits(first:{P['commits_page']}){{totalCount {PAGE_INFO} {COMMIT_NODE}}} "
        f"firstCommit: commits(first:1){{{rollup_fragment(number)}}} "
        f"lastCommit: commits(last:1){{{rollup_fragment(number)}}}}}"
    )


def batch_query(owner: str, name: str, numbers: list[int]) -> str:
    blocks = " ".join(pr_block(f"p{n}", n) for n in numbers)
    return (
        f'query{{rateLimit{{cost remaining resetAt}} repository(owner:"{owner}",name:"{name}"){{{blocks}}}}}'
    )


# --- budget ------------------------------------------------------------------------------
class Budget:
    """Shared GraphQL points budget: sleeps until reset when fewer than `reserve` points remain."""

    def __init__(self, reserve: int):
        self.reserve = reserve
        self.remaining: int | None = None
        self.reset_at: str | None = None
        self.lock = threading.Lock()

    def update(self, rate: dict | None) -> None:
        if rate and rate.get("remaining") is not None:
            with self.lock:
                self.remaining, self.reset_at = rate["remaining"], rate["resetAt"]

    def wait(self, expected_cost: int = 1) -> None:
        with self.lock:
            if self.remaining is None:
                rate = graphql("query{rateLimit{cost remaining resetAt}}")["data"]["rateLimit"]
                self.remaining, self.reset_at = rate["remaining"], rate["resetAt"]
            if self.remaining - expected_cost < self.reserve:
                reset = dt.datetime.fromisoformat(self.reset_at.replace("Z", "+00:00"))
                seconds = max(0.0, (reset - dt.datetime.now(dt.UTC)).total_seconds()) + 5
                log(f"budget low ({self.remaining} left, reserve {self.reserve}); sleeping {seconds:.0f}s")
                time.sleep(seconds)
                rate = graphql("query{rateLimit{cost remaining resetAt}}")["data"]["rateLimit"]
                self.remaining, self.reset_at = rate["remaining"], rate["resetAt"]


class Transient(RuntimeError):
    """The query failed in a way that a smaller batch may avoid (timeout, resource limit, server error)."""


class Collector:
    def __init__(self, budget: Budget):
        self.budget = budget
        self.cost_lock = threading.Lock()
        self.avg_cost = 1.0

    def _log_cost(self, repo, kind, n, cost, seconds, ok):
        with self.cost_lock:
            COST_CSV.parent.mkdir(parents=True, exist_ok=True)
            new = not COST_CSV.exists()
            with open(COST_CSV, "a", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                if new:
                    w.writerow(COST_FIELDS)
                w.writerow(
                    [
                        f"{dt.datetime.now(dt.UTC):%Y-%m-%dT%H:%M:%SZ}",
                        repo,
                        kind,
                        n,
                        cost,
                        f"{seconds:.2f}",
                        self.budget.remaining,
                        int(ok),
                    ]
                )

    def run(self, query: str, repo: str, kind: str, n_prs: int) -> dict:
        """One GraphQL call with budget wait and backoff on rate limits. Raises Transient for shrinkable
        errors."""
        last = ""
        for attempt in range(1, 6):
            self.budget.wait(max(1, int(self.avg_cost * n_prs) + 1))
            t0 = time.time()
            try:
                body = graphql(query, timeout=P["query_timeout_s"])
            except subprocess.TimeoutExpired as exc:
                self._log_cost(repo, kind, n_prs, 0, time.time() - t0, False)
                raise Transient("client timeout") from exc
            except GhError as exc:
                last = str(exc)
                self._log_cost(repo, kind, n_prs, 0, time.time() - t0, False)
                low = last.lower()
                if (
                    "rate limit" in low
                    or "secondary" in low
                    or "abuse" in low
                    or "403" in low
                    or "429" in low
                ):
                    wait = 60 * attempt
                    log(f"secondary/rate limit ({last[:80]}); sleeping {wait}s")
                    time.sleep(wait)
                    continue
                if "502" in last or "504" in last or "timeout" in low:
                    raise Transient(last) from exc  # the same batch would time out again: shrink at once
                time.sleep(5 * attempt)
                if attempt >= 3:
                    raise Transient(last) from exc
                continue
            rate = (body.get("data") or {}).get("rateLimit")
            self.budget.update(rate)
            if rate and n_prs:
                self.avg_cost = 0.9 * self.avg_cost + 0.1 * (rate["cost"] / n_prs)
            self._log_cost(repo, kind, n_prs, (rate or {}).get("cost", 0), time.time() - t0, True)
            for err in body.get("errors") or []:
                if err.get("type") == "RATE_LIMITED":
                    log("RATE_LIMITED; waiting for reset")
                    self.budget.remaining = 0
                    self.budget.wait(1)
                    raise Transient("rate limited")
            return body
        raise Transient(f"gave up after rate-limit retries: {last[:120]}")

    # --- one batch -------------------------------------------------------------------------
    def fetch_batch(self, owner: str, name: str, numbers: list[int]) -> dict[int, dict | None]:
        """PR node (or None when NOT_FOUND) per number. Raises Transient if any alias failed otherwise."""
        repo = f"{owner}/{name}"
        body = self.run(batch_query(owner, name, numbers), repo, "batch", len(numbers))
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

    # --- pagination --------------------------------------------------------------------------
    def _paginate(
        self, repo: str, number: int, conn: str, node_fields: str, first: int, cursor: str
    ) -> tuple:
        """Follow-up pages of one PR connection. Returns (nodes, truncated)."""
        owner, name = repo.split("/")
        nodes: list = []
        for _ in range(P["max_pages"]):
            q = (
                f'query{{rateLimit{{cost remaining resetAt}} repository(owner:"{owner}",name:"{name}")'
                f'{{pullRequest(number:{number}){{{conn}(first:{first}, after:"{cursor}")'
                f"{{{PAGE_INFO} {node_fields}}}}}}}}}"
            )
            body = self.run(q, repo, f"page:{conn}", 1)
            c = body["data"]["repository"]["pullRequest"][conn]
            nodes += c["nodes"]
            if not c["pageInfo"]["hasNextPage"]:
                return nodes, False
            cursor = c["pageInfo"]["endCursor"]
        return nodes, True

    def _paginate_contexts(self, repo: str, number: int, oid: str, cursor: str) -> tuple:
        owner, name = repo.split("/")
        nodes: list = []
        for _ in range(P["max_pages"]):
            ctx = contexts_fragment(number, cursor)
            q = (
                f'query{{rateLimit{{cost remaining resetAt}} repository(owner:"{owner}",name:"{name}")'
                f'{{object(oid:"{oid}"){{... on Commit{{statusCheckRollup{{{ctx}}}}}}}}}}}'
            )
            body = self.run(q, repo, "page:contexts", 1)
            c = body["data"]["repository"]["object"]["statusCheckRollup"]["contexts"]
            nodes += c["nodes"]
            if not c["pageInfo"]["hasNextPage"]:
                return nodes, False
            cursor = c["pageInfo"]["endCursor"]
        return nodes, True

    def complete_pr(self, repo: str, pr: dict) -> dict:
        """Fill every paginated connection of a PR node, compact reviews, and return the stored record."""
        flags: dict[str, bool] = {}
        number = pr["number"]
        for conn, fields, first in (
            ("commits", COMMIT_NODE, P["commits_page"]),
            ("reviews", REVIEW_NODE, P["reviews_page"]),
            ("reviewThreads", THREAD_NODE, P["threads_page"]),
            ("labels", LABEL_NODE, P["labels_page"]),
        ):
            c = pr[conn]
            if c["pageInfo"]["hasNextPage"]:
                more, trunc = self._paginate(repo, number, conn, fields, first, c["pageInfo"]["endCursor"])
                c["nodes"] += more
                flags[f"{conn}_truncated"] = trunc
            else:
                flags[f"{conn}_truncated"] = False
            c["pageInfo"] = {"hasNextPage": False, "endCursor": None}
        for key in ("firstCommit", "lastCommit"):
            nodes = pr[key]["nodes"]
            rollup = nodes[0]["commit"]["statusCheckRollup"] if nodes else None
            flags[f"{key}_checks_truncated"] = False
            if rollup and rollup["contexts"]["pageInfo"]["hasNextPage"]:
                ctx = rollup["contexts"]
                more, trunc = self._paginate_contexts(
                    repo, number, nodes[0]["commit"]["oid"], ctx["pageInfo"]["endCursor"]
                )
                ctx["nodes"] += more
                ctx["pageInfo"] = {"hasNextPage": False, "endCursor": None}
                flags[f"{key}_checks_truncated"] = trunc
        for r in pr["reviews"]["nodes"]:  # keep the length, not the text
            r["bodyLength"] = len(r.pop("body") or "")
        return {
            "number": number,
            "fetched_at": f"{dt.datetime.now(dt.UTC):%Y-%m-%dT%H:%M:%SZ}",
            "flags": flags,
            "pr": pr,
        }


# --- per repository --------------------------------------------------------------------------
def done_numbers(path: Path) -> set[int]:
    if not path.exists():
        return set()
    out = set()
    for line in path.open(encoding="utf-8"):
        try:
            out.add(json.loads(line)["number"])
        except (json.JSONDecodeError, KeyError):
            pass  # a torn last line from an interrupted run: that PR is fetched again
    return out


def collect_repo(col: Collector, repo: str, numbers: list[int], mark_done: bool = True) -> dict:
    owner, name = repo.split("/")
    path = API_DIR / f"{slug(repo)}.jsonl"
    marker = API_DIR / f"{slug(repo)}.done"
    todo = sorted(set(numbers) - done_numbers(path))
    stats = {"repo": repo, "prs": len(numbers), "fetched": 0, "missing": 0, "errors": 0}
    size = P["batch_size"]
    ceiling = P[
        "max_batch_size"
    ]  # lowered after a failure so that the batch does not creep back into timeouts
    successes = 0
    with open(path, "a", encoding="utf-8") as out:
        i = 0
        while i < len(todo):
            chunk = todo[i : i + size]
            try:
                res = col.fetch_batch(owner, name, chunk)
                lines = []
                for n in chunk:
                    if res[n] is None:
                        stats["missing"] += 1
                        lines.append({"number": n, "missing": True})
                    else:
                        lines.append(col.complete_pr(repo, res[n]))
                        stats["fetched"] += 1
                for rec in lines:
                    out.write(json.dumps(rec, ensure_ascii=False) + "\n")
                out.flush()
                i += len(chunk)
                successes += 1
                if successes >= 5 and size < ceiling:
                    size, successes = size + 1, 0
            except Transient as exc:
                successes = 0
                if size > P["min_batch_size"]:
                    ceiling = min(ceiling, size - 1)
                    size = max(P["min_batch_size"], size // 2)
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


# --- candidates and measurement ------------------------------------------------------------------
def load_candidates() -> dict[str, list[int]]:
    prs = pd.read_csv(
        CLASSIFIED,
        usecols=["repo", "number", "in_scope", "label"],
        dtype={"repo": str, "number": int, "label": str},
    )
    eligible = set(pd.read_csv(REPO_SUMMARY, usecols=["repo", "eligible"]).query("eligible")["repo"])
    c = prs[prs["in_scope"] & prs["label"].isin(CANDIDATE_LABELS) & prs["repo"].isin(eligible)]
    return {r: sorted(g["number"].tolist()) for r, g in c.groupby("repo")}


def measurement_repos(cands: dict[str, list[int]]) -> list[str]:
    """gh-aw (the largest repository) plus a seeded stratified sample over the size-sorted others."""
    rng = random.Random(config.SEED)
    k = P["measure_repos"]
    others = sorted((r for r in cands if r != "github/gh-aw"), key=lambda r: (len(cands[r]), r))
    chosen = ["github/gh-aw"] if "github/gh-aw" in cands else []
    need = k - len(chosen)
    bounds = [round(i * len(others) / need) for i in range(need + 1)]
    for a, b in zip(bounds, bounds[1:], strict=False):
        chosen.append(rng.choice(others[a:b]))
    return chosen


def measure(col: Collector, cands: dict[str, list[int]]) -> None:
    repos = measurement_repos(cands)
    rng = random.Random(config.SEED)
    total_prs = sum(len(v) for v in cands.values())
    rows = []
    for repo in repos:
        nums = cands[repo]
        sample = sorted(rng.sample(nums, min(len(nums), P["measure_prs_per_repo"])))
        before = COST_CSV.read_text().count("\n") if COST_CSV.exists() else 1
        t0 = time.time()
        stats = collect_repo(col, repo, sample, mark_done=False)
        sec = time.time() - t0
        cost = pd.read_csv(COST_CSV).iloc[before - 1 :]
        points = cost["cost"].sum()
        rows.append(
            {
                "repo": repo,
                "candidates": len(nums),
                "measured": stats["fetched"],
                "points": int(points),
                "seconds": round(sec, 1),
                "points_per_pr": points / max(1, stats["fetched"]),
                "seconds_per_pr": sec / max(1, stats["fetched"]),
            }
        )
        log(f"measured {rows[-1]}")
    df = pd.DataFrame(rows)
    # PR-weighted mean cost per PR over the measured repositories, applied to all candidates
    w = df["candidates"] / df["candidates"].sum()
    ppp, spp = float((w * df["points_per_pr"]).sum()), float((w * df["seconds_per_pr"]).sum())
    usable = 5000 - P["reserve_points"]
    hours_points = total_prs * ppp / usable
    hours_time = total_prs * spp / P["workers"] / 3600
    out = {
        "candidate_prs": total_prs,
        "candidate_repos": len(cands),
        "measured_repos": len(df),
        "measured_prs": int(df["measured"].sum()),
        "points_per_pr_weighted": ppp,
        "seconds_per_pr_weighted": spp,
        "workers": P["workers"],
        "hours_by_points_budget": hours_points,
        "hours_by_wallclock": hours_time,
        "eta_hours": max(hours_points, hours_time),
        "max_hours": P["max_hours"],
        "proceed": max(hours_points, hours_time) <= P["max_hours"],
    }
    df.to_csv(config.MINING_RAW / "logs" / "api_measure.csv", index=False)
    (config.MINING_RAW / "logs" / "api_measure.json").write_text(json.dumps(out, indent=2))
    print(df.to_string(index=False))
    print(json.dumps(out, indent=2))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--measure", action="store_true", help="F3: measure cost on a sample, do not mark done")
    ap.add_argument("--repos", nargs="*", help="restrict to these repositories (owner/name)")
    args = ap.parse_args()
    API_DIR.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    cands = load_candidates()
    log(f"candidates: {sum(map(len, cands.values()))} PRs in {len(cands)} eligible repositories")
    col = Collector(Budget(P["reserve_points"]))
    if args.measure:
        measure(col, cands)
        return
    repos = [r for r in cands if not args.repos or r in args.repos]
    repos = [r for r in repos if not (API_DIR / f"{slug(r)}.done").exists()]
    repos.sort(key=lambda r: -len(cands[r]))
    log(f"{len(repos)} repositories to collect")
    t0 = time.time()
    done = 0
    lock = threading.Lock()

    def work(repo: str):
        nonlocal done
        try:
            s = collect_repo(col, repo, cands[repo])
        except Exception as exc:  # keep going; the repository stays without a marker
            log(f"{repo}: FAILED {type(exc).__name__}: {str(exc)[:200]}")
            return
        with lock:
            done += 1
            log(
                f"[{done}/{len(repos)}] {repo}: {s['fetched']} fetched, "
                f"{s['missing']} missing, {s['errors']} errors "
                f"(budget {col.budget.remaining}, {time.time() - t0:.0f}s)"
            )

    with ThreadPoolExecutor(max_workers=P["workers"]) as ex:
        list(ex.map(work, repos))
    log("finished")


if __name__ == "__main__":
    main()
