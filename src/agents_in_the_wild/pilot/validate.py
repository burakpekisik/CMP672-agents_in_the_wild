"""T06: validation samples, git-vs-API cross-check and precision.

Usage: python -m agents_in_the_wild.pilot.validate   (or: make pilot-validate)

- 6.1 validation/pilot/apr_precision_sample.csv: PRECISION_SAMPLE random APRs with git marker evidence and
  read-only API evidence; `verdict` and `note` are filled in by hand and are never overwritten. When
  verdicts exist, apr_precision_result.json gets the precision with a Wilson 95% interval.
- 6.2 validation/pilot/crosscheck.csv: LEAKAGE_SAMPLE build/CI PRs (half APR, half HPR) compared with
  GET /pulls/{n} and /pulls/{n}/commits (cached in validation/pilot/api_cache/, ignored by git).
- 6.3 validation/pilot/mixed_sample.csv: up to 10 mixed PRs of subtype copilot_review_suggestion.
- reports/pilot/validation_report.md and validation/pilot/crosscheck_summary.json.
API calls are made only for sampled PRs.
"""

from __future__ import annotations

import json
import math
import re
import subprocess

import pandas as pd

from agents_in_the_wild import config
from agents_in_the_wild.common.markdown import md_table
from agents_in_the_wild.heuristics.agents import STRONG, default_markers
from agents_in_the_wild.pilot import verdict_sheets
from agents_in_the_wild.pilot.classify import WIN_END, WIN_START, refresh_markers, utc_date
from agents_in_the_wild.pilot.scan.scan_repo import SCAN_DIR, repo_slug

VAL = config.PILOT_VALIDATION
CACHE = VAL / "api_cache"
VERDICTS = ("agent", "not_agent", "unclear")
AGENT_FOOTERS = re.compile(
    r"Generated with \[?Claude Code|Co-authored-by: Claude|cursor\.com/agents|chatgpt\.com/codex|"
    r"devin\.ai|jules\.google|Copilot coding agent|copilot-swe-agent",
    re.IGNORECASE,
)


# --- API (read-only, cached) ------------------------------------------------------------
def gh_get(path: str, paginate: bool = False):
    cache = CACHE / (path.replace("/", "__") + ".json")
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8"))
    cmd = ["gh", "api", "-H", "Accept: application/vnd.github+json", path]
    if paginate:
        cmd += ["--paginate"]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if proc.returncode != 0:
        data = {"_error": proc.stderr.strip()[-300:]}
    elif paginate:  # pages are printed as consecutive JSON arrays
        data, dec, pos, text = [], json.JSONDecoder(), 0, proc.stdout.strip()
        while pos < len(text):
            page, pos = dec.raw_decode(text, pos)
            data.extend(page)
            while pos < len(text) and text[pos].isspace():
                pos += 1
    else:
        data = json.loads(proc.stdout)
    CACHE.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(data), encoding="utf-8")
    return data


def pull(repo: str, n: int) -> dict:
    return gh_get(f"repos/{repo}/pulls/{n}")


def pull_commits(repo: str, n: int):
    return gh_get(f"repos/{repo}/pulls/{n}/commits?per_page=100", paginate=True)


# --- helpers ------------------------------------------------------------------------------------
def load_git_prs(keys: set[tuple[str, int]]) -> dict[tuple[str, int], dict]:
    out = {}
    for repo in sorted({r for r, _ in keys}):
        owner, name = repo.split("/", 1)
        for line in (SCAN_DIR / f"{repo_slug(owner, name)}.jsonl").open(encoding="utf-8"):
            pr = json.loads(line)
            if (repo, pr["number"]) in keys:
                out[(repo, pr["number"])] = refresh_markers(pr)
    return out


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float] | None:
    if n == 0:
        return None
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return round(c - h, 4), round(c + h, 4)


def api_evidence(repo: str, n: int) -> dict:
    markers = default_markers()
    p = pull(repo, n)
    if "_error" in p:
        return {"api_error": p["_error"]}
    login = (p.get("user") or {}).get("login") or ""
    head_ref = (p.get("head") or {}).get("ref") or ""
    labels = [lb["name"] for lb in p.get("labels") or []]
    body = p.get("body") or ""
    acc = markers.account_for_login(login)
    return {
        "api_author_login": login,
        "api_author_is_agent": bool(acc and acc.tool_kind == "coding_agent"),
        "api_head_ref": head_ref,
        "api_head_ref_agent_prefix": "|".join(h.tool for h in markers.branch_hits(head_ref)),
        "api_labels": "|".join(labels),
        "api_agent_labels": "|".join(h.tool for lb in labels for h in markers.label_hits(lb)),
        "api_body_agent_footer": bool(AGENT_FOOTERS.search(body)),
        "api_state": p.get("state"),
        "api_merged": p.get("merged"),
        "api_draft": p.get("draft"),
        "api_created_at": p.get("created_at"),
        "api_base_ref": (p.get("base") or {}).get("ref"),
        "api_commits": p.get("commits"),
    }


def marker_evidence(pr: dict) -> str:
    parts = []
    if pr.get("own_branch"):
        parts += [f"branch:{pr['own_branch']}" for h in default_markers().branch_hits(pr["own_branch"])][:1]
    for c in pr["commits"]:
        hits = [h for h in c["marker_hits"] if h["level"] == STRONG]
        if hits:
            desc = ",".join(sorted({f"{h['tool']}/{h['field']}/{h['pattern']}" for h in hits}))
            sugg = " (copilot_review_suggestion)" if c["copilot_review_suggestion"] else ""
            parts.append(f"{c['sha'][:10]}:{desc}{sugg}")
    return "; ".join(parts)


# --- 6.1 / 6.3 samples ------------------------------------------------------------------------
def _sample_row(r, git_prs) -> dict:
    pr = git_prs[(r.repo, r.number)]
    return {
        "pr_url": r.pr_url,
        "repo": r.repo,
        "number": r.number,
        "agent_tool": r.agent_tool,
        "label": r.label,
        "marker_evidence": marker_evidence(pr),
        **api_evidence(r.repo, r.number),
        "verdict": "",
        "note": "",
    }


def manual_sample(df: pd.DataFrame, k: int, path, git_prs) -> tuple[pd.DataFrame, bool]:
    """Draw a manual verdict sheet once; later runs keep it and its verdicts. Returns (sheet, changed).

    If the population changes (a rule fix), PRs that left it move to `<name>_dropped.csv` (with their verdicts
    and the reason) and the sheet is topped up to k with the next PRs of the seeded order; verdicts of the kept
    PRs are never touched.
    """
    if not path.exists():
        sample = df.sample(n=min(k, len(df)), random_state=config.SEED) if len(df) else df
        out = pd.DataFrame([_sample_row(r, git_prs) for r in sample.itertuples()])
        out.to_csv(path, index=False)
        return out, True
    cur = pd.read_csv(path, dtype={"verdict": str, "note": str})
    population = set(df["pr_url"])
    left = cur[~cur["pr_url"].isin(population)]
    if left.empty and len(cur) >= min(k, len(df)):
        return cur, False
    dropped_path = path.with_name(path.stem + "_dropped.csv")
    if len(left):
        left = left.assign(
            dropped_on=str(pd.Timestamp.now("UTC").date()),
            dropped_reason="no longer in the sampled population after a rule change",
        )
        old = pd.read_csv(dropped_path) if dropped_path.exists() else pd.DataFrame()
        pd.concat([old, left], ignore_index=True).to_csv(dropped_path, index=False)
    kept = cur[cur["pr_url"].isin(population)]
    used = set(cur["pr_url"]) | (set(pd.read_csv(dropped_path)["pr_url"]) if dropped_path.exists() else set())
    order = df.sample(frac=1, random_state=config.SEED)
    extra = order[~order["pr_url"].isin(used)].head(max(0, k - len(kept)))
    added = pd.DataFrame([_sample_row(r, git_prs) for r in extra.itertuples()])
    out = pd.concat([kept, added], ignore_index=True)
    out.to_csv(path, index=False)
    print(f"{path.name}: dropped {len(left)}, added {len(added)} (seeded top-up)")
    return out, True


def precision(sample: pd.DataFrame) -> dict:
    v = sample["verdict"].astype("string").fillna("").str.strip().str.lower()
    bad = sorted(set(v) - set(VERDICTS) - {""})
    agent, not_agent, unclear, empty = (int((v == x).sum()) for x in ("agent", "not_agent", "unclear", ""))
    n = agent + not_agent
    notes = sample["note"].astype("string").fillna("") if "note" in sample else pd.Series(dtype="string")
    by_claude = int(notes.str.startswith(("Pre-filled by Claude", "Researched by Claude")).sum())
    res = {
        "verdicts_by_claude": by_claude,
        "sample_size": len(sample),
        "agent": agent,
        "not_agent": not_agent,
        "unclear": unclear,
        "missing_verdicts": empty,
        "invalid_verdicts": bad,
    }
    if empty or bad or n == 0:
        res.update(status="pending manual verdicts", precision=None, ci95=None, n=n)
    else:
        res.update(status="complete", precision=round(agent / n, 4), ci95=wilson(agent, n), n=n)
    return res


# --- 6.2 cross-check -------------------------------------------------------------------------
def crosscheck(prs: pd.DataFrame, git_prs: dict, default_branches: dict) -> pd.DataFrame:
    rows = []
    for r in prs.itertuples():
        g = git_prs[(r.repo, r.number)]
        ev = api_evidence(r.repo, r.number)
        commits = pull_commits(r.repo, r.number)
        api_shas = [c["sha"] for c in commits] if isinstance(commits, list) else None
        own = [c["sha"] for c in g["commits"]]
        row = {
            "pr_url": r.pr_url,
            "repo": r.repo,
            "number": r.number,
            "git_label": r.label,
            "range_base": g["range_base"],
            "git_commits": len(own),
            "naive_commit_count": g["naive_commit_count"],
            **ev,
        }
        if api_shas is not None:
            api_set, own_set = set(api_shas), set(own)
            row.update(
                api_commit_list=len(api_shas),
                api_list_capped=len(api_shas) >= 250,
                safe_extra=len(own_set - api_set),
                safe_missing=len(api_set - own_set),
                naive_extra=max(0, g["naive_commit_count"] - len(api_shas)),
                naive_missing=max(0, len(api_shas) - g["naive_commit_count"]),
            )
        d_git = utc_date(g["first_commit_author_date"])
        d_api = utc_date(ev.get("api_created_at"))
        row.update(
            git_first_commit_date=str(d_git),
            git_in_window=bool(d_git and WIN_START <= d_git <= WIN_END),
            api_in_window=bool(d_api and WIN_START <= d_api <= WIN_END),
            created_minus_first_commit_days=(d_api - d_git).days if d_api and d_git else None,
            has_merge_ref=g["has_merge_ref"],
            merged_proxy=g["merged_proxy"],
            base_not_default=(
                ev.get("api_base_ref") is not None and ev.get("api_base_ref") != default_branches[r.repo]
            ),
            pr_level_marker_missed=r.label in ("hpr", "mixed")
            and bool(
                ev.get("api_author_is_agent")
                or ev.get("api_head_ref_agent_prefix")
                or ev.get("api_agent_labels")
                or ev.get("api_body_agent_footer")
            ),
        )
        rows.append(row)
    return pd.DataFrame(rows)


def crosscheck_sample(apr: pd.DataFrame, hpr: pd.DataFrame) -> pd.DataFrame:
    """LEAKAGE_SAMPLE/2 APRs and HPRs, frozen in crosscheck_sample.csv once drawn.

    A later rule change must not redraw the whole sample: PRs keep their place while they keep their label;
    only PRs that changed label are replaced, by the next PRs of the seeded order.
    """
    path, half = VAL / "crosscheck_sample.csv", config.LEAKAGE_SAMPLE // 2
    frozen = pd.read_csv(path) if path.exists() else pd.DataFrame(columns=["pr_url", "label"])
    parts = []
    for label, pop in (("apr", apr), ("hpr", hpr)):
        keep = pop[pop["pr_url"].isin(frozen.loc[frozen["label"] == label, "pr_url"])]
        if frozen.empty:
            keep = pop.sample(n=min(half, len(pop)), random_state=config.SEED)
        order = pop.sample(frac=1, random_state=config.SEED)
        extra = order[~order["pr_url"].isin(frozen["pr_url"]) & ~order["pr_url"].isin(keep["pr_url"])]
        parts.append(pd.concat([keep, extra.head(max(0, half - len(keep)))]).assign(label=label))
    cross = pd.concat(parts)
    cross[["pr_url", "label"]].to_csv(path, index=False)
    return cross


def share(s: pd.Series) -> float | None:
    s = s.dropna()
    return round(float(s.mean()), 4) if len(s) else None


def summarize(cc: pd.DataFrame) -> dict:
    ok = cc[cc.get("api_commit_list").notna()] if "api_commit_list" in cc else cc.iloc[0:0]
    return {
        "n": len(cc),
        "n_apr": int((cc["git_label"] == "apr").sum()),
        "n_hpr": int((cc["git_label"] == "hpr").sum()),
        "api_errors": int(cc.get("api_error", pd.Series(dtype=object)).notna().sum()),
        "leakage_share_safe": share(ok["safe_extra"] > 0),
        "leakage_share_naive": share(ok["naive_extra"] > 0),
        "missing_share_safe": share(ok["safe_missing"] > 0),
        "missing_share_naive": share(ok["naive_missing"] > 0),
        "exact_match_share_safe": share((ok["safe_extra"] == 0) & (ok["safe_missing"] == 0)),
        "api_list_capped": int(ok["api_list_capped"].sum()),
        "state_closed_share": share(cc["api_state"] == "closed"),
        "merged_proxy_agreement": share(cc["merged_proxy"] == cc["api_merged"].astype("boolean")),
        "merged_proxy_true_pos": int(((cc["merged_proxy"]) & (cc["api_merged"] == True)).sum()),  # noqa: E712
        "merged_proxy_false_pos": int(((cc["merged_proxy"]) & (cc["api_merged"] == False)).sum()),  # noqa: E712
        "merged_proxy_false_neg": int(((~cc["merged_proxy"]) & (cc["api_merged"] == True)).sum()),  # noqa: E712
        "merged_proxy_false_neg_non_default_base": int(
            ((~cc["merged_proxy"]) & (cc["api_merged"] == True) & cc["base_not_default"]).sum()  # noqa: E712
        ),
        "naive_missing_merge_parent": int(
            ((ok["naive_missing"] > 0) & (ok["range_base"] == "merge_parent")).sum()
        ),
        "naive_missing_n": int((ok["naive_missing"] > 0).sum()),
        "in_window_share_git": share(cc["git_in_window"]),
        "in_window_share_api": share(cc["api_in_window"]),
        "window_agreement": share(cc["git_in_window"] == cc["api_in_window"]),
        "median_created_minus_first_commit_days": (
            float(cc["created_minus_first_commit_days"].median())
            if cc["created_minus_first_commit_days"].notna().any()
            else None
        ),
        "draft_share": share(cc["api_draft"].astype("boolean")),
        "base_not_default_share": share(cc["base_not_default"]),
        "pr_level_marker_missed": int(cc["pr_level_marker_missed"].sum()),
        "pr_level_marker_missed_hpr": int((cc["pr_level_marker_missed"] & (cc["git_label"] == "hpr")).sum()),
        "pr_level_marker_missed_mixed": int(
            (cc["pr_level_marker_missed"] & (cc["git_label"] == "mixed")).sum()
        ),
    }


# --- report ------------------------------------------------------------------------------------------
def fmt(x) -> str:
    if x is None:
        return "NOT AVAILABLE"
    if isinstance(x, float):
        return f"{x:.1%}" if 0 <= x <= 1 else f"{x:g}"
    return str(x)


def write_report(
    prec: dict, cs: dict, mixed_all: int, mixed_s: pd.DataFrame, cc: pd.DataFrame, prec_sample: pd.DataFrame
) -> None:
    mres = precision(mixed_s)
    prec_repos = ", ".join(f"{r} ({n})" for r, n in prec_sample["repo"].value_counts().items())
    p_line = (
        f"**{prec['precision']:.1%}** (Wilson 95% CI {prec['ci95'][0]:.1%}–{prec['ci95'][1]:.1%}), "
        f"n = {prec['n']} (agent {prec['agent']}, not_agent {prec['not_agent']}); unclear {prec['unclear']}. {prec['verdicts_by_claude']} of the {prec['sample_size']} verdicts were pre-filled by Claude from API evidence (author account and head branch) instead of opening the PR; see the Note column"
        if prec["status"] == "complete"
        else f"**pending manual verdicts** ({prec['missing_verdicts']} of {prec['sample_size']} rows without a "
        f"verdict; fill them in `validation/pilot/apr_precision_sample.xlsx`)"
    )
    missed = cc[cc["pr_level_marker_missed"]][
        [
            "pr_url",
            "git_label",
            "api_author_login",
            "api_head_ref",
            "api_agent_labels",
            "api_body_agent_footer",
        ]
    ]
    leak_ex = cc[cc["safe_extra"].fillna(0) > 0][
        [
            "pr_url",
            "git_label",
            "range_base",
            "git_commits",
            "api_commit_list",
            "safe_extra",
            "safe_missing",
            "base_not_default",
        ]
    ]
    md = f"""# Pilot validation report (T06)

All numbers are computed by `python -m agents_in_the_wild.pilot.validate` from `data/pilot/` and
`validation/pilot/`. API calls were made only for the sampled PRs (read-only, cached in
`validation/pilot/api_cache/`).

## 6.1 APR precision (manual)

Sample: {prec["sample_size"]} APRs drawn with seed {config.SEED} (`validation/pilot/apr_precision_sample.csv`).
The sample mirrors the APR population, which is concentrated in few repositories; repositories in the sample:
{prec_repos}.

Precision = agent / (agent + not_agent): {p_line}.

## 6.2 Git vs. API cross-check

Sample: {cs["n"]} in-scope build/CI PRs ({cs["n_apr"]} APR, {cs["n_hpr"]} HPR; seed {config.SEED};
`validation/pilot/crosscheck.csv`). API errors: {cs["api_errors"]}.

### Commit range

| Range | PRs with extra (leaked) commits | PRs with missing commits |
|---|---|---|
| Leakage-safe (`own`) | {fmt(cs["leakage_share_safe"])} | {fmt(cs["missing_share_safe"])} |
| Naive (`H --not default tip`, size only) | {fmt(cs["leakage_share_naive"])} | {fmt(cs["missing_share_naive"])} |

Exact commit-set match of the leakage-safe range: {fmt(cs["exact_match_share_safe"])}.
PRs whose API commit list hit the 250-commit cap: {cs["api_list_capped"]}.
For the naive range only the size is known, so "extra" means more commits than the API lists.

### State proxies

| Check | Value |
|---|---|
| API `state = closed` among PRs without a merge ref | {fmt(cs["state_closed_share"])} |
| `merged_proxy` agrees with API `merged` | {fmt(cs["merged_proxy_agreement"])} (TP {cs["merged_proxy_true_pos"]}, FP {cs["merged_proxy_false_pos"]}, FN {cs["merged_proxy_false_neg"]}, of which {cs["merged_proxy_false_neg_non_default_base"]} merged into a non-default branch) |
| Inside the study window by first commit author date (git) | {fmt(cs["in_window_share_git"])} |
| Inside the study window by API `created_at` | {fmt(cs["in_window_share_api"])} |
| Agreement of the two window decisions | {fmt(cs["window_agreement"])} |
| Median days from first commit to PR creation | {days(cs["median_created_minus_first_commit_days"])} |
| Draft PRs (not visible in git) | {fmt(cs["draft_share"])} |
| Base branch is not the default branch | {fmt(cs["base_not_default_share"])} |

### PR-level agent markers missed by git

PRs labelled HPR or mixed by git whose API data show an agent author account, an agent head-ref prefix,
an agent label or an agent footer in the body: **{cs["pr_level_marker_missed"]}**
(HPR {cs["pr_level_marker_missed_hpr"]}, mixed {cs["pr_level_marker_missed_mixed"]}).

{md_table(missed) if len(missed) else "None in the sample."}

## 6.3 Mixed PRs from Copilot review suggestions

Mixed PRs of subtype `copilot_review_suggestion` among in-scope build/CI PRs: **{mixed_all}**;
{len(mixed_s)} sampled into `validation/pilot/mixed_sample.xlsx` for manual confirmation
(PRs that left the population after the Q7 rule fix are kept in `validation/pilot/mixed_sample_dropped.csv`).
Verdicts: not_agent (human PR, mixed label confirmed) {mres["not_agent"]}, agent {mres["agent"]}, unclear {mres["unclear"]},
missing {mres["missing_verdicts"]}; {mres["verdicts_by_claude"]} of them were filled in by Claude from git and API evidence (see the Note column).

## Slide 13 insights

**Squash-merge leakage.** {leakage_paragraph(cs, leak_ex)}

**Reviewer-suggestion noise.** {suggestion_paragraph(mixed_all, cs)}

## Limitations

Git cannot see: PR author account, title/body, labels, draft state, open/closed state, base branch, CI results,
reviews and comments. Branch names are visible only when the PR's head branch still exists in the repository.
Stars and language are read at collection time, not at PR time. The pilot's counts are a feasibility estimate;
the final sample is collected through the API. The cross-check sample is small; shares are indicative only.
"""
    out = config.PILOT_REPORTS / "validation_report.md"
    out.write_text(md, encoding="utf-8")


def days(x) -> str:
    return "NOT AVAILABLE" if x is None else f"{x:g}"


def leakage_paragraph(cs: dict, leak_ex: pd.DataFrame) -> str:
    if cs["leakage_share_naive"] is None:
        return "NOT AVAILABLE (no API commit lists)."
    s = (
        f"With the naive range (PR head minus the default-branch tip), {fmt(cs['leakage_share_naive'])} of the "
        f"sampled PRs contain more commits than the API lists; with the leakage-safe range (also excluding other "
        f"branch tips and earlier PR heads, and using the pre-merge target state for merged PRs) the share is "
        f"{fmt(cs['leakage_share_safe'])}. The naive range also misses commits in "
        f"{fmt(cs['missing_share_naive'])} of the PRs ({cs['naive_missing_merge_parent']} of these "
        f"{cs['naive_missing_n']} are merge-committed PRs whose head is already on the default branch, giving an "
        f"empty naive range), versus {fmt(cs['missing_share_safe'])} for the leakage-safe range."
    )
    if len(leak_ex):
        nb = int(leak_ex["base_not_default"].sum())
        s += (
            f" {len(leak_ex)} PR(s) still show extra commits with the leakage-safe range; {nb} of them target a "
            f"branch other than the default branch, which git cannot see (`validation/pilot/crosscheck.csv`)."
        )
    return s


def suggestion_paragraph(mixed_all: int, cs: dict) -> str:
    return (
        f"{mixed_all} in-scope build/CI PRs carry a Copilot co-author trailer only through accepted review "
        f'suggestions (`Apply suggestion…` commits, and "Update <file>" or "Potential fix for pull request '
        f'finding" commits co-authored by the Copilot code-review identity; open question Q7). Counting such commits as agent markers would turn these '
        f"human-authored PRs into agent PRs; the pilot labels them mixed and excludes them from both groups. "
        f"The manual sample in `validation/pilot/mixed_sample.xlsx` confirms or refutes this reading."
    )


def main() -> None:
    VAL.mkdir(parents=True, exist_ok=True)
    prs = pd.read_csv(config.PILOT_PROCESSED / "pr_classified.csv.gz", low_memory=False)
    ins = prs[prs["in_scope"]].copy()
    order = pd.read_csv(config.PILOT_PROCESSED / "pilot_order.csv")
    default_branches = {f"{r.owner}/{r.name}": r.default_branch for r in order.itertuples()}

    apr = ins[ins["label"] == "apr"]
    hpr = ins[ins["label"] == "hpr"]
    mixed_sugg = ins[(ins["label"] == "mixed") & (ins["mixed_subtype"] == "copilot_review_suggestion")]
    cross = crosscheck_sample(apr, hpr)
    need = {(r.repo, r.number) for df in (apr, mixed_sugg, cross) for r in df.itertuples()}
    git_prs = load_git_prs(need)

    # verdicts are edited in the .xlsx next to each CSV: copy them in before the samples are (re)checked
    for csv_path in verdict_sheets.sample_csvs():
        counts = verdict_sheets.import_verdicts(csv_path)
        if counts is not None:
            print(f"imported verdicts from {csv_path.with_suffix('.xlsx').name}: {counts}")
    samples = {
        "apr_precision_sample.csv": manual_sample(
            apr, config.PRECISION_SAMPLE, VAL / "apr_precision_sample.csv", git_prs
        ),
        "mixed_sample.csv": manual_sample(mixed_sugg, 10, VAL / "mixed_sample.csv", git_prs),
    }
    for name, (_, changed) in samples.items():
        verdict_sheets.export(
            VAL / name, force=changed
        )  # rebuild the workbook (with verdicts) if rows changed
    prec_sample = pd.read_csv(VAL / "apr_precision_sample.csv")
    mixed_s = pd.read_csv(VAL / "mixed_sample.csv")
    prec = precision(prec_sample)
    (VAL / "apr_precision_result.json").write_text(json.dumps(prec, indent=2) + "\n", encoding="utf-8")

    cc = crosscheck(cross, git_prs, default_branches)
    cc.to_csv(VAL / "crosscheck.csv", index=False)
    cs = summarize(cc)
    (VAL / "crosscheck_summary.json").write_text(json.dumps(cs, indent=2) + "\n", encoding="utf-8")
    write_report(prec, cs, len(mixed_sugg), mixed_s, cc, prec_sample)
    print(json.dumps({"precision": prec, "crosscheck": cs}, indent=1))


if __name__ == "__main__":
    main()
