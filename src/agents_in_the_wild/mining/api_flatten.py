"""F4: flatten the raw GraphQL data into one row per PR with final labels and the Table II measures.

Usage: python -m agents_in_the_wild.mining.api_flatten (or: make mining-flatten; re-runnable while collecting)

Inputs:
- data/mining/raw/api/*.jsonl (api_collect)
- data/mining/processed/pr_classified.csv.gz (git labels and change category)
- data/mining/raw/pr_scan/*.jsonl (per-commit paths; matched by sha)

Outputs (data/mining/processed/):
- api_prs.csv.gz: one row per collected PR
- eligibility_api.csv: per repository, APR / HPR counts of the analysis set and the eligible flag
- git_vs_api_labels.csv: git label x API label (gt_half) with counts

Definitions chosen here (everything else follows docs/protocol.md and the paper, Section III-B):
- Author type: PR-level coding-agent marker (author account, head-ref prefix, label, Claude Code footer in
  the body) or commit-level markers on the first commit / more than half (ge_half: at least half) of the API
  commits, with the Copilot-reviewer rule of `classify.effective_hits`. Then review-assistant markers ->
  `review_assistant`; PR author is a bot (GraphQL `Bot` type or the bot list) -> `bot` (EC2); any other
  effective trace -> `mixed` (EC3); else `hpr`. GraphQL reports bot logins without the `[bot]` suffix, so it
  is appended for Bot authors.
- Commit lists: GitHub serves at most 250 commits per PR; `commits_capped` flags PRs with more (manual check).
  Merge commits (>= 2 parents) are left out of the first-commit / commit-share rule (as the git pilot's
  own range does).
- EC1: `isDraft` is true on a closed PR (draft at close time; later conversions to ready are not EC1).
- Closed only: state CLOSED or MERGED. Window: API `createdAt` (UTC date) within the study window.
- CI state of a commit (check runs + legacy status contexts of `statusCheckRollup`, latest run per
  (workflow or app, check name)): `fail` if any check run is failure|timed_out or any status context
  failure|error; `pass` if every check is completed with success|neutral|skipped (status: success);
  `unresolved` if no failure but some check is still running or ended
  cancelled|action_required|stale|startup_failure (GitHub check-run docs); `no_signal` when the commit has
  no checks. `ci_*_pass` is 1/0 for pass/fail and NA otherwise.
- Review anchor (decision 7, data/mining/processed/review_anchor.csv from `mining.ready_events`): the
  moment the PR was first offered for review. Created as a draft and later marked ready -> the first
  ReadyForReviewEvent (`anchor_basis=ready_for_review`); created as a draft and never marked ready ->
  no follow-up commits at all (`never_ready`); otherwise `createdAt` (`created`). The Copilot coding agent
  opens its PR as a draft and commits the work afterwards; anchoring at `createdAt` counted that work as
  follow-up. The creation-anchored values stay as `*_since_creation` columns for a sensitivity check.
- Follow-up commit: non-merge commit whose *author* date is later than the review anchor (author dates
  survive rebases; committer dates do not). The committer-date variant is kept as
  `followup_commits_by_commit_date`. Merge commits (>= 2 parents, decision 8;
  `common.merge_commits`, regex only as a fallback) are never counted as follow-ups, whatever else they edit.
  Agent-marked follow-up: the commit has an effective coding-agent marker;
  the rest is `other`. A PR without a row in review_anchor.csv gets NA for every follow-up-based measure.
- Lines changed after the anchor: sum of additions + deletions of the follow-up commits. Initial size: lines
  of the other non-merge commits (authored at or before the anchor; `initial_lines`) and the number of
  distinct paths they touch (`initial_files`, from the git scan, NA when a commit is not in the scan).
- Build/CI files changed during review: distinct build/CI paths (heuristics/build_ci.py) touched by
  follow-up commits (after the review anchor), from the git scan's per-commit paths; NA when a follow-up
  commit is not in the git data or its path list is capped.
- Dependency-only: every changed path (git scan, own range) is a dependency manifest (go.mod, go.sum,
  go.work, go.work.sum, pom.xml, gradle/libs.versions.toml) AND the title says
  bump|upgrade|update|pin|renovate|dependenc|deps. Both components are stored (`deps_files_only`,
  `deps_title`) for sensitivity checks.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import asdict
from pathlib import PurePosixPath

import pandas as pd

from agents_in_the_wild import config
from agents_in_the_wild.common.merge_commits import PARENTS_CSV, STATS, is_merge_commit, load_parent_counts
from agents_in_the_wild.heuristics.agents import (
    CODING_AGENT,
    REVIEW_ASSISTANT,
    STRONG,
    AgentMarkers,
    CommitInfo,
    MarkerHit,
    default_markers,
)
from agents_in_the_wild.heuristics.bots import BotDetector, default_bots
from agents_in_the_wild.heuristics.build_ci import match_path
from agents_in_the_wild.pilot.classify import _strong_tools, effective_hits, threshold_met

API_DIR = config.MINING_RAW / "api"
SCAN_DIR = config.MINING_RAW / "pr_scan"  # explicit: the stage switch would pick the pilot tree
OUT = config.MINING_PROCESSED
WIN_START = dt.date.fromisoformat(config.WINDOW_START)
WIN_END = dt.date.fromisoformat(config.WINDOW_END)

OK_CONCLUSIONS = {"SUCCESS", "NEUTRAL", "SKIPPED"}
FAIL_CONCLUSIONS = {"FAILURE", "TIMED_OUT"}
OK_STATUS, FAIL_STATUS = {"SUCCESS"}, {"FAILURE", "ERROR"}
DEPS_FILES = {"go.mod", "go.sum", "go.work", "go.work.sum", "pom.xml"}
DEPS_TITLE = re.compile(r"\b(bump|upgrade|update|pin|renovate)\b|\bdeps?\b|dependenc", re.IGNORECASE)
OTHER_FOOTERS = re.compile(
    r"Co-authored-by: Claude|cursor\.com/agents|chatgpt\.com/codex|devin\.ai|jules\.google|"
    r"Copilot coding agent|copilot-swe-agent",
    re.IGNORECASE,
)


def parse_time(value: str | None) -> dt.datetime | None:
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None


# --- identities ------------------------------------------------------------------------------------
def api_login(actor: dict | None) -> str:
    """Login as the REST API and the heuristics write it: Bot actors get the `[bot]` suffix."""
    if not actor or not actor.get("login"):
        return ""
    login = actor["login"]
    if actor.get("__typename") == "Bot" and not login.lower().endswith("[bot]"):
        login += "[bot]"
    return login


# --- commits -----------------------------------------------------------------------------------------
def commit_record(node: dict, markers: AgentMarkers, parent_counts: dict[str, int] | None = None) -> dict:
    """API commit in the shape of a scan commit record (so classify.effective_hits applies unchanged).

    `is_merge`: >= 2 parents (`common.merge_commits.is_merge_commit`; `parent_counts` maps oid -> count)."""
    c = node["commit"]
    a, k = c.get("author") or {}, c.get("committer") or {}
    msg = c.get("message") or ""
    info = CommitInfo(
        a.get("name") or "", a.get("email") or "", k.get("name") or "", k.get("email") or "", msg
    )
    hits = markers.commit_hits(info)
    for who, role in ((a, "author"), (k, "committer")):  # account behind the commit identity (API login)
        login = ((who.get("user") or {}).get("login")) or ""
        acc = markers.account_for_login(login)
        if acc:
            hits.append(MarkerHit(acc.tool, acc.tool_kind, STRONG, f"{role}_login", f"account:{acc.login}"))
    return {
        "sha": c["oid"],
        "subject": c.get("messageHeadline") or (msg.splitlines()[0] if msg else ""),
        "author_date": c.get("authoredDate"),
        "committer_date": c.get("committedDate"),
        "additions": c.get("additions") or 0,
        "deletions": c.get("deletions") or 0,
        "parent_count": (parent_counts or {}).get(c["oid"]),
        "is_merge": is_merge_commit((parent_counts or {}).get(c["oid"]), c.get("messageHeadline")),
        "marker_hits": [asdict(h) for h in dict.fromkeys(hits)],
        "copilot_review_suggestion": markers.is_copilot_review_suggestion(info),
    }


# --- author type -------------------------------------------------------------------------------------
def pr_level_hits(pr: dict, markers: AgentMarkers) -> list[tuple[str, MarkerHit]]:
    """PR-level agent markers as (basis, hit): author account, head-ref prefix, label, Claude Code footer."""
    out: list[tuple[str, MarkerHit]] = []
    acc = markers.account_for_login(api_login(pr.get("author")))
    if acc:
        out.append(("pr_author", MarkerHit(acc.tool, acc.tool_kind, STRONG, "author_login", acc.login)))
    out += [("pr_branch", h) for h in markers.branch_hits(pr.get("headRefName"))]
    for lab in (pr.get("labels") or {}).get("nodes") or []:
        out += [("pr_label", h) for h in markers.label_hits(lab["name"])]
    if markers.claude_footer.search(pr.get("body") or ""):
        out.append(
            (
                "pr_footer",
                MarkerHit("claude_code", CODING_AGENT, STRONG, "body", markers.claude_footer.pattern),
            )
        )
    return out


def label_pr(pr: dict, commits: list[dict], threshold: str, markers: AgentMarkers, bots: BotDetector) -> dict:
    """Final author type of one PR (see module docstring)."""
    pr_hits = pr_level_hits(pr, markers)
    # merge commits (main merged into the branch) are not part of the author's own work: the git pilot's own
    # range leaves them out of the first-commit / commit-share rule as well
    commits = [c for c in commits if not c["is_merge"]] or commits
    coding_pr = [(b, h) for b, h in pr_hits if h.tool_kind == CODING_AGENT]
    review_pr = [(b, h) for b, h in pr_hits if h.tool_kind == REVIEW_ASSISTANT]
    n = len(commits)
    coding = [bool(_strong_tools(c, CODING_AGENT)) for c in commits]
    review = [bool(_strong_tools(c, REVIEW_ASSISTANT)) for c in commits]

    def tools(kind, pairs):
        uniq = list(
            dict.fromkeys([h.tool for _, h in pairs] + [t for c in commits for t in _strong_tools(c, kind)])
        )
        return ("multiple" if len(uniq) > 1 else uniq[0] if uniq else None), "|".join(uniq)

    base = {"marked_commits": sum(coding), "api_commit_count": n}
    if coding_pr or (n and coding[0]) or threshold_met(sum(coding), n, threshold):
        basis = coding_pr[0][0] if coding_pr else "first_commit" if coding[0] else "commit_share"
        tool, all_tools = tools(CODING_AGENT, coding_pr)
        return {**base, "label": "apr", "apr_basis": basis, "agent_tool": tool, "agent_tools": all_tools}
    if review_pr or (n and review[0]) or threshold_met(sum(review), n, threshold):
        tool, all_tools = tools(REVIEW_ASSISTANT, review_pr)
        return {**base, "label": "review_assistant", "agent_tool": tool, "agent_tools": all_tools}
    author = pr.get("author") or {}
    if author.get("__typename") == "Bot" or bots.is_bot(login=api_login(author)):
        return {**base, "label": "bot"}
    if any(effective_hits(c) for c in commits) or any(c["copilot_review_suggestion"] for c in commits):
        return {**base, "label": "mixed"}
    return {**base, "label": "hpr"}


# --- CI ----------------------------------------------------------------------------------------------
def ci_state(rollup: dict | None) -> dict:
    """CI state of one commit from its `statusCheckRollup` (see module docstring for the rules)."""
    empty = {"state": "no_signal", "checks": 0, "failed_runs": 0, "failed_status": 0, "required_failed": 0}
    empty |= {"succeeded": 0, "neutral": 0, "skipped": 0}
    if not rollup:
        return empty
    latest: dict[tuple, dict] = {}
    statuses = []
    for node in rollup["contexts"]["nodes"]:
        if node.get("__typename") == "CheckRun":
            suite = node.get("checkSuite") or {}
            run = suite.get("workflowRun") or {}
            key = (
                (run.get("workflow") or {}).get("name") or (suite.get("app") or {}).get("slug"),
                node["name"],
            )
            rank = (node.get("startedAt") or "", node.get("databaseId") or 0)
            if key not in latest or rank > latest[key][0]:
                latest[key] = (rank, node)
        else:
            statuses.append(node)
    runs = [n for _, n in latest.values()]
    if not runs and not statuses:
        return empty
    failed_runs = [r for r in runs if r["status"] == "COMPLETED" and r["conclusion"] in FAIL_CONCLUSIONS]
    failed_status = [s for s in statuses if s["state"] in FAIL_STATUS]
    all_ok = all(r["status"] == "COMPLETED" and r["conclusion"] in OK_CONCLUSIONS for r in runs) and all(
        s["state"] in OK_STATUS for s in statuses
    )
    state = "fail" if failed_runs or failed_status else "pass" if all_ok else "unresolved"
    required_failed = sum(bool(x.get("isRequired")) for x in failed_runs + failed_status)
    return {
        "state": state,
        "checks": len(runs) + len(statuses),
        "failed_runs": len(failed_runs),
        "failed_status": len(failed_status),
        "required_failed": required_failed,
        "succeeded": sum(r["conclusion"] == "SUCCESS" for r in runs)
        + sum(s["state"] in OK_STATUS for s in statuses),
        "neutral": sum(r["conclusion"] == "NEUTRAL" for r in runs),
        "skipped": sum(r["conclusion"] == "SKIPPED" for r in runs),
    }


def rollup_of(pr: dict, key: str) -> dict | None:
    nodes = pr[key]["nodes"]
    return nodes[0]["commit"]["statusCheckRollup"] if nodes else None


# --- git scan data -------------------------------------------------------------------------------------
def load_scan(repo: str, numbers: set[int]) -> dict[int, dict]:
    """sha -> paths per PR and the PR's changed paths, from the git scan (empty when the file is missing)."""
    path = SCAN_DIR / f"{repo.replace('/', '__')}.jsonl"
    out: dict[int, dict] = {}
    if not path.exists():
        return out
    for line in path.open(encoding="utf-8"):
        rec = json.loads(line)
        if rec["number"] in numbers:
            out[rec["number"]] = {
                "changed_paths": rec.get("changed_paths"),
                "changed_path_count": rec.get("changed_path_count"),
                "commits": {
                    c["sha"]: {
                        "paths": c.get("paths") or [],
                        "capped": (c.get("path_count") or 0) > len(c.get("paths") or []),
                    }
                    for c in rec["commits"]
                },
            }
    return out


def is_deps_path(path: str) -> bool:
    p = PurePosixPath(path)
    return p.name in DEPS_FILES or p.parts[-2:] == ("gradle", "libs.versions.toml")


def dependency_flags(title: str, scan: dict | None) -> dict:
    paths = (scan or {}).get("changed_paths")
    complete = (
        scan is not None and paths is not None and len(paths) >= ((scan or {}).get("changed_path_count") or 0)
    )
    files_only = bool(paths) and complete and all(is_deps_path(p) for p in paths)
    title_hit = bool(DEPS_TITLE.search(title or ""))
    return {
        "deps_files_only": files_only if complete else None,
        "deps_title": title_hit,
        "dependency_only": (files_only and title_hit) if complete else None,
    }


# --- follow-up split -----------------------------------------------------------------------------------
NEVER = dt.datetime.max.replace(tzinfo=dt.UTC)  # anchor of a draft that was never marked ready
MEASURES = (
    "followup_commits",
    "followup_commits_agent",
    "followup_commits_other",
    "followup_commits_by_commit_date",
    "lines_changed_after",
    "initial_lines",
    "initial_files",
    "buildci_files_changed_review",
    "buildci_changed_review",
)
CREATED_ANCHOR = {"anchor_basis": "created"}  # default: anchor at createdAt (no review_anchor.csv row needed)


def split_time(anchor: dict | None, created: dt.datetime | None) -> dt.datetime | None:
    """Time after which a commit is a follow-up; None when unknown (PR without an anchor row)."""
    if anchor is None:
        return None
    basis = anchor["anchor_basis"]
    if basis == "never_ready":
        return NEVER
    if basis == "ready_for_review":
        return parse_time(anchor["anchor_at"])
    return created


def revision_measures(
    real: list[dict], scan_commits: dict, has_scan: bool, anchor: dt.datetime | None, suffix: str
) -> dict:
    """Follow-up measures for the split at `anchor` (author date strictly after = follow-up)."""
    if anchor is None:
        return {m + suffix: None for m in MEASURES}
    after = [c for c in real if (a := parse_time(c["author_date"])) and a > anchor]
    after_by_commit = [c for c in real if (a := parse_time(c["committer_date"])) and a > anchor]
    after_shas = {c["sha"] for c in after}
    marked = [c for c in after if _strong_tools(c, CODING_AGENT)]
    initial = [c for c in real if c["sha"] not in after_shas]
    out = {
        "followup_commits": len(after),
        "followup_commits_agent": len(marked),
        "followup_commits_other": len(after) - len(marked),
        "followup_commits_by_commit_date": len(after_by_commit),
        "lines_changed_after": sum(c["additions"] + c["deletions"] for c in after),
        "initial_lines": sum(c["additions"] + c["deletions"] for c in initial),
    }

    def known(cs: list[dict]) -> bool:
        return has_scan and all(c["sha"] in scan_commits and not scan_commits[c["sha"]]["capped"] for c in cs)

    if known(after):
        touched = {p for c in after for p in scan_commits[c["sha"]]["paths"]}
        out["buildci_files_changed_review"] = len({p for p in touched if match_path(p)})
        out["buildci_changed_review"] = out["buildci_files_changed_review"] > 0
    else:
        out["buildci_files_changed_review"], out["buildci_changed_review"] = None, None
    out["initial_files"] = (
        len({p for c in initial for p in scan_commits[c["sha"]]["paths"]}) if known(initial) else None
    )
    return {m + suffix: out[m] for m in MEASURES}


# --- one PR --------------------------------------------------------------------------------------------
def flatten_pr(
    repo: str,
    rec: dict,
    git_row: dict | None,
    scan: dict | None,
    markers=None,
    bots=None,
    anchor: dict | None = CREATED_ANCHOR,
    parent_counts: dict[str, int] | None = None,
) -> dict:
    markers, bots = markers or default_markers(), bots or default_bots()
    pr, flags = rec["pr"], rec["flags"]
    commits = [commit_record(n, markers, parent_counts) for n in pr["commits"]["nodes"]]
    created, _closed, merged_at = (
        parse_time(pr["createdAt"]),
        parse_time(pr["closedAt"]),
        parse_time(pr["mergedAt"]),
    )
    state = pr["state"]
    row: dict = {
        "repo": repo,
        "number": pr["number"],
        "pr_url": f"https://github.com/{repo}/pull/{pr['number']}",
        "state": state,
        "is_draft": pr["isDraft"],
        "created_at": pr["createdAt"],
        "closed_at": pr["closedAt"],
        "merged_at": pr["mergedAt"],
        "merged": bool(pr["merged"]),
        "merged_by": (pr.get("mergedBy") or {}).get("login"),
        "author_login": (pr.get("author") or {}).get("login"),
        "author_type": (pr.get("author") or {}).get("__typename"),
        "author_association": pr["authorAssociation"],
        "base_ref": pr["baseRefName"],
        "head_ref": pr["headRefName"],
        "head_repo": (pr.get("headRepository") or {}).get("nameWithOwner"),
        "labels": "|".join(n["name"] for n in pr["labels"]["nodes"]),
        "title": pr["title"],
        "body_agent_footer_other": bool(OTHER_FOOTERS.search(pr.get("body") or "")),
        "additions": pr["additions"],
        "deletions": pr["deletions"],
        "changed_files": pr["changedFiles"],
        "commit_total": pr["commits"]["totalCount"],
        "review_count": pr["reviews"]["totalCount"],
        "review_threads": pr["reviewThreads"]["totalCount"],
        "review_comments": sum(t["comments"]["totalCount"] for t in pr["reviewThreads"]["nodes"]),
        "issue_comments": pr["comments"]["totalCount"],
        "commits_capped": pr["commits"]["totalCount"] > len(pr["commits"]["nodes"]),  # GraphQL lists <= 250
        "any_truncated": any(flags.values()),
    }
    # exclusion criteria and window
    closed_only = state in ("CLOSED", "MERGED")
    created_day = created.date() if created else None
    row["in_window_api"] = bool(created_day and WIN_START <= created_day <= WIN_END)
    row["ec1_draft_closed"] = bool(closed_only and pr["isDraft"])
    row["time_to_merge_h"] = (
        (merged_at - created).total_seconds() / 3600 if pr["merged"] and merged_at else None
    )
    # labels under both thresholds
    for th in config.APR_COMMIT_THRESHOLDS:
        res = label_pr(pr, commits, th, markers, bots)
        if th == config.APR_COMMIT_THRESHOLD:
            row.update(res)
            row["label"] = res["label"]
        row[f"label_{th}"] = res["label"]
    row["ec2_bot"] = row["label"] == "bot"
    row["ec3_mixed"] = row["label"] == "mixed"
    row["excluded_by"] = (
        "open"
        if not closed_only
        else "outside_window"
        if not row["in_window_api"]
        else "EC1"
        if row["ec1_draft_closed"]
        else "EC2"
        if row["ec2_bot"]
        else "EC3"
        if row["ec3_mixed"]
        else "review_assistant"
        if row["label"] == "review_assistant"
        else None
    )
    row["analysis_group"] = row["label"] if row["excluded_by"] is None else None
    # git-side context
    if git_row:
        row.update(
            git_label=git_row["label"],
            git_label_ge_half=git_row.get("label_ge_half"),
            change_category=git_row["change_category"],
            git_agent_tool=git_row.get("agent_tool"),
        )
    # CI
    for key, tag in (("firstCommit", "first"), ("lastCommit", "last")):
        st = ci_state(rollup_of(pr, key))
        row[f"ci_{tag}_state"] = st["state"]
        row[f"ci_{tag}_pass"] = {"pass": 1, "fail": 0}.get(st["state"])
        row[f"ci_{tag}_checks"] = st["checks"]
        row[f"ci_{tag}_failed_runs"] = st["failed_runs"]
        row[f"ci_{tag}_failed_status"] = st["failed_status"]
        row[f"ci_{tag}_required_failed"] = st["required_failed"]
    row["failed_check_runs_last"] = row["ci_last_failed_runs"]
    # revision effort: anchored at the review anchor (decision 7) and, as a sensitivity check, at creation
    real = [c for c in commits if not c["is_merge"]]
    scan_commits = (scan or {}).get("commits", {})
    row.update(anchor_basis=(anchor or {}).get("anchor_basis"))
    row.update(revision_measures(real, scan_commits, scan is not None, split_time(anchor, created), ""))
    row.update(revision_measures(real, scan_commits, scan is not None, created, "_since_creation"))
    row.update(dependency_flags(pr["title"], scan))
    return row


def load_anchors() -> dict[tuple[str, int], dict]:
    path = OUT / "review_anchor.csv"
    if not path.exists():
        raise SystemExit(f"{path} is missing: run `make mining-ready` first")
    df = pd.read_csv(path, dtype={"anchor_at": str, "anchor_basis": str})
    return {
        (r.repo, int(r.number)): {"anchor_at": r.anchor_at, "anchor_basis": r.anchor_basis}
        for r in df.itertuples()
    }


# --- all repositories -----------------------------------------------------------------------------------
def flatten_all() -> pd.DataFrame:
    git = pd.read_csv(config.MINING_PROCESSED / "pr_classified.csv.gz", low_memory=False)
    git = git[git["in_scope"]]
    markers, bots = default_markers(), default_bots()
    anchors = load_anchors()
    parent_counts = load_parent_counts()
    if not parent_counts:
        raise SystemExit(f"{PARENTS_CSV} is missing: run `make mining-parents` first")
    rows = []
    missing = 0
    for f in sorted(API_DIR.glob("*.jsonl")):
        repo = f.stem.replace("__", "/", 1)
        recs = [json.loads(line) for line in f.open(encoding="utf-8") if line.strip()]
        recs = [r for r in recs if "pr" in r]
        if not recs:
            continue
        numbers = {r["number"] for r in recs}
        scan = load_scan(repo, numbers)
        g = git[git["repo"] == repo].set_index("number")
        for r in recs:
            gr = g.loc[r["number"]].to_dict() if r["number"] in g.index else None
            anchor = anchors.get((repo, r["number"]))
            missing += anchor is None
            rows.append(flatten_pr(repo, r, gr, scan.get(r["number"]), markers, bots, anchor, parent_counts))
    print(f"PRs without a review_anchor.csv row (NA follow-up measures): {missing}")
    print(f"merge decisions: {dict(STATS)} (fallback_regex = commits without a parent count)")
    return pd.DataFrame(rows)


def eligibility(df: pd.DataFrame) -> pd.DataFrame:
    grp = df[df["analysis_group"].notna()].groupby(["repo", "analysis_group"]).size().unstack(fill_value=0)
    out = grp.reindex(columns=["apr", "hpr"], fill_value=0).reset_index()
    out["eligible_api"] = (out["apr"] >= config.MIN_APR) & (out["hpr"] >= config.MIN_HPR)
    return out.rename(columns={"apr": "apr_api", "hpr": "hpr_api"})


def agreement(df: pd.DataFrame) -> pd.DataFrame:
    d = df[df["git_label"].notna()]
    return (
        d.groupby(["git_label", "label"])
        .size()
        .rename("prs")
        .reset_index()
        .rename(columns={"label": "api_label"})
    )


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    df = flatten_all()
    df.to_csv(OUT / "api_prs.csv.gz", index=False, compression={"method": "gzip", "mtime": 0})
    el = eligibility(df)
    el.to_csv(OUT / "eligibility_api.csv", index=False)
    ag = agreement(df)
    ag.to_csv(OUT / "git_vs_api_labels.csv", index=False)
    print(f"PRs flattened: {len(df)} in {df['repo'].nunique()} repositories")
    print(df["label"].value_counts().to_string())
    print("excluded_by:", df["excluded_by"].fillna("kept").value_counts().to_dict())
    print(f"eligible repos after API labels: {int(el['eligible_api'].sum())} of {len(el)}")
    n_same = int(ag.loc[ag["git_label"] == ag["api_label"], "prs"].sum())
    print(f"git == API label: {n_same} of {int(ag['prs'].sum())}")


if __name__ == "__main__":
    main()
