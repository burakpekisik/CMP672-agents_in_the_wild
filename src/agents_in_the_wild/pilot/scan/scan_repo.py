"""T04: git-only scan of one repository's pull requests.

Usage (normally called by run_scan.py in a subprocess):
  python -m agents_in_the_wild.pilot.scan.scan_repo --rank R --owner O --name N --default-branch B

Writes data/pilot/raw/pr_scan/<owner>__<name>.jsonl (one PR per line), <…>.status.json and <…>.done,
and deletes the clone. See docs/tasks/pilot/T04_git_scan.md and the deviations listed in
reports/open_questions.md (Q6).

Commit range of PR n (leakage-safe), with H = head of PR n:
  own = rev-list --reverse --topo-order H --not BASE, OTHER_BRANCH_TIPS, SMALLER_PR_HEADS
  - BASE is the default-branch tip; if H is already reachable from it (merged with a merge commit), BASE is
    the first parent of the first-parent commit that brought H in (the target branch just before the merge).
  - Branch tips and smaller PR heads that contain H are not excluded (excluding them would remove H itself);
    this covers the PR's own branch (tip == H) and branches/PRs stacked on top of it.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import re
import shutil
import time
from dataclasses import asdict
from pathlib import Path

from agents_in_the_wild import config
from agents_in_the_wild.common.git import GitError, git, init_partial_bare, ls_remote
from agents_in_the_wild.heuristics import build_ci
from agents_in_the_wild.heuristics.agents import CommitInfo, default_markers
from agents_in_the_wild.pilot.scan.graph import CommitGraph

SCAN_DIR = config.PILOT_RAW / "pr_scan"
CLONE_DIR = config.PILOT_RAW / "clones"
REFSPEC_CHUNK = 200
MAX_PATHS_STORED = 5000
_PR_REF = re.compile(r"^refs/pull/(\d+)/(head|merge)$")
_SQUASH_RE = re.compile(r"\(#(\d+)\)\s*$")
_MERGE_RE = re.compile(r"^Merge pull request #(\d+)\b")
_SEP_REC, _SEP_FLD = "\x1e", "\x1f"


class Unreachable(GitError):
    """`git ls-remote` failed: repository deleted, made private or otherwise not readable."""


def repo_slug(owner: str, name: str) -> str:
    return f"{owner}__{name}"


def _parse_date(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s.strip())


# --- step 2: probe for the first relevant PR number ------------------------------------
def find_first_relevant(url: str, numbers: list[int], workdir: Path, log: list) -> tuple[int, int]:
    """Binary-search the PR numbers for the first head committed on/after PROBE_FROM; return
    (index of the first PR to fetch after the safety margin, index found by the search)."""
    probe_from = dt.datetime.fromisoformat(config.PROBE_FROM).replace(tzinfo=dt.UTC)
    probe_dir = workdir / "probe.git"
    init_partial_bare(probe_dir, url)
    cache: dict[int, dt.datetime] = {}

    def head_date(i: int) -> dt.datetime:
        n = numbers[i]
        if n not in cache:
            git(
                [
                    "fetch",
                    "-q",
                    "--no-tags",
                    "--depth=1",
                    "--filter=blob:none",
                    "origin",
                    f"refs/pull/{n}/head",
                ],
                cwd=probe_dir,
                timeout=600,
            )
            cache[n] = _parse_date(git(["log", "-1", "--format=%cI", "FETCH_HEAD"], cwd=probe_dir))
            log.append({"pr": n, "head_committer_date": cache[n].isoformat()})
        return cache[n]

    lo, hi = 0, len(numbers)  # first index with date >= probe_from, len(numbers) if none
    if head_date(len(numbers) - 1) < probe_from:
        lo = len(numbers)
    else:
        hi = len(numbers) - 1
        while lo < hi:
            mid = (lo + hi) // 2
            if head_date(mid) >= probe_from:
                hi = mid
            else:
                lo = mid + 1
    shutil.rmtree(probe_dir, ignore_errors=True)
    margin = max(20, math.ceil(0.05 * len(numbers)))
    return max(0, lo - margin), lo


# --- step 3: fetch -------------------------------------------------------------------------
def fetch(repo: Path, refspecs: list[str]) -> None:
    """Fetch refspecs; on failure split the chunk so that one vanished ref does not lose the others."""
    args = [
        "fetch",
        "-q",
        "--no-tags",
        "--filter=blob:none",
        f"--shallow-since={config.SHALLOW_SINCE}",
        "origin",
    ]
    try:
        git(args + refspecs, cwd=repo, timeout=3600)
    except GitError as exc:
        if "error processing shallow info" in str(exc):
            # none of these refs has a commit after SHALLOW_SINCE: fetch their tips only
            git(
                [a if not a.startswith("--shallow-since") else "--depth=1" for a in args] + refspecs,
                cwd=repo,
                timeout=3600,
            )
            return
        if len(refspecs) == 1:
            raise
        half = len(refspecs) // 2
        for part in (refspecs[:half], refspecs[half:]):
            try:
                fetch(repo, part)
            except GitError:
                if len(part) == 1:
                    continue  # a single ref that cannot be fetched is skipped (reported as missing)
                raise


# --- step 5: commit details ----------------------------------------------------------------
def commit_details(repo: Path, shas: list[str], shallow: set[str]) -> dict[str, dict]:
    if not shas:
        return {}
    fmt = _SEP_FLD.join(["%H", "%an", "%ae", "%aI", "%cn", "%ce", "%cI", "%P", "%B"]) + _SEP_REC
    out = git(
        ["log", "--no-walk=unsorted", "--stdin", f"--format={fmt}"], cwd=repo, input="\n".join(shas) + "\n"
    )
    info = {}
    first_parents = {}
    for rec in out.split(_SEP_REC):
        rec = rec.lstrip("\n")
        if not rec:
            continue
        f = rec.split(_SEP_FLD)
        sha = f[0]
        parents = f[7].split()
        if len(parents) > 1:
            first_parents[sha] = parents[0]
        info[sha] = {
            "sha": sha,
            "author_name": f[1],
            "author_email": f[2],
            "author_date": f[3],
            "committer_name": f[4],
            "committer_email": f[5],
            "committer_date": f[6],
            "parent_count": len(parents),
            "message": f[8],
            "shallow_boundary": sha in shallow,
        }
    # diff-tree --stdin accepts an explicit parent. Without one it skips merge commits.
    # Boundary commits have no parents locally.
    wanted = [s for s in shas if s not in shallow]
    paths: dict[str, list[str]] = {s: [] for s in shas}
    if wanted:
        revisions = [f"{sha} {first_parents[sha]}" if sha in first_parents else sha for sha in wanted]
        out = git(
            ["diff-tree", "--stdin", "-r", "--name-only", "--no-renames"],
            cwd=repo,
            input="\n".join(revisions) + "\n",
        )
        wanted_set, cur = set(wanted), None
        for line in out.splitlines():
            if line in wanted_set:
                cur = line
            elif cur and line:
                paths[cur].append(line)
    for sha in shas:
        if sha in info:
            info[sha]["paths"] = paths.get(sha, [])
    return info


def enrich_commit(c: dict) -> dict:
    markers = default_markers()
    ci = CommitInfo(
        c["author_name"], c["author_email"], c["committer_name"], c["committer_email"], c["message"]
    )
    lines = c["message"].splitlines()
    return {
        "sha": c["sha"],
        "author_name": c["author_name"],
        "author_email": c["author_email"],
        "author_date": c["author_date"],
        "committer_name": c["committer_name"],
        "committer_email": c["committer_email"],
        "committer_date": c["committer_date"],
        "subject": lines[0] if lines else "",
        "coauthors": [list(x) for x in ci.coauthors],
        "parent_count": c["parent_count"],
        "shallow_boundary": c["shallow_boundary"],
        "path_count": len(c["paths"]),
        "paths": c["paths"][:MAX_PATHS_STORED],
        "marker_hits": [asdict(h) for h in markers.commit_hits(ci)],
        "copilot_review_suggestion": markers.is_copilot_review_suggestion(ci),
    }


# --- main procedure ------------------------------------------------------------------------
def scan(owner: str, name: str, default_branch: str | None, workdir: Path) -> tuple[list[dict], dict]:
    url = f"https://github.com/{owner}/{name}"
    stats: dict = {}
    timing: dict = {}
    t = time.time()
    try:
        refs, head_target = ls_remote(url)
    except GitError as exc:
        raise Unreachable(str(exc)) from exc
    pr_heads = {
        int(m.group(1)): sha for r, sha in refs.items() if (m := _PR_REF.match(r)) and m.group(2) == "head"
    }
    merge_refs = {int(m.group(1)) for r in refs if (m := _PR_REF.match(r)) and m.group(2) == "merge"}
    heads = {r[len("refs/heads/") :]: sha for r, sha in refs.items() if r.startswith("refs/heads/")}
    remote_default = head_target[len("refs/heads/") :] if head_target else None
    default = remote_default or default_branch
    stats.update(
        pr_refs=len(pr_heads),
        merge_refs=len(merge_refs),
        branches=len(heads),
        default_branch=default,
        default_branch_metadata=default_branch,
    )
    if not pr_heads:
        stats.update(first_relevant_pr=None, probes=[], prs_in_scope=0)
        return [], stats
    if default not in heads:
        raise GitError(f"default branch {default!r} not found among {len(heads)} branches")

    timing["ls_remote"] = round(time.time() - t, 1)
    t = time.time()
    numbers = sorted(pr_heads)
    probes: list = []
    start_idx, found_idx = find_first_relevant(url, numbers, workdir, probes)
    stats.update(probes=probes, probe_found_pr=numbers[found_idx] if found_idx < len(numbers) else None)
    scope = numbers[start_idx:] if found_idx < len(numbers) else []
    stats.update(first_relevant_pr=scope[0] if scope else None)
    if not scope:
        stats.update(prs_in_scope=0)
        return [], stats

    timing["probe"] = round(time.time() - t, 1)
    t = time.time()
    repo = workdir / "repo.git"
    init_partial_bare(repo, url)
    fetch(repo, ["+refs/heads/*:refs/heads/*"])
    pr_specs = [f"+refs/pull/{n}/head:refs/pr/{n}" for n in scope]
    for i in range(0, len(pr_specs), REFSPEC_CHUNK):
        fetch(repo, pr_specs[i : i + REFSPEC_CHUNK])

    timing["fetch"] = round(time.time() - t, 1)
    local = dict(
        line.split(" ", 1)[::-1]
        for line in git(["for-each-ref", "--format=%(objectname) %(refname)"], cwd=repo).splitlines()
    )
    shallow_file = repo / "shallow"
    shallow = set(shallow_file.read_text().split()) if shallow_file.exists() else set()
    default_ref = f"refs/heads/{default}"
    default_tip = local[default_ref]
    fp = git(["rev-list", "--first-parent", default_tip], cwd=repo).split()
    subjects = git(["log", "--first-parent", "--format=%s", default_tip], cwd=repo).splitlines()
    squash_prs = {int(m.group(1)) for s in subjects if (m := _SQUASH_RE.search(s))}
    merge_prs = {int(m.group(1)) for s in subjects if (m := _MERGE_RE.match(s))}
    branch_tips = {r[len("refs/heads/") :]: sha for r, sha in local.items() if r.startswith("refs/heads/")}
    fetched_prs = sorted(int(r[len("refs/pr/") :]) for r in local if r.startswith("refs/pr/"))
    stats.update(
        missing_pr_refs=len(scope) - len(fetched_prs),
        shallow_boundaries=len(shallow),
        default_first_parent_commits=len(fp),
    )

    t = time.time()
    graph = CommitGraph.from_git(repo, local)
    entry = graph.first_parent_entry(fp)
    default_bit = graph.bit[default_ref]
    branch_bits = graph.mask_of(r for r in local if r.startswith("refs/heads/"))
    timing["graph"] = round(time.time() - t, 1)
    stats.update(graph_commits=len(graph.parents))

    t = time.time()
    prs, raw_ranges = [], {}
    smaller_pr_bits = 0  # heads of PRs with a smaller number, accumulated in ascending order
    for n in fetched_prs:
        h = local[f"refs/pr/{n}"]
        h_mask = graph.mask.get(h, 0)
        reachable = bool(h_mask & default_bit)
        base_kind, base_test = "default_tip", (lambda c, m=graph.mask: bool(m.get(c, 0) & default_bit))
        if reachable:
            k = entry[h]  # oldest first-parent commit of the default branch that contains H
            if fp[k] == h:
                base_kind, base_test = "on_mainline", None
            elif k + 1 < len(fp):
                base_kind = "merge_parent"
                base_test = lambda c, k=k: entry.get(c, -1) >= k + 1  # noqa: E731 - ancestors of fp[k + 1]
            else:
                base_kind, base_test = "merge_parent_unknown", None
        # exclude other branch tips and smaller PR heads, except those containing H (incl. tips equal to H)
        excl = (branch_bits | smaller_pr_bits) & ~h_mask
        if base_test is None:
            own: list[str] = []
        else:
            own = graph.walk(h, lambda c, bt=base_test, x=excl: bt(c) or bool(graph.mask.get(c, 0) & x))
        naive = 0 if reachable else len(graph.walk(h, lambda c: bool(graph.mask.get(c, 0) & default_bit)))
        smaller_pr_bits |= graph.bit[f"refs/pr/{n}"]
        own_branches = sorted(b for b, sha in branch_tips.items() if sha == h and b != default)
        raw_ranges[n] = own
        prs.append(
            {
                "number": n,
                "head_sha": h,
                "has_merge_ref": n in merge_refs,
                "own_branch": own_branches[0] if own_branches else None,
                "own_branches": own_branches,
                "range_base": base_kind,
                "commit_count": len(own),
                "naive_commit_count": naive,
                "empty_range": len(own) == 0,
                "merged_proxy": reachable or n in squash_prs or n in merge_prs,
                "merged_proxy_reason": "reachable"
                if reachable
                else "squash_subject"
                if n in squash_prs
                else "merge_subject"
                if n in merge_prs
                else None,
            }
        )
    timing["ranges"] = round(time.time() - t, 1)

    t = time.time()
    all_shas = list(dict.fromkeys(s for own in raw_ranges.values() for s in own))
    details = commit_details(repo, all_shas, shallow)
    commits = {s: enrich_commit(d) for s, d in details.items()}
    timing["details"] = round(time.time() - t, 1)
    for pr in prs:
        own = [commits[s] for s in raw_ranges[pr["number"]] if s in commits]
        union = sorted({p for c in own for p in details[c["sha"]]["paths"]})
        hits = [asdict(h) for p in union for h in build_ci.match_path(p)]
        pr.update(
            truncated=any(c["shallow_boundary"] for c in own),
            first_commit_author_date=own[0]["author_date"] if own else None,
            last_commit_author_date=own[-1]["author_date"] if own else None,
            changed_path_count=len(union),
            changed_paths=union[:MAX_PATHS_STORED],
            build_ci_hits=hits,
            commits=own,
        )
    stats.update(prs_in_scope=len(prs), timing=timing)
    return prs, stats


def run(rank: int, owner: str, name: str, default_branch: str | None) -> dict:
    slug = repo_slug(owner, name)
    SCAN_DIR.mkdir(parents=True, exist_ok=True)
    workdir = CLONE_DIR / slug
    shutil.rmtree(workdir, ignore_errors=True)
    workdir.mkdir(parents=True)
    t0 = time.time()
    status = {"rank": rank, "repo": f"{owner}/{name}", "status": "ok", "error": None}
    try:
        prs, stats = scan(owner, name, default_branch, workdir)
        status.update(stats)
        tmp = SCAN_DIR / f"{slug}.jsonl.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            for pr in prs:
                fh.write(json.dumps(pr, ensure_ascii=False) + "\n")
        tmp.replace(SCAN_DIR / f"{slug}.jsonl")
    except GitError as exc:
        status.update(status="unreachable" if isinstance(exc, Unreachable) else "error", error=str(exc)[:500])
    except Exception as exc:  # noqa: BLE001 - log and continue with the next repository
        status.update(status="error", error=f"{type(exc).__name__}: {exc}"[:500])
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    status["seconds"] = round(time.time() - t0, 1)
    status["scanned_at"] = dt.datetime.now(dt.UTC).isoformat(timespec="seconds")
    (SCAN_DIR / f"{slug}.status.json").write_text(json.dumps(status, indent=1), encoding="utf-8")
    (SCAN_DIR / f"{slug}.done").write_text(status["status"] + "\n", encoding="utf-8")
    return status


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rank", type=int, required=True)
    ap.add_argument("--owner", required=True)
    ap.add_argument("--name", required=True)
    ap.add_argument("--default-branch", default=None)
    a = ap.parse_args()
    st = run(a.rank, a.owner, a.name, a.default_branch)
    print(json.dumps({k: st.get(k) for k in ("rank", "repo", "status", "prs_in_scope", "seconds", "error")}))


if __name__ == "__main__":
    main()
