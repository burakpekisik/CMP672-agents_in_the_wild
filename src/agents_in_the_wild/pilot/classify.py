"""T05: classify scanned PRs (APR / HPR / mixed / bot / review assistant) and aggregate per repository.

Usage: python -m agents_in_the_wild.pilot.classify   (or: make pilot-classify)

Outputs (data/pilot/processed/)
  pr_classified.csv.gz   one row per scanned PR (gzip), with the scope filter that removed it and labels
  repo_summary.csv       per repository label counts (all, build-only, ci-only) and eligibility
  eligibility_curve.csv  repos_inspected, eligible_so_far in rank order (scan status ok only)
  apr_by_agent.csv       APR counts per agent tool under both commit thresholds
  filter_counts.csv      PRs removed by each scope filter, in order
"""

from __future__ import annotations

import datetime as dt
import json
from dataclasses import asdict

import pandas as pd

from agents_in_the_wild import config
from agents_in_the_wild.heuristics.agents import CODING_AGENT, REVIEW_ASSISTANT, STRONG, WEAK, default_markers
from agents_in_the_wild.heuristics.bots import default_bots
from agents_in_the_wild.pilot.scan.scan_repo import SCAN_DIR, repo_slug

LABELS = ["apr", "hpr", "mixed", "bot", "review_assistant"]
FILTERS = ["empty_range", "has_merge_ref", "outside_window", "not_build_ci"]
WIN_START = dt.date.fromisoformat(config.WINDOW_START)
WIN_END = dt.date.fromisoformat(config.WINDOW_END)


def utc_date(iso: str | None) -> dt.date | None:
    if not iso:
        return None
    return dt.datetime.fromisoformat(iso).astimezone(dt.UTC).date()


def scope_filter(pr: dict) -> str | None:
    if pr["empty_range"]:
        return "empty_range"
    if pr["has_merge_ref"]:
        return "has_merge_ref"
    d = utc_date(pr["first_commit_author_date"])
    if d is None or not (WIN_START <= d <= WIN_END):
        return "outside_window"
    if not pr["build_ci_hits"]:  # go.sum never produces a hit
        return "not_build_ci"
    return None


def threshold_met(marked: int, total: int, threshold: str) -> bool:
    if total == 0:
        return False
    if threshold == "gt_half":
        return 2 * marked > total
    if threshold == "ge_half":
        return 2 * marked >= total
    raise ValueError(threshold)


COPILOT_TOOLS = ("copilot", "copilot_review")


def effective_hits(commit: dict) -> list[dict]:
    """Strong hits that count for classification.

    In an accepted Copilot review suggestion only the Copilot co-author trailers are ignored; markers of other
    agents and agent author/committer identities in the same commit still count (open question Q7). Squash,
    backport and cherry-pick commits often carry the reviewer trailer next to another agent's trailer.
    """
    hits = [h for h in commit["marker_hits"] if h["level"] == STRONG]
    if commit["copilot_review_suggestion"]:
        applied = commit.get("subject", "").lower().startswith("apply suggestion")

        def suggestion_trailer(
            h,
        ):  # the reviewer identity always; other Copilot trailers only in "Apply suggestion"
            return h["field"].startswith("coauthor") and (
                h["tool"] == "copilot_review" or (applied and h["tool"] in COPILOT_TOOLS)
            )

        hits = [h for h in hits if not suggestion_trailer(h)]
    return hits


def _strong_tools(commit: dict, kind: str) -> list[str]:
    return [h["tool"] for h in effective_hits(commit) if h["tool_kind"] == kind]


def author_type(pr: dict, threshold: str) -> dict:
    """Label one in-scope PR under one commit threshold (T05 step 2)."""
    markers, bots = default_markers(), default_bots()
    commits = pr["commits"]
    branch_hits = markers.branch_hits(pr.get("own_branch"))
    coding_branch = [h for h in branch_hits if h.tool_kind == CODING_AGENT]
    review_branch = [h for h in branch_hits if h.tool_kind == REVIEW_ASSISTANT]

    def marked(kind):  # commits with an effective strong marker of this kind (see effective_hits)
        return [bool(_strong_tools(c, kind)) for c in commits]

    coding, review = marked(CODING_AGENT), marked(REVIEW_ASSISTANT)
    coding_tools = [t for c in commits for t in _strong_tools(c, CODING_AGENT)]
    out = {
        "marked_commits": sum(coding),
        "suggestion_commits": sum(c["copilot_review_suggestion"] for c in commits),
    }

    def tools_summary(tools):
        uniq = list(dict.fromkeys(tools))
        return ("multiple" if len(uniq) > 1 else uniq[0] if uniq else None), "|".join(uniq)

    if coding_branch or (coding and coding[0]) or threshold_met(sum(coding), len(commits), threshold):
        basis = "branch" if coding_branch else "first_commit" if coding[0] else "commit_share"
        tool, tools = tools_summary([h.tool for h in coding_branch] + coding_tools)
        return {**out, "label": "apr", "apr_basis": basis, "agent_tool": tool, "agent_tools": tools}
    if review_branch or (review and review[0]) or threshold_met(sum(review), len(commits), threshold):
        tool, tools = tools_summary(
            [h.tool for h in review_branch] + [t for c in commits for t in _strong_tools(c, REVIEW_ASSISTANT)]
        )
        return {**out, "label": "review_assistant", "agent_tool": tool, "agent_tools": tools}
    first = commits[0]
    if bots.is_bot(first["author_name"], first["author_email"]):
        return {**out, "label": "bot"}
    any_effective = any(effective_hits(c) for c in commits)
    if any_effective or out["suggestion_commits"]:
        # copilot_review_suggestion: the only agent traces are Copilot trailers on accepted suggestions
        subtype = "other" if any_effective else "copilot_review_suggestion"
        return {**out, "label": "mixed", "mixed_subtype": subtype}
    weak = sorted({h["tool"] for c in commits for h in c["marker_hits"] if h["level"] == WEAK})
    return {**out, "label": "hpr", "weak_marker": bool(weak), "weak_tools": "|".join(weak)}


def change_category(pr: dict) -> tuple[str | None, bool, str]:
    hits = pr["build_ci_hits"]
    cats = {h["category"] for h in hits}
    cat = "both" if len(cats) == 2 else (cats.pop() if cats else None)
    extension_only = bool(hits) and all(h["extension"] for h in hits)
    return cat, extension_only, "|".join(sorted({h["pattern"] for h in hits}))


def refresh_markers(pr: dict) -> dict:
    """Recompute identity markers and the suggestion flag with the current account list (no re-scan)."""
    markers = default_markers()
    for c in pr["commits"]:
        c["marker_hits"] = [asdict(h) for h in markers.hits_from_record(c)]
        c["copilot_review_suggestion"] = markers.suggestion_from_record(c)
    return pr


def classify_pr(rank: int, repo: str, pr: dict) -> dict:
    refresh_markers(pr)
    row = {
        "rank": rank,
        "repo": repo,
        "number": pr["number"],
        "pr_url": f"https://github.com/{repo}/pull/{pr['number']}",
        "head_sha": pr["head_sha"],
        "own_branch": pr["own_branch"],
        "range_base": pr["range_base"],
        "commit_count": pr["commit_count"],
        "naive_commit_count": pr["naive_commit_count"],
        "empty_range": pr["empty_range"],
        "truncated": pr.get("truncated", False),
        "has_merge_ref": pr["has_merge_ref"],
        "merged_proxy": pr["merged_proxy"],
        "merged_proxy_reason": pr["merged_proxy_reason"],
        "first_commit_author_date": pr["first_commit_author_date"],
        "removed_by": scope_filter(pr),
    }
    row["in_scope"] = row["removed_by"] is None
    if not row["in_scope"]:
        return row
    cat, ext_only, patterns = change_category(pr)
    row.update(change_category=cat, extension_only=ext_only, build_ci_patterns=patterns)
    main = author_type(pr, config.APR_COMMIT_THRESHOLD)
    row.update(
        {
            k: main.get(k)
            for k in (
                "label",
                "apr_basis",
                "agent_tool",
                "agent_tools",
                "marked_commits",
                "suggestion_commits",
                "mixed_subtype",
                "weak_marker",
                "weak_tools",
            )
        }
    )
    for th in config.APR_COMMIT_THRESHOLDS:
        res = main if th == config.APR_COMMIT_THRESHOLD else author_type(pr, th)
        row[f"label_{th}"] = res["label"]
        row[f"agent_tool_{th}"] = res.get("agent_tool")
    row["first_author_is_bot"] = default_bots().is_bot(
        pr["commits"][0]["author_name"], pr["commits"][0]["author_email"]
    )
    return row


def load_scans() -> tuple[pd.DataFrame, list[dict]]:
    order = pd.read_csv(config.PILOT_PROCESSED / "pilot_order.csv")  # order shared by all stages
    log = pd.read_csv(config.STAGE_RAW / "scan_log.csv")
    # repositories attempted so far (scan_log has one row per attempted repository)
    order = order[order["rank"] <= config.SCAN_RANK_MAX]
    order = order.merge(log[["rank", "status"]], on="rank", how="inner")
    rows = []
    for r in order[order["status"] == "ok"].itertuples():
        f = SCAN_DIR / f"{repo_slug(r.owner, r.name)}.jsonl"
        for line in f.open(encoding="utf-8"):
            rows.append(classify_pr(r.rank, f"{r.owner}/{r.name}", json.loads(line)))
    return order, rows


def repo_summary(order: pd.DataFrame, prs: pd.DataFrame) -> pd.DataFrame:
    ok = order[order["status"] == "ok"][["rank", "owner", "name", "primary_language"]].copy()
    ok["repo"] = ok["owner"] + "/" + ok["name"]
    ins = prs[prs["in_scope"]]

    def counts(df, suffix=""):
        c = df.groupby(["repo", "label"]).size().unstack(fill_value=0).reindex(columns=LABELS, fill_value=0)
        return c.add_suffix(suffix)

    out = ok.set_index("repo")
    for df, suf in (
        (ins, ""),
        (ins[ins["change_category"] == "build"], "_build_only"),
        (ins[ins["change_category"] == "ci"], "_ci_only"),
    ):
        out = out.join(counts(df, suf), how="left")
    out = out.fillna(0)
    for suf in ("", "_build_only", "_ci_only"):
        for lbl in LABELS:
            out[f"{lbl}{suf}"] = out.get(f"{lbl}{suf}", 0).astype(int)
        out[f"eligible{suf}"] = (out[f"apr{suf}"] >= config.MIN_APR) & (out[f"hpr{suf}"] >= config.MIN_HPR)
    alt = [t for t in config.APR_COMMIT_THRESHOLDS if t != config.APR_COMMIT_THRESHOLD][0]
    alt_counts = ins.groupby("repo")[f"label_{alt}"].value_counts().unstack(fill_value=0)
    out[f"apr_{alt}"] = alt_counts.get("apr", pd.Series(dtype=int)).reindex(out.index).fillna(0).astype(int)
    out[f"hpr_{alt}"] = alt_counts.get("hpr", pd.Series(dtype=int)).reindex(out.index).fillna(0).astype(int)
    out[f"eligible_{alt}"] = (out[f"apr_{alt}"] >= config.MIN_APR) & (out[f"hpr_{alt}"] >= config.MIN_HPR)
    return out.reset_index().sort_values("rank")


def main() -> None:
    order, rows = load_scans()
    prs = pd.DataFrame(rows)
    out_dir = config.STAGE_PROCESSED
    prs.to_csv(out_dir / "pr_classified.csv.gz", index=False, compression={"method": "gzip", "mtime": 0})

    # filter counts
    remaining, fc = len(prs), []
    for f in FILTERS:
        n = int((prs["removed_by"] == f).sum())
        remaining -= n
        fc.append({"filter": f, "removed": n, "remaining": remaining})
    pd.DataFrame([{"filter": "scanned_prs", "removed": 0, "remaining": len(prs)}, *fc]).to_csv(
        out_dir / "filter_counts.csv", index=False
    )

    ins = prs[prs["in_scope"]]
    assert ins["label"].isin(LABELS).all() and ins["label"].notna().all(), "every in-scope PR needs one label"

    summ = repo_summary(order, prs)
    summ.to_csv(out_dir / "repo_summary.csv", index=False)
    curve = pd.DataFrame(
        {
            "rank": summ["rank"],
            "repos_inspected": range(1, len(summ) + 1),
            "eligible_so_far": summ["eligible"].cumsum().astype(int),
        }
    )
    curve.to_csv(out_dir / "eligibility_curve.csv", index=False)

    by_agent = []
    for th in config.APR_COMMIT_THRESHOLDS:
        a = ins[ins[f"label_{th}"] == "apr"]
        for tool, n in a[f"agent_tool_{th}"].fillna("unknown").value_counts().items():
            by_agent.append({"threshold": th, "agent_tool": tool, "apr": int(n)})
    pd.DataFrame(by_agent).to_csv(out_dir / "apr_by_agent.csv", index=False)

    status = order["status"].value_counts().to_dict()
    lab = ins["label"].value_counts().to_dict()
    alt = [t for t in config.APR_COMMIT_THRESHOLDS if t != config.APR_COMMIT_THRESHOLD][0]
    n_ok = status.get("ok", 0)
    n_sugg = int((ins["mixed_subtype"] == "copilot_review_suggestion").sum())
    print(
        f"repos inspected: {len(order)} (ok {n_ok}, failed {len(order) - n_ok}: "
        f"{ {k: v for k, v in status.items() if k != 'ok'} })"
    )
    print(
        f"PRs scanned {len(prs)}, in scope {len(ins)}; filters: "
        + ", ".join(f"{x['filter']}={x['removed']}" for x in fc)
    )
    for lbl in LABELS:
        print(f"  {lbl:17} {lab.get(lbl, 0)}")
    print(f"  mixed (copilot_review_suggestion) {n_sugg}")
    print(f"  APR under {alt}: {int((ins[f'label_{alt}'] == 'apr').sum())}")
    print(
        f"eligible repos: {int(summ['eligible'].sum())} of {len(summ)} ok repos "
        f"(under {alt}: {int(summ[f'eligible_{alt}'].sum())})"
    )


if __name__ == "__main__":
    main()
