"""F6: RQ2 pipeline (reasons for rejecting or revising agent build/CI PRs).

Usage: python -m agents_in_the_wild.analysis.rq2 <step> [flags]; steps (make analysis-rq2-<step>):
  sample    population + frozen stratified sample          -> data/analysis/rq2/rq2_population.csv.gz, rq2_sample.csv
  evidence  evidence per sampled PR (cache + index)        -> data/analysis/rq2/evidence/ (git-ignored), rq2_evidence_index.csv
  sheets    export coder sheets / import filled sheets     -> data/analysis/rq2/coding/coding_<X>.csv|.xlsx
  kappa     Cohen's kappa on the calibration subset        -> rq2_kappa.json, rq2_disagreements.csv, rq2_adjudication.csv
  report    adjudicated codes, summary, report, Table VI   -> data/analysis/rq2/rq2_final_codes.csv, reports/analysis/rq2_*

Operationalisation (paper, Section III-B6; choices beyond the text are listed in the report):
- Population: APRs of the RQ1 analysis set (closed, in window, non-draft, eligible repositories).
  rejected = closed and not merged.  revised = merged AND (at least one CHANGES_REQUESTED review OR at least one
  follow-up commit that touches a build/CI file after creation).  Merged APRs with neither are not in the RQ2
  population (counted as `merged_clean`).
- Sample: Cochran n0 = z^2 p (1-p) / e^2 with finite-population correction n = n0 / (1 + (n0 - 1) / N), rounded up;
  all PRs when N <= n.  Proportional allocation by agent (largest remainder, at least one per non-empty
  stratum), then by outcome type within an agent when the agent's allocation can cover every outcome present
  (otherwise the agent is sampled as one stratum).  Seed 672 inside every stratum.
- Calibration: a seeded 20% subset (ceil) of the sample is coded by both coders; the rest is split between
  the coders (seeded alternation).  Final code = agreed code, or the third coder's adjudication for
  disagreements on the calibration subset.
"""

# ruff: noqa: E501
from __future__ import annotations

import argparse
import json
import math
import random
import re
import subprocess
import zipfile
from collections import Counter
from pathlib import Path

import pandas as pd
from openpyxl import Workbook, load_workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from agents_in_the_wild import config
from agents_in_the_wild.analysis import rq1
from agents_in_the_wild.common.gh import graphql

CFG = config.ANALYSIS["rq2"]
IN = config.MINING_PROCESSED / "api_prs.csv.gz"
API_DIR = config.MINING_RAW / "api"
CI_RUNS = config.MINING_RAW / "ci_runs"
CI_LOGS = config.MINING_RAW / "ci_logs"
CI_INDEX = config.MINING_RAW / "ci_logs_index.csv"
D = config.ANALYSIS_PROCESSED.parent / "rq2"
R = config.ANALYSIS_REPORTS
NA = "NOT AVAILABLE"

# --- codebook (Table III, seeded with DevOps-Gym) --------------------------------------------------------
DEVOPS_GYM = ("toolchain_environment", "multi_step_planning", "domain_knowledge")
FIELD_ONLY = (
    "abandoned_no_review",
    "duplicate_alternative",
    "unwanted_reviewer_misalignment",
    "project_policy",
)
NO_EVIDENCE = "no_evidence"
CODES = (*DEVOPS_GYM, *FIELD_ONLY, NO_EVIDENCE)
BUILD_ERROR_TYPES = (
    "dependency_version_conflict",
    "build_misconfiguration",
    "compilation_error",
    "toolchain_mismatch",
    "unavailable_dependency_resource",
)
CODE_LABELS = {
    "toolchain_environment": "Toolchain \\& environment",
    "multi_step_planning": "Multi-step planning",
    "domain_knowledge": "Domain knowledge gaps",
    "abandoned_no_review": "Abandoned (no review)",
    "duplicate_alternative": "Duplicate / alternative used",
    "unwanted_reviewer_misalignment": "Unwanted / reviewer mismatch",
    "project_policy": "Project policy",
}
OUTCOMES = ("rejected", "revised")
BOT_LOGINS = {"copilot", "github-actions", "coderabbitai", "codecov", "copilot-pull-request-reviewer"}


def category(code: str) -> str:
    if code in DEVOPS_GYM:
        return "devops_gym"
    if code in FIELD_ONLY:
        return "field_only"
    return "no_evidence" if code == NO_EVIDENCE else "inductive"


# --- statistics ------------------------------------------------------------------------------------------
def cochran_n(population: int, z: float | None = None, p: float | None = None, e: float | None = None) -> int:
    """Cochran sample size with finite-population correction, rounded up; the whole population if smaller."""
    z, p, e = z or CFG["z"], p or CFG["p"], e or CFG["margin"]
    n0 = z * z * p * (1 - p) / (e * e)
    n = math.ceil(n0 / (1 + (n0 - 1) / population)) if population else 0
    return min(n, population)


def allocate(sizes: dict[str, int], n: int) -> dict[str, int]:
    """Proportional allocation of n draws by largest remainder, at least 1 per non-empty stratum, at most the
    stratum size. If n is smaller than the number of strata the largest strata get one each."""
    keys = [k for k, v in sizes.items() if v > 0]
    total = sum(sizes[k] for k in keys)
    n = min(n, total)
    if n <= len(keys):
        top = sorted(keys, key=lambda k: (-sizes[k], k))[:n]
        return {k: (1 if k in top else 0) for k in sizes}
    quota = {k: n * sizes[k] / total for k in keys}
    out = {k: min(sizes[k], max(1, math.floor(quota[k]))) for k in keys}
    while sum(out.values()) < n:  # add by largest remainder among strata with room
        room = [k for k in keys if out[k] < sizes[k]]
        k = max(room, key=lambda k: (quota[k] - out[k], sizes[k], k))
        out[k] += 1
    while sum(out.values()) > n:  # the >=1 floor overshot: take from the most over-allocated stratum
        over = [k for k in keys if out[k] > 1]
        k = max(over, key=lambda k: (out[k] - quota[k], k))
        out[k] -= 1
    return {k: out.get(k, 0) for k in sizes}


def cohen_kappa(a: list, b: list) -> float | None:
    """Cohen's kappa for two raters on nominal labels; None when undefined (no items, or both constant-equal
    expected agreement of 1 with observed agreement below 1)."""
    if len(a) != len(b):
        raise ValueError("rating lists differ in length")
    n = len(a)
    if n == 0:
        return None
    po = sum(x == y for x, y in zip(a, b, strict=True)) / n
    ca, cb = Counter(a), Counter(b)
    pe = sum(ca[k] * cb.get(k, 0) for k in ca) / (n * n)
    if pe == 1:
        return 1.0 if po == 1 else None
    return (po - pe) / (1 - pe)


# --- population and sample ------------------------------------------------------------------------------------
def changes_requested_counts(rows: pd.DataFrame) -> pd.Series:
    """Number of CHANGES_REQUESTED reviews per PR. Column `changes_requested_reviews` when the flattened data
    has it, otherwise read from the raw GraphQL records of the PRs concerned."""
    if "changes_requested_reviews" in rows.columns:
        return rows["changes_requested_reviews"].fillna(0).astype(int)
    out = {}
    for repo, grp in rows.groupby("repo"):
        f = API_DIR / f"{repo.replace('/', '__')}.jsonl"
        wanted = set(grp["number"].astype(int))
        if not f.exists():
            continue
        for line in f.open(encoding="utf-8"):
            if not line.strip():
                continue
            rec = json.loads(line)
            if rec.get("number") in wanted and "pr" in rec:
                nodes = rec["pr"]["reviews"]["nodes"]
                out[(repo, rec["number"])] = sum(1 for r in nodes if r.get("state") == "CHANGES_REQUESTED")
    return pd.Series(
        [out.get((r, int(n)), 0) for r, n in zip(rows["repo"], rows["number"], strict=True)], index=rows.index
    )


def build_population(df: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    """Rejected and revised APRs of the RQ1 analysis set, with the outcome type and the revision basis."""
    data = rq1.analysis_set(df)
    apr = data[data["group"] == "apr"].copy()
    merged = apr["merged"].astype(bool)
    cr_counts = changes_requested_counts(apr[merged])  # before the column below exists
    apr["changes_requested_reviews"] = 0
    apr.loc[merged, "changes_requested_reviews"] = cr_counts
    cr = apr["changes_requested_reviews"] > 0
    bc = apr["buildci_changed_review"].fillna(False).astype(bool)
    apr["outcome"] = None
    apr.loc[~merged, "outcome"] = "rejected"
    apr.loc[merged & (cr | bc), "outcome"] = "revised"
    apr["revised_basis"] = ""
    apr.loc[merged & cr & ~bc, "revised_basis"] = "changes_requested"
    apr.loc[merged & ~cr & bc, "revised_basis"] = "buildci_followup"
    apr.loc[merged & cr & bc, "revised_basis"] = "both"
    apr["agent"] = apr["agent_tool"].fillna("unknown")
    counts = {
        "apr_analysis_set": len(apr),
        "rejected": int((apr["outcome"] == "rejected").sum()),
        "revised": int((apr["outcome"] == "revised").sum()),
        "merged_clean": int((merged & apr["outcome"].isna()).sum()),
        "revised_by_changes_requested": int((apr["revised_basis"] == "changes_requested").sum()),
        "revised_by_buildci_followup": int((apr["revised_basis"] == "buildci_followup").sum()),
        "revised_by_both": int((apr["revised_basis"] == "both").sum()),
        "buildci_review_edit_unknown": int((merged & apr["buildci_changed_review"].isna()).sum()),
    }
    pop = apr[apr["outcome"].notna()].copy()
    cols = ["repo", "number", "pr_url", "agent", "outcome", "revised_basis", "changes_requested_reviews"]
    return pop[cols].sort_values(["repo", "number"]).reset_index(drop=True), counts


def draw_sample(pop: pd.DataFrame, seed: int | None = None) -> tuple[pd.DataFrame, dict]:
    """Stratified proportional sample by agent, then by outcome within an agent when feasible (see module doc)."""
    seed = config.SEED if seed is None else seed
    N = len(pop)
    n = cochran_n(N)
    info: dict = {
        "population_n": N,
        "cochran_n0": CFG["z"] ** 2 * CFG["p"] * (1 - CFG["p"]) / CFG["margin"] ** 2,
        "sample_n": n,
        "take_all": n >= N,
        "strata": {},
    }
    if N == 0:
        return pop.assign(stratum="", calibration=False, assigned_to=""), info
    by_agent = pop.groupby("agent").size().to_dict()
    agent_n = allocate(by_agent, n)
    picked = []
    for agent, k in agent_n.items():
        sub = pop[pop["agent"] == agent]
        if k == 0:
            info["strata"][agent] = {"population": len(sub), "sample": 0}
            continue
        out_sizes = sub.groupby("outcome").size().to_dict()
        by_outcome = len(out_sizes) > 1 and k >= len(out_sizes)
        alloc = allocate(out_sizes, k) if by_outcome else {None: k}
        for outcome, kk in alloc.items():
            cell = sub if outcome is None else sub[sub["outcome"] == outcome]
            rng = random.Random(f"{seed}:{agent}:{outcome}")
            rows = cell.sort_values(["repo", "number"]).index.tolist()
            chosen = rng.sample(rows, kk) if kk < len(rows) else rows
            picked += chosen
        info["strata"][agent] = {
            "population": len(sub),
            "sample": k,
            "by_outcome": by_outcome,
            "outcome_population": {k2: int(v) for k2, v in out_sizes.items()},
            "outcome_sample": {str(k2): v for k2, v in alloc.items()} if by_outcome else None,
        }
    s = pop.loc[sorted(picked)].copy().reset_index(drop=True)
    s["stratum"] = s["agent"] + "/" + s["outcome"]
    rng = random.Random(f"{seed}:calibration")
    k_cal = math.ceil(CFG["calibration_share"] * len(s))
    cal = set(rng.sample(range(len(s)), k_cal))
    s["calibration"] = [i in cal for i in range(len(s))]
    coders = CFG["coders"]
    rest = [i for i in range(len(s)) if i not in cal]
    rng2 = random.Random(f"{seed}:assign")
    rng2.shuffle(rest)
    s["assigned_to"] = "+".join(coders)
    for j, i in enumerate(rest):
        s.loc[i, "assigned_to"] = coders[j % len(coders)]
    info["calibration_n"] = k_cal
    info["sample_by_outcome"] = {o: int((s["outcome"] == o).sum()) for o in OUTCOMES}
    return s, info


def cmd_sample(force: bool = False) -> None:
    out = D / "rq2_sample.csv"
    D.mkdir(parents=True, exist_ok=True)
    if out.exists() and not force:
        print(f"{out.name} exists and is frozen; use --force to redraw (invalidates coding sheets)")
        return
    df = pd.read_csv(IN, low_memory=False)
    pop, counts = build_population(df)
    pop.to_csv(D / "rq2_population.csv.gz", index=False)
    s, info = draw_sample(pop)
    s.to_csv(out, index=False)
    (D / "rq2_sampling.json").write_text(json.dumps({"counts": counts, **info}, indent=2) + "\n", "utf-8")
    print(json.dumps({"counts": counts, "sample_n": info["sample_n"], "population_n": info["population_n"]}))


# --- evidence ----------------------------------------------------------------------------------------------
CHECK_NODE = (
    "nodes{__typename ... on CheckRun{name conclusion databaseId detailsUrl title summary "
    "annotations(first:%(ann)d){nodes{path annotationLevel title message}}} "
    "... on StatusContext{context state targetUrl}}"
)


def evidence_query(repo: str, number: int) -> str:
    owner, name = repo.split("/", 1)
    nodes = CHECK_NODE % {"ann": CFG["annotations_page"]}
    ctx = "statusCheckRollup{contexts(first:" + str(CFG["contexts_page"]) + "){" + nodes + "}}"
    person = "author{login __typename}"
    commit_nodes = (
        f"nodes{{commit{{oid url messageHeadline authoredDate author{{name user{{login}}}} {ctx}}}}}"
    )
    return (
        "query{rateLimit{cost remaining} "
        f'repository(owner:"{owner}",name:"{name}"){{pullRequest(number:{number}){{ '
        "title body state createdAt closedAt merged headRefOid "
        f"reviews(first:{CFG['reviews_page']}){{totalCount nodes{{state submittedAt body {person}}}}} "
        f"reviewThreads(first:{CFG['threads_page']}){{totalCount nodes{{isOutdated isResolved path line "
        f"comments(first:10){{nodes{{body {person}}}}}}}}} "
        f"comments(first:{CFG['comments_page']}){{totalCount nodes{{body createdAt {person}}}}} "
        f"commits(first:{CFG['commits_page']}){{totalCount nodes{{commit{{oid url messageHeadline authoredDate "
        "author{name user{login}}}}} "
        f"firstCommit: commits(first:1){{{commit_nodes}}} lastCommit: commits(last:1){{{commit_nodes}}}"
        "}}}"
    )


def _slug(repo: str, number: int) -> str:
    return f"{repo.replace('/', '__')}__{number}"


def is_bot(actor: dict | None) -> bool:
    login = ((actor or {}).get("login") or "").lower()
    return (actor or {}).get("__typename") == "Bot" or login.endswith("[bot]") or login in BOT_LOGINS


def _failed_checks(commit_nodes: list[dict]) -> list[dict]:
    """Failed check runs / status contexts of a commit node list with their annotations."""
    out = []
    for n in commit_nodes or []:
        roll = (n["commit"].get("statusCheckRollup") or {}).get("contexts", {}).get("nodes", [])
        for c in roll:
            if c.get("__typename") == "CheckRun" and (c.get("conclusion") or "").upper() in (
                "FAILURE",
                "TIMED_OUT",
            ):
                anns = [a for a in ((c.get("annotations") or {}).get("nodes") or []) if a.get("message")]
                out.append(
                    {
                        "name": c.get("name"),
                        "conclusion": c.get("conclusion"),
                        "run_id": c.get("databaseId"),
                        "title": c.get("title") or "",
                        "summary": (c.get("summary") or "")[:500],
                        "annotations": anns,
                    }
                )
            elif c.get("__typename") == "StatusContext" and (c.get("state") or "").upper() in (
                "FAILURE",
                "ERROR",
            ):
                out.append({"name": c.get("context"), "conclusion": c.get("state"), "annotations": []})
    return out


def normalise_evidence(pr: dict, repo: str, number: int, origin: str) -> dict:
    """Unified evidence record from a GraphQL PR (live fetch) or a raw collection record (offline)."""
    created = pr.get("createdAt") or ""
    commits = [n["commit"] for n in (pr.get("commits") or {}).get("nodes", [])]
    followups = [
        {
            "oid": c["oid"],
            "headline": c.get("messageHeadline") or (c.get("message") or "").split("\n")[0],
            "author": ((c.get("author") or {}).get("user") or {}).get("login")
            or (c.get("author") or {}).get("name"),
            "url": c.get("url") or f"https://github.com/{repo}/commit/{c['oid']}",
            "authored_at": c.get("authoredDate"),
        }
        for c in commits
        if (c.get("authoredDate") or "") > created
        and not (c.get("messageHeadline") or c.get("message") or "").startswith("Merge ")
    ]
    reviews = [
        {
            "state": r.get("state"),
            "author": (r.get("author") or {}).get("login"),
            "bot": is_bot(r.get("author")),
            "body": r.get("body") or "",
        }
        for r in (pr.get("reviews") or {}).get("nodes", [])
    ]
    threads = []
    for t in (pr.get("reviewThreads") or {}).get("nodes", []):
        cs = [
            {
                "author": (c.get("author") or {}).get("login"),
                "bot": is_bot(c.get("author")),
                "body": c.get("body") or "",
            }
            for c in (t.get("comments") or {}).get("nodes", [])
        ]
        threads.append(
            {"path": t.get("path"), "line": t.get("line"), "outdated": t.get("isOutdated"), "comments": cs}
        )
    issue = [
        {
            "author": (c.get("author") or {}).get("login"),
            "bot": is_bot(c.get("author")),
            "body": c.get("body") or "",
        }
        for c in (pr.get("comments") or {}).get("nodes", [])
    ]
    issue.sort(key=lambda c: c["bot"])  # non-bot first
    oids = [c["oid"] for c in commits]
    first = (pr.get("firstCommit") or {}).get("nodes", [])
    last = (pr.get("lastCommit") or {}).get("nodes", [])
    for node in (*first, *last):
        oids.append(node["commit"]["oid"])
    if pr.get("headRefOid"):
        oids.append(pr["headRefOid"])
    return {
        "repo": repo,
        "number": number,
        "origin": origin,  # graphql (full) or raw_collection (reviews text only partly available)
        "title": pr.get("title") or "",
        "body": pr.get("body") or "",
        "state": pr.get("state"),
        "created_at": created,
        "merged": pr.get("merged"),
        "head_sha": pr.get("headRefOid"),
        "commit_oids": sorted(set(oids)),
        "reviews": reviews,
        "review_threads": threads,
        "issue_comments": issue,
        "followup_commits": followups,
        "failed_checks_first": _failed_checks(first),
        "failed_checks_last": _failed_checks(last),
    }


def load_raw_pr(repo: str, number: int) -> dict | None:
    f = API_DIR / f"{repo.replace('/', '__')}.jsonl"
    if not f.exists():
        return None
    for line in f.open(encoding="utf-8"):
        if line.strip() and f'"number": {number},' in line[:60]:
            rec = json.loads(line)
            if rec.get("number") == number and "pr" in rec:
                return rec["pr"]
    return None


def fetch_graphql(repo: str, number: int) -> dict:
    body = graphql(evidence_query(repo, number))
    pr = ((body.get("data") or {}).get("repository") or {}).get("pullRequest")
    if not pr:
        raise RuntimeError(f"no PR data for {repo}#{number}: {str(body.get('errors'))[:200]}")
    rec = normalise_evidence(pr, repo, number, "graphql")
    rec["graphql_cost"] = ((body.get("data") or {}).get("rateLimit") or {}).get("cost")
    return rec


def fetch_rest_annotations(run_id: int, repo: str) -> list[dict]:
    """REST check-run annotations. Gated behind --rest-annotations: it spends the core REST budget, which the
    CI-log download uses until it has finished."""
    proc = subprocess.run(
        ["gh", "api", f"repos/{repo}/check-runs/{run_id}/annotations", "--paginate"],
        capture_output=True, text=True, timeout=120,
    )  # fmt: skip
    if proc.returncode != 0:
        return []
    try:
        return [a for a in json.loads(proc.stdout) if a.get("message")]
    except json.JSONDecodeError:
        return []


# --- archived CI logs ----------------------------------------------------------------------------------------
def runs_by_sha(repo: str) -> dict[str, list[dict]]:
    f = CI_RUNS / f"{repo.replace('/', '__')}.jsonl"
    out: dict[str, list[dict]] = {}
    if not f.exists():
        return out
    for line in f.open(encoding="utf-8"):
        if '"head_sha"' not in line:
            continue
        r = json.loads(line)
        out.setdefault(r["head_sha"], []).append(r)
    return out


def ok_log_runs() -> set[tuple[str, str]]:
    if not CI_INDEX.exists():
        return set()
    idx = pd.read_csv(CI_INDEX, dtype=str)
    ok = idx[idx["status"] == "ok"]
    return set(zip(ok["repo"], ok["run_id"], strict=True))


def log_excerpt(
    zip_path: Path, regex: str | None = None, context: int | None = None, max_lines: int | None = None
) -> str:
    """Error lines (with context) of the job logs inside a downloaded run archive, capped; extracted locally."""
    rx = re.compile(regex or CFG["log_error_regex"])
    context = CFG["log_context_lines"] if context is None else context
    max_lines = max_lines or CFG["log_max_lines"]
    cap = CFG["log_max_line_chars"]
    out: list[str] = []
    with zipfile.ZipFile(zip_path) as z:
        for name in sorted(z.namelist()):
            if name.endswith("system.txt") or "/" in name or not name.endswith(".txt"):
                continue  # top-level numbered files are the job logs
            lines = z.read(name).decode("utf-8", "replace").splitlines()
            hits = [i for i, ln in enumerate(lines) if rx.search(ln)]
            # `##[error]` lines first: they are GitHub's own failure summary
            hits.sort(key=lambda i: ("##[error]" not in lines[i], i))
            seen: set[int] = set()
            block: list[str] = []
            for i in hits:
                lo, hi = max(0, i - context), min(len(lines), i + context + 1)
                new = [j for j in range(lo, hi) if j not in seen]
                if not new:
                    continue
                seen.update(new)
                block += [f"  {lines[j][:cap]}" for j in new]
                if len(block) >= max_lines:
                    break
            if block:
                out.append(f"[{name}]")
                out += block[: max_lines - len(out)]
            if len(out) >= max_lines:
                break
    return "\n".join(out[:max_lines])


def match_logs(ev: dict, ok_runs: set[tuple[str, str]] | None = None) -> list[dict]:
    """Archived failed-run logs whose head_sha is one of the PR's commits."""
    ok_runs = ok_log_runs() if ok_runs is None else ok_runs
    by_sha = runs_by_sha(ev["repo"])
    found = []
    for sha in ev["commit_oids"]:
        for r in by_sha.get(sha, []):
            if (ev["repo"], str(r["id"])) in ok_runs:
                z = CI_LOGS / ev["repo"].replace("/", "__") / f"{r['id']}.zip"
                if z.exists():
                    found.append({"run_id": r["id"], "workflow": r.get("name"), "head_sha": sha, "zip": z})
    return found[: CFG["log_max_runs"]]


# --- evidence summary (sheet columns) ----------------------------------------------------------------------------
def _clip(text: str, n: int | None = None) -> str:
    n = n or CFG["cell_max_chars"]
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
    return text if len(text) <= n else text[: n - 12] + " [truncated]"


def summarise(ev: dict, logs: list[dict], rest_annotations: dict | None = None) -> dict:
    """One flat row per PR: the columns the coder reads, plus the evidence-source flags."""
    reviews = [r for r in ev["reviews"] if r["body"].strip() or r["state"] == "CHANGES_REQUESTED"]
    human_reviews = [r for r in reviews if not r["bot"]]
    thread_comments = [(t, c) for t in ev["review_threads"] for c in t["comments"] if c["body"].strip()]
    human_threads = [(t, c) for t, c in thread_comments if not c["bot"]]
    human_issue = [c for c in ev["issue_comments"] if not c["bot"] and c["body"].strip()]
    failed = {c["name"] for c in ev["failed_checks_first"] + ev["failed_checks_last"]}
    anns = [
        f"{c['name']}: {a.get('path') or ''} {a['message']}"
        for c in ev["failed_checks_first"] + ev["failed_checks_last"]
        for a in c["annotations"]
    ]
    for run_id, extra in (rest_annotations or {}).items():
        anns += [f"run {run_id}: {a.get('path') or ''} {a['message']}" for a in extra]
    excerpts = []
    for lg in logs:
        ex = log_excerpt(lg["zip"])
        if ex:
            excerpts.append(f"== run {lg['run_id']} ({lg['workflow']}) @ {lg['head_sha'][:8]}\n{ex}")
    sources = {
        "pr_description": bool(ev["body"].strip()),
        "review_discussion": bool(human_reviews or human_threads or human_issue),
        "changes_requested": any(r["state"] == "CHANGES_REQUESTED" for r in ev["reviews"]),
        "followup_commits": bool(ev["followup_commits"]),
        "failed_checks": bool(failed),
        "annotations": bool(anns),
        "ci_log": bool(excerpts),
    }
    review_txt = "\n".join(
        [f"[review {r['state']} by {r['author']}] {r['body'].strip()}" for r in human_reviews]
        + [
            f"[thread {t['path']}:{t['line']}{' outdated' if t['outdated'] else ''} by {c['author']}] {c['body'].strip()}"
            for t, c in human_threads
        ]
        + [f"[comment by {c['author']}] {c['body'].strip()}" for c in human_issue]
    )
    return {
        "repo": ev["repo"],
        "number": ev["number"],
        "title": _clip(ev["title"], 300),
        "evidence_origin": ev["origin"],
        "description_excerpt": _clip(ev["body"], 1200),
        "n_reviews_human": len(human_reviews),
        "n_changes_requested": sum(r["state"] == "CHANGES_REQUESTED" for r in ev["reviews"]),
        "n_thread_comments_human": len(human_threads),
        "n_issue_comments_human": len(human_issue),
        "review_text": _clip(review_txt),
        "followup_commits": _clip(
            "\n".join(
                f"{c['oid'][:8]} {c['author']}: {c['headline']} ({c['url']})" for c in ev["followup_commits"]
            )
        ),
        "failed_checks": _clip("; ".join(sorted(x for x in failed if x))),
        "annotations": _clip("\n".join(anns), 1500),
        "log_excerpt": _clip("\n".join(excerpts)),
        "n_log_runs": len(logs),
        **{f"src_{k}": v for k, v in sources.items()},
        "evidence_any": any(v for k, v in sources.items() if k != "pr_description"),
    }


def cmd_evidence(
    fetch: bool = True, limit: int | None = None, rest_annotations: bool = False, refresh: bool = False
) -> None:
    sample = pd.read_csv(D / "rq2_sample.csv")
    cache = D / "evidence"
    cache.mkdir(parents=True, exist_ok=True)
    ok_runs = ok_log_runs()
    rows = []
    todo = sample if limit is None else sample.head(limit)
    for rec in todo.itertuples():
        f = cache / f"{_slug(rec.repo, rec.number)}.json"
        cached = json.loads(f.read_text("utf-8")) if f.exists() else None
        if cached and not refresh and (cached["origin"] == "graphql" or not fetch):
            ev = cached
        else:
            ev = None
            if fetch:
                try:
                    ev = fetch_graphql(rec.repo, int(rec.number))
                except Exception as exc:  # log and continue; offline fallback below
                    print(f"{rec.repo}#{rec.number}: fetch failed ({str(exc)[:120]}), using raw collection")
            if ev is None:
                raw = load_raw_pr(rec.repo, int(rec.number))
                if raw is None:
                    print(f"{rec.repo}#{rec.number}: no raw record, skipped")
                    continue
                ev = normalise_evidence(raw, rec.repo, int(rec.number), "raw_collection")
            f.write_text(json.dumps(ev, indent=1), "utf-8")
        extra = {}
        if rest_annotations:
            for c in ev["failed_checks_first"] + ev["failed_checks_last"]:
                if c.get("run_id") and c["run_id"] not in extra:
                    extra[c["run_id"]] = fetch_rest_annotations(c["run_id"], rec.repo)
        row = summarise(ev, match_logs(ev, ok_runs), extra)
        rows.append(row)
    out = pd.DataFrame(rows)
    out.to_csv(D / "rq2_evidence_index.csv", index=False)
    print(
        f"{len(out)} evidence rows; with any evidence {int(out['evidence_any'].sum()) if len(out) else 0}; with log {int(out['src_ci_log'].sum()) if len(out) else 0}"
    )


# --- coding sheets -----------------------------------------------------------------------------------------------
CODING_DIR = D / "coding"
CODER_COLS = ["primary_code", "secondary_code", "build_error_type", "new_code", "note"]
SHEET_COLS = {  # column -> (header, width)
    "pr_url": ("PR (click to open)", 44),
    "agent": ("Agent", 12),
    "outcome": ("Outcome", 10),
    "calibration": ("Calibration (code first)", 11),
    "primary_code": ("PRIMARY CODE", 30),
    "secondary_code": ("Secondary code", 30),
    "build_error_type": ("Build error type", 30),
    "new_code": ("New code (inductive)", 24),
    "note": ("Note", 40),
    "title": ("PR title", 40),
    "n_changes_requested": ("CHANGES_REQUESTED reviews", 11),
    "followup_commits": ("Follow-up commits", 50),
    "review_text": ("Review / thread / comment text", 80),
    "failed_checks": ("Failed checks", 30),
    "annotations": ("Check annotations", 50),
    "log_excerpt": ("CI log excerpt (archived)", 80),
    "description_excerpt": ("PR description", 50),
    "evidence_summary": ("Evidence available", 36),
}
INPUT_COLS = ("primary_code", "secondary_code", "build_error_type", "new_code", "note")
FONT = "Arial"
INPUT_FILL = PatternFill("solid", start_color="FFFF00")
HEAD_FILL = PatternFill("solid", start_color="D9D9D9")
CAL_FILL = PatternFill("solid", start_color="FCE4D6")
THIN = Border(bottom=Side(style="thin", color="BFBFBF"))


def coder_rows(coder: str) -> pd.DataFrame:
    s = pd.read_csv(D / "rq2_sample.csv")
    ev = pd.read_csv(D / "rq2_evidence_index.csv") if (D / "rq2_evidence_index.csv").exists() else None
    if ev is None:
        raise SystemExit("run `make analysis-rq2-evidence` first (rq2_evidence_index.csv is missing)")
    m = s.merge(ev, on=["repo", "number"], how="left")
    m = m[m["assigned_to"].str.contains(coder)].sort_values(
        ["calibration", "repo", "number"], ascending=[False, True, True]
    )
    flags = [c for c in m.columns if c.startswith("src_")]
    m["evidence_summary"] = m[flags].apply(
        lambda r: ", ".join(c[4:] for c in flags if r[c] is True or r[c] == "True"), axis=1
    )
    for c in CODER_COLS:
        m[c] = ""
    return m


def _csv(coder: str) -> Path:
    return CODING_DIR / f"coding_{coder}.csv"


def export_sheet(coder: str, force: bool = False) -> Path | None:
    """Write coding_<coder>.csv (canonical) and the .xlsx editing surface; never overwrite an existing .xlsx
    or a CSV that already holds codes."""
    CODING_DIR.mkdir(parents=True, exist_ok=True)
    out = _csv(coder).with_suffix(".xlsx")
    if out.exists() and not force:
        return None
    df = coder_rows(coder)
    keep = [c for c in SHEET_COLS if c in df.columns]
    if not _csv(coder).exists() or force:
        df[["pr_url", "repo", "number", "agent", "outcome", "calibration", *CODER_COLS]].to_csv(
            _csv(coder), index=False
        )
    wb = Workbook()
    ws = wb.active
    ws.title = "Coding"
    cs = wb.create_sheet("Codes")
    lists = {"A": CODES, "B": BUILD_ERROR_TYPES}
    cs["A1"], cs["B1"] = "Code", "Build error type"
    for col, vals in lists.items():
        for i, v in enumerate(vals, 2):
            cs[f"{col}{i}"] = v
    cs.column_dimensions["A"].width = 34
    cs.column_dimensions["B"].width = 34
    for j, c in enumerate(keep, 1):
        h = ws.cell(row=1, column=j, value=SHEET_COLS[c][0])
        h.font = Font(name=FONT, bold=True)
        h.fill = INPUT_FILL if c in INPUT_COLS else HEAD_FILL
        h.alignment = Alignment(wrap_text=True, vertical="center")
        ws.column_dimensions[get_column_letter(j)].width = SHEET_COLS[c][1]
    for i, row in enumerate(df.to_dict("records"), 2):
        for j, c in enumerate(keep, 1):
            v = row.get(c, "")
            v = "" if v is None or (isinstance(v, float) and math.isnan(v)) else v
            if c == "calibration":
                v = "YES" if v in (True, "True") else ""
            cell = ws.cell(row=i, column=j, value=int(v) if c == "n_changes_requested" and v != "" else v)
            cell.font = Font(name=FONT)
            cell.alignment = Alignment(vertical="top", wrap_text=c not in ("pr_url",))
            cell.border = THIN
            if c == "pr_url":
                cell.hyperlink = v
                cell.font = Font(name=FONT, color="0563C1", underline="single")
            if c in INPUT_COLS:
                cell.fill = INPUT_FILL
            elif row.get("calibration") in (True, "True") and c == "calibration":
                cell.fill = CAL_FILL
    last = len(df) + 1
    col = {c: get_column_letter(keep.index(c) + 1) for c in INPUT_COLS}
    for c, rng, msg in (
        ("primary_code", f"=Codes!$A$2:$A${len(CODES) + 1}", "Pick a code from the list."),
        ("secondary_code", f"=Codes!$A$2:$A${len(CODES) + 1}", "Pick a code from the list."),
        ("build_error_type", f"=Codes!$B$2:$B${len(BUILD_ERROR_TYPES) + 1}", "Pick a build error type."),
    ):
        dv = DataValidation(
            type="list",
            formula1=rng,
            allow_blank=True,
            showErrorMessage=True,
            errorTitle="Invalid",
            error=msg,
        )
        ws.add_data_validation(dv)
        dv.add(f"{col[c]}2:{col[c]}{last}")
    ws.cell(row=1, column=keep.index("primary_code") + 1).comment = Comment(
        "One code per PR here; a second code goes in 'Secondary code'. Unknown reason: no_evidence.", "rq2"
    )
    ws.freeze_panes = "B2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(keep))}{last}"
    ws.row_dimensions[1].height = 32
    g = wb.create_sheet("How to fill")
    lines = [
        f"RQ2 coding sheet, coder {coder}. Edit only the yellow columns on the 'Coding' sheet.",
        "Rows marked YES in 'Calibration' are coded by both coders: code them first, independently, without discussion.",
        "PRIMARY CODE and Secondary code: drop-down from the 'Codes' sheet (see docs/tasks/full/RQ2_CODING_GUIDE.md).",
        "Build error type: optional, the DevOps-Gym build error type behind a DevOps-Gym code.",
        "New code: free text for a reason that fits no existing code (inductive); leave the primary code empty then.",
        "no_evidence only for a reviewed PR where no reason is identifiable. Explain in Note when unsure.",
        "Save as .xlsx, then run:  make analysis-rq2-sheets   (copies the codes into the CSV; the .xlsx is never overwritten).",
    ]
    for r, t in enumerate(lines, 1):
        g.cell(row=r, column=1, value=t).font = Font(name=FONT, bold=(r == 1))
    g.column_dimensions["A"].width = 120
    wb.save(out)
    return out


def import_sheet(coder: str) -> dict | None:
    """Copy the coder columns from the .xlsx into the CSV by pr_url. Returns counts, None without a sheet."""
    src = _csv(coder).with_suffix(".xlsx")
    if not src.exists():
        return None
    wb = load_workbook(src, data_only=True, read_only=True)
    rows = list(wb["Coding"].iter_rows(values_only=True))
    head = list(rows[0])
    idx = {c: head.index(SHEET_COLS[c][0]) for c in ("pr_url", *INPUT_COLS)}
    got = {}
    for r in rows[1:]:
        if r[idx["pr_url"]]:
            got[r[idx["pr_url"]]] = {c: str(r[idx[c]] or "").strip() for c in INPUT_COLS}
    df = pd.read_csv(_csv(coder), dtype=str).fillna("")
    unknown = sorted(set(got) - set(df["pr_url"]))
    if unknown:
        raise SystemExit(f"{src.name}: PR URLs not in {_csv(coder).name}: {unknown[:3]}")
    for c in ("primary_code", "secondary_code"):
        bad = sorted({v[c] for v in got.values() if v[c] and v[c] not in CODES})
        if bad:
            raise SystemExit(f"{src.name}: invalid {c} values {bad}")
    bad = sorted(
        {
            v["build_error_type"]
            for v in got.values()
            if v["build_error_type"] and v["build_error_type"] not in BUILD_ERROR_TYPES
        }
    )
    if bad:
        raise SystemExit(f"{src.name}: invalid build_error_type values {bad}")
    for c in INPUT_COLS:
        df[c] = [got.get(u, {}).get(c, old) for u, old in zip(df["pr_url"], df[c], strict=True)]
    df.to_csv(_csv(coder), index=False)
    filled = df["primary_code"].ne("") | df["new_code"].ne("")
    return {"rows": len(df), "coded": int(filled.sum())}


def cmd_sheets(force: bool = False) -> None:
    for coder in CFG["coders"]:
        out = export_sheet(coder, force=force)
        print(f"coder {coder}: " + (f"wrote {out.name}" if out else "sheet exists, kept"))
        print(f"coder {coder}: import {import_sheet(coder)}")


# --- kappa and adjudication ------------------------------------------------------------------------------------
def _codes_of(row: pd.Series) -> set[str]:
    return {c for c in (row["primary_code"], row["secondary_code"]) if c}


def load_coding() -> dict[str, pd.DataFrame]:
    return {c: pd.read_csv(_csv(c), dtype=str).fillna("") for c in CFG["coders"] if _csv(c).exists()}


def kappa_report(a: pd.DataFrame, b: pd.DataFrame) -> dict:
    """Kappa on the calibration rows both coders have coded: per code (presence among primary/secondary) and
    overall (primary code, nominal)."""
    m = a.merge(b, on="pr_url", suffixes=("_a", "_b"))
    m = m[
        (m["calibration_a"].isin(["True", "YES"])) & (m["primary_code_a"] != "") & (m["primary_code_b"] != "")
    ]
    n = len(m)
    out: dict = {"n_pairs": n, "kappa_min": CFG["kappa_min"], "per_code": {}, "overall": None}
    if n == 0:
        out["passed"] = None
        return out
    out["overall"] = cohen_kappa(m["primary_code_a"].tolist(), m["primary_code_b"].tolist())
    out["percent_agreement_primary"] = float(100 * (m["primary_code_a"] == m["primary_code_b"]).mean())
    sets_a = [{c for c in (r.primary_code_a, r.secondary_code_a) if c} for r in m.itertuples()]
    sets_b = [{c for c in (r.primary_code_b, r.secondary_code_b) if c} for r in m.itertuples()]
    for code in CODES:
        ia, ib = [code in s for s in sets_a], [code in s for s in sets_b]
        out["per_code"][code] = {
            "n_a": sum(ia),
            "n_b": sum(ib),
            "kappa": cohen_kappa(ia, ib) if (any(ia) or any(ib)) else None,
        }
    out["passed"] = bool(out["overall"] is not None and out["overall"] >= CFG["kappa_min"])
    return out


def disagreements(a: pd.DataFrame, b: pd.DataFrame) -> pd.DataFrame:
    m = a.merge(b, on="pr_url", suffixes=("_a", "_b"))
    m = m[m["calibration_a"].isin(["True", "YES"])]
    rows = []
    for r in m.itertuples():
        sa = {c for c in (r.primary_code_a, r.secondary_code_a) if c}
        sb = {c for c in (r.primary_code_b, r.secondary_code_b) if c}
        if r.primary_code_a != r.primary_code_b or sa != sb:
            rows.append(
                {
                    "pr_url": r.pr_url,
                    "outcome": r.outcome_a,
                    "primary_a": r.primary_code_a,
                    "secondary_a": r.secondary_code_a,
                    "new_a": r.new_code_a,
                    "note_a": r.note_a,
                    "primary_b": r.primary_code_b,
                    "secondary_b": r.secondary_code_b,
                    "new_b": r.new_code_b,
                    "note_b": r.note_b,
                }
            )
    return pd.DataFrame(rows)


def cmd_kappa() -> None:
    cod = load_coding()
    if len(cod) < 2:
        raise SystemExit("both coder CSVs are needed (run analysis-rq2-sheets)")
    a, b = cod[CFG["coders"][0]], cod[CFG["coders"][1]]
    rep = kappa_report(a, b)
    dis = disagreements(a, b)
    dis.to_csv(D / "rq2_disagreements.csv", index=False)
    adj = D / "rq2_adjudication.csv"
    if len(dis) and not adj.exists():  # template for the third coder; never overwritten
        pd.DataFrame(
            {"pr_url": dis["pr_url"], "final_primary": "", "final_secondary": "", "note": ""}
        ).to_csv(adj, index=False)
    rep["disagreements"] = len(dis)
    (D / "rq2_kappa.json").write_text(json.dumps(rep, indent=2) + "\n", "utf-8")
    print(json.dumps({k: rep[k] for k in ("n_pairs", "overall", "passed", "disagreements")}))


# --- final codes, summary, report, table ----------------------------------------------------------------------
def final_codes() -> pd.DataFrame:
    """Final primary/secondary code per sampled PR: agreed calibration codes, adjudicated disagreements, and the
    assigned coder's codes elsewhere. Rows without a decision keep `status` unresolved/uncoded."""
    s = pd.read_csv(D / "rq2_sample.csv")
    cod = load_coding()
    adj = (
        pd.read_csv(D / "rq2_adjudication.csv", dtype=str).fillna("")
        if (D / "rq2_adjudication.csv").exists()
        else pd.DataFrame(columns=["pr_url", "final_primary", "final_secondary"])
    )
    adj_map = adj.set_index("pr_url")[["final_primary", "final_secondary"]].to_dict("index")
    idx = {c: df.set_index("pr_url") for c, df in cod.items()}
    rows = []
    for r in s.itertuples():
        base = {
            "pr_url": r.pr_url,
            "repo": r.repo,
            "number": r.number,
            "agent": r.agent,
            "outcome": r.outcome,
        }
        coders = r.assigned_to.split("+")
        got = [idx[c].loc[r.pr_url] for c in coders if c in idx and r.pr_url in idx[c].index]
        got = [g for g in got if g["primary_code"] or g["new_code"]]
        if len(got) < len(coders):
            rows.append({**base, "primary": "", "secondary": "", "status": "uncoded"})
        elif len(got) == 1:
            g = got[0]
            rows.append(
                {
                    **base,
                    "primary": g["primary_code"] or "new_code",
                    "secondary": g["secondary_code"],
                    "status": "single",
                    "new_code": g["new_code"],
                }
            )
        else:
            a, b = got
            if a["primary_code"] == b["primary_code"] and _codes_of(a) == _codes_of(b):
                rows.append(
                    {
                        **base,
                        "primary": a["primary_code"] or "new_code",
                        "secondary": a["secondary_code"],
                        "status": "agreed",
                        "new_code": a["new_code"],
                    }
                )
            elif adj_map.get(r.pr_url, {}).get("final_primary"):
                d = adj_map[r.pr_url]
                rows.append(
                    {
                        **base,
                        "primary": d["final_primary"],
                        "secondary": d["final_secondary"],
                        "status": "adjudicated",
                    }
                )
            else:
                rows.append({**base, "primary": "", "secondary": "", "status": "unresolved"})
    return pd.DataFrame(rows).fillna("")


def share(n: int, total: int) -> float | None:
    return 100 * n / total if total else None


def build_summary(
    final: pd.DataFrame, evidence: pd.DataFrame | None, sampling: dict, kappa: dict | None
) -> dict:
    coded = final[final["status"].isin(["single", "agreed", "adjudicated"])]
    n = len(coded)
    s: dict = {
        "sampling": sampling,
        "coding": {
            "sample_n": len(final),
            "coded_n": n,
            "status_counts": {k: int(v) for k, v in final["status"].value_counts().items()},
            "complete": n == len(final) and len(final) > 0,
        },
        "kappa": kappa,
        "table": {},
    }
    if n:
        t = {}
        for code in (*CODES, "new_code"):
            row = {o: int(((coded["primary"] == code) & (coded["outcome"] == o)).sum()) for o in OUTCOMES}
            row["total"] = sum(row.values())
            if row["total"]:
                t[code] = row
        s["table"] = t
        tot = {o: int((coded["outcome"] == o).sum()) for o in OUTCOMES}
        tot["total"] = n
        s["table_totals"] = tot
        cats = {"devops_gym": 0, "field_only": 0, "no_evidence": 0, "inductive": 0}
        for code, row in t.items():
            cats[category(code)] += row["total"]
        s["category_counts"] = cats
        s["category_share_pct"] = {k: share(v, n) for k, v in cats.items()}
        by_cat_outcome = {k: {o: 0 for o in OUTCOMES} for k in cats}
        for code, row in t.items():
            for o in OUTCOMES:
                by_cat_outcome[category(code)][o] += row[o]
        s["category_by_outcome"] = by_cat_outcome
        s["category_by_outcome_pct"] = {
            k: {o: share(v[o], tot[o]) for o in OUTCOMES} | {"total": share(sum(v.values()), n)}
            for k, v in by_cat_outcome.items()
        }
        s["table_pct"] = {
            code: {o: share(row[o], tot[o]) for o in OUTCOMES} | {"total": share(row["total"], n)}
            for code, row in t.items()
        }
        sec = Counter(c for c in coded["secondary"] if c)
        s["secondary_code_counts"] = dict(sec)
        s["by_agent"] = {a: int(v) for a, v in coded["agent"].value_counts().items()}
    if evidence is not None and len(evidence):
        ne = len(evidence)
        s["evidence"] = {
            "n": ne,
            "origin_graphql": int((evidence["evidence_origin"] == "graphql").sum()),
            "origin_raw_collection": int((evidence["evidence_origin"] == "raw_collection").sum()),
            **{
                f"with_{c[4:]}": int(evidence[c].astype(bool).sum())
                for c in evidence.columns
                if c.startswith("src_")
            },
            "with_any_evidence": int(evidence["evidence_any"].astype(bool).sum()),
            "share_with_log_pct": share(int(evidence["src_ci_log"].astype(bool).sum()), ne),
            "share_with_any_evidence_pct": share(int(evidence["evidence_any"].astype(bool).sum()), ne),
        }
    return s


def fmt(v, nd: int = 1) -> str:
    return NA if v is None else f"{v:.{nd}f}"


def write_outputs(s: dict, counts: dict) -> None:
    R.mkdir(parents=True, exist_ok=True)
    coded_n = s["coding"]["coded_n"]
    samp = s["sampling"]
    k = s.get("kappa") or {}
    ev = s.get("evidence")
    md = [
        "# RQ2: reasons for rejecting or revising agent build/CI PRs",
        "",
        "Generated by `analysis/rq2.py` from `data/analysis/rq2/` (frozen sample, evidence index, coder sheets).",
        "",
        "## Population and sample",
        "",
        f"- APRs in the RQ1 analysis set: {counts['apr_analysis_set']}; rejected (closed unmerged): {counts['rejected']}; revised (merged with CHANGES_REQUESTED or a follow-up commit touching build/CI): {counts['revised']} ({counts['revised_by_changes_requested']} by review, {counts['revised_by_buildci_followup']} by build/CI follow-up, {counts['revised_by_both']} by both); merged without revision (not in RQ2): {counts['merged_clean']}.",
        f"- Cochran n0 = {samp['cochran_n0']:.1f} ({s['params']['confidence_pct']}% confidence, {s['params']['margin_pct']}% margin); with finite-population correction the sample is {samp['sample_n']} of {samp['population_n']} PRs"
        + (" (whole population)." if samp["take_all"] else "."),
        f"- Calibration subset coded by both coders: {samp.get('calibration_n', 0)} PRs.",
        "",
    ]
    if ev:
        md += [
            "## Evidence",
            "",
            f"- Sampled PRs with an evidence record: {ev['n']} ({ev['origin_graphql']} from live GraphQL, {ev['origin_raw_collection']} from the collection records only).",
            f"- With reviewer or maintainer discussion: {ev['with_review_discussion']}; with CHANGES_REQUESTED: {ev['with_changes_requested']}; with follow-up commits: {ev['with_followup_commits']}; with failed checks: {ev['with_failed_checks']}; with check annotations: {ev['with_annotations']}.",
            f"- With archived CI-log evidence: {ev['with_ci_log']} ({fmt(ev['share_with_log_pct'])}%). With any evidence besides the description: {ev['with_any_evidence']} ({fmt(ev['share_with_any_evidence_pct'])}%).",
            "",
        ]
    md += ["## Inter-coder agreement (calibration subset)", ""]
    if k.get("n_pairs"):
        md += [
            f"- Cohen's kappa (primary code, {k['n_pairs']} PRs coded by both): {fmt(k['overall'], 2)}; percent agreement {fmt(k['percent_agreement_primary'])}%; threshold {k['kappa_min']}: {'reached' if k['passed'] else 'NOT reached'}.",
            "",
            "| Code | Coder A | Coder B | kappa |",
            "|---|---|---|---|",
        ]
        md += [
            f"| `{c}` | {v['n_a']} | {v['n_b']} | {fmt(v['kappa'], 2)} |" for c, v in k["per_code"].items()
        ]
    else:
        md += [f"{NA}: no calibration PRs coded by both coders yet."]
    md += ["", "## Reasons (final codes, primary code per PR)", ""]
    if coded_n and s["coding"]["complete"]:
        cs = s["category_share_pct"]
        md += [
            f"- Coded PRs: {coded_n} of {s['coding']['sample_n']}.",
            f"- Mapped to the three DevOps-Gym categories: {s['category_counts']['devops_gym']} ({fmt(cs['devops_gym'])}%); field-only reasons: {s['category_counts']['field_only']} ({fmt(cs['field_only'])}%); no evidence: {s['category_counts']['no_evidence']} ({fmt(cs['no_evidence'])}%); inductive new codes: {s['category_counts']['inductive']} ({fmt(cs['inductive'])}%).",
            "",
            "See `table_rq2.tex` (Table VI) for the split by outcome.",
        ]
    else:
        md += [
            f"{NA}: coding is not complete ({coded_n} of {s['coding']['sample_n']} PRs have a final code; status counts {s['coding']['status_counts']})."
        ]
    md += [
        "",
        "## Notes and limitations",
        "",
        "- The RQ2 population is operationalised from the paper text; choices beyond it are described in the module docstring of `analysis/rq2.py`.",
        "- Percentages are shares of coded sample PRs. Allocation is proportional by agent and outcome, so the unweighted sample shares estimate the population shares.",
        "- Archived CI logs exist only for failed PR-triggered runs that were downloaded before GitHub expired the logs; other PRs rely on review text, follow-up commits and check-run annotations.",
        "- Observational data and qualitative judgement: codes depend on the evidence visible in the API records.",
    ]
    (R / "rq2_report.md").write_text("\n".join(md) + "\n", "utf-8")
    (R / "table_rq2.tex").write_text(table_tex(s), "utf-8")


def table_tex(s: dict) -> str:
    t, tot = s.get("table", {}), s.get("table_totals")

    def cell(n, denom):
        return f"{n} ({fmt(share(n, denom))}\\%)" if denom else NA

    def row(code, label, indent=True):
        r = t.get(code, {"rejected": 0, "revised": 0, "total": 0})
        cells = " & ".join(cell(r[o], tot[o]) if tot else NA for o in (*OUTCOMES, "total"))
        lead = "\\quad " if indent else ""
        return f"{lead}{label} & {cells} \\\\"

    def head(label, codes):
        vals = {o: sum(t.get(c, {}).get(o, 0) for c in codes) for o in (*OUTCOMES, "total")}
        cells = " & ".join(
            f"\\textbf{{{cell(vals[o], tot[o])}}}" if tot else NA for o in (*OUTCOMES, "total")
        )
        return f"\\textbf{{{label}}} & {cells} \\\\"

    lines = [head("DevOps-Gym Technical Failures", DEVOPS_GYM)]
    lines += [row(c, CODE_LABELS[c]) for c in DEVOPS_GYM]
    lines += ["\\midrule", head("Field-Only Reasons", FIELD_ONLY)]
    lines += [row(c, CODE_LABELS[c]) for c in FIELD_ONLY]
    lines += ["\\midrule", head("No Evidence", (NO_EVIDENCE,))]
    if "new_code" in t:
        lines += ["\\midrule", head("Inductive (new codes)", ("new_code",))]
    body = "\n".join(lines)
    n_r, n_v, n_t = (tot["rejected"], tot["revised"], tot["total"]) if tot else ("--", "--", "--")
    return f"""\\begin{{table}}[t]
\\centering
\\caption{{Reasons for Rejecting or Revising Agent Build/CI PRs (RQ2)}}
\\label{{tab:rq2}}
\\renewcommand{{\\arraystretch}}{{1.08}}
\\setlength{{\\tabcolsep}}{{4pt}}
\\begin{{tabular}}{{@{{}}p{{3.9cm}}ccc@{{}}}}
\\toprule
\\textbf{{Category / Sub-code}} & \\textbf{{Rejected}} & \\textbf{{Revised}} & \\textbf{{Total}} \\\\
 & \\textbf{{$n$ (\\%)}} & \\textbf{{$n$ (\\%)}} & \\textbf{{$n$ (\\%)}} \\\\
 & \\textbf{{($N={n_r}$)}} & \\textbf{{($N={n_v}$)}} & \\textbf{{($N={n_t}$)}} \\\\
\\midrule
{body}
\\bottomrule
\\end{{tabular}}
\\end{{table}}
"""


def _abs_numbers(x):
    """Absolute values of every number of the summary (the report prints a minus sign as text, e.g. -0.05)."""
    if isinstance(x, dict):
        return [_abs_numbers(v) for v in x.values()]
    if isinstance(x, list):
        return [_abs_numbers(v) for v in x]
    return abs(x) if isinstance(x, int | float) and not isinstance(x, bool) else None


def cmd_report() -> None:
    sampling_full = json.loads((D / "rq2_sampling.json").read_text("utf-8"))
    counts = sampling_full.pop("counts")
    final = final_codes()
    final.to_csv(D / "rq2_final_codes.csv", index=False)
    ev = pd.read_csv(D / "rq2_evidence_index.csv") if (D / "rq2_evidence_index.csv").exists() else None
    kappa = json.loads((D / "rq2_kappa.json").read_text("utf-8")) if (D / "rq2_kappa.json").exists() else None
    s = rq1._clean(build_summary(final, ev, sampling_full, kappa))
    s["population"] = counts
    s["params"] = {"confidence_pct": 95, "margin_pct": 5, "z": CFG["z"], "seed": config.SEED}
    R.mkdir(parents=True, exist_ok=True)
    (R / "rq2_summary.json").write_text(json.dumps(s, indent=2) + "\n", "utf-8")
    write_outputs(s, counts)
    for name in ("rq2_report.md", "table_rq2.tex"):
        missing = rq1.unexplained_numbers({"s": s, "abs": _abs_numbers(s)}, (R / name).read_text("utf-8"))
        if missing:
            raise SystemExit(f"numbers in {name} missing from rq2_summary.json: {missing}")
    print(json.dumps({"coding": s["coding"], "population": counts}))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("step", choices=["sample", "evidence", "sheets", "kappa", "report"])
    ap.add_argument("--force", action="store_true", help="sample/sheets: overwrite frozen files")
    ap.add_argument(
        "--offline", action="store_true", help="evidence: use only the collection records (no API)"
    )
    ap.add_argument("--limit", type=int, help="evidence: first N sampled PRs only (testing)")
    ap.add_argument("--refresh", action="store_true", help="evidence: refetch cached PRs")
    ap.add_argument(
        "--rest-annotations",
        action="store_true",
        help="evidence: fetch check-run annotations via REST (only after the CI-log download has finished)",
    )
    a = ap.parse_args()
    if a.step == "sample":
        cmd_sample(a.force)
    elif a.step == "evidence":
        cmd_evidence(
            fetch=not a.offline, limit=a.limit, rest_annotations=a.rest_annotations, refresh=a.refresh
        )
    elif a.step == "sheets":
        cmd_sheets(a.force)
    elif a.step == "kappa":
        cmd_kappa()
    else:
        cmd_report()


if __name__ == "__main__":
    main()
