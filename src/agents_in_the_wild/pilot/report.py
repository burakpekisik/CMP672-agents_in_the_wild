"""T07: pilot summary, report, eligibility curve and paper paragraph — regenerated from data only.

Usage: python -m agents_in_the_wild.pilot.report   (or: make pilot-report)

Outputs (reports/pilot/)
  pilot_summary.json          every number the slides and the paper need
  pilot_report.md             slide fill-in table, funnel, counts, curve, validation, sensitivity, limitations
  figures/eligibility_curve.png
  paper_pilot_paragraph.md    paragraph for the paper's "Pilot and Feasibility" section
Every number in the Markdown files is read from pilot_summary.json.
"""

from __future__ import annotations

import datetime as dt
import json
import re

import pandas as pd

from agents_in_the_wild import config
from agents_in_the_wild.common.markdown import md_table

P, V, R = config.PILOT_PROCESSED, config.PILOT_VALIDATION, config.PILOT_REPORTS
NA = "NOT AVAILABLE"


def _read_json(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def build_summary() -> dict:
    funnel = _read_json(P / "funnel.json")
    log = pd.read_csv(config.PILOT_RAW / "scan_log.csv")
    prs = pd.read_csv(P / "pr_classified.csv.gz", low_memory=False)
    summ = pd.read_csv(P / "repo_summary.csv")
    curve = pd.read_csv(P / "eligibility_curve.csv")
    by_agent = pd.read_csv(P / "apr_by_agent.csv")
    filters = pd.read_csv(P / "filter_counts.csv")
    prec = _read_json(V / "apr_precision_result.json")
    cross = _read_json(V / "crosscheck_summary.json")
    th = config.APR_COMMIT_THRESHOLD
    alt = [t for t in config.APR_COMMIT_THRESHOLDS if t != th][0]

    ins = prs[prs["in_scope"]]
    lab = ins["label"]
    by_cat = {
        lbl: {c: int(n) for c, n in ins[lab == lbl]["change_category"].value_counts().items()}
        for lbl in ["apr", "hpr", "mixed", "bot", "review_assistant"]
    }
    ext = ins[ins["extension_only"].astype(bool)]
    every25 = curve[(curve["repos_inspected"] % 25 == 0) | (curve.index == len(curve) - 1)]
    status_counts = {k: int(v) for k, v in log["status"].value_counts().items()}
    prec_done = bool(prec and prec.get("status") == "complete")
    apr_per_repo = ins[lab == "apr"].groupby("repo").size().sort_values(ascending=False)
    elig = summ[summ["eligible"]]
    has_apr = len(apr_per_repo) > 0
    concentration = {
        "repos_with_apr": len(apr_per_repo),
        "top_repo": apr_per_repo.index[0] if has_apr else None,
        "top_repo_apr": int(apr_per_repo.iloc[0]) if has_apr else 0,
        "top_repo_share": round(float(apr_per_repo.iloc[0] / apr_per_repo.sum()), 4) if has_apr else None,
        "top10_share": round(float(apr_per_repo.head(10).sum() / apr_per_repo.sum()), 4) if has_apr else None,
        "apr_excluding_top_repo": int(apr_per_repo.iloc[1:].sum()),
        "eligible_median_apr": float(elig["apr"].median()) if len(elig) else None,
        "eligible_median_hpr": float(elig["hpr"].median()) if len(elig) else None,
    }

    return {
        "run": {
            "date": dt.date.today().isoformat(),
            "agent_mining_commit": config.AGENT_MINING_COMMIT,
            "seed": config.SEED,
            "pilot_n": config.PILOT_N,
            "apr_threshold": th,
            "window": [config.WINDOW_START, config.WINDOW_END],
            "metadata_collected": [funnel["metadata_collected_from"], funnel["metadata_collected_to"]],
            "scan_collected": [str(log_dates(log)[0]), str(log_dates(log)[1])],
        },
        "funnel": {
            k: funnel[k]
            for k in [
                "listed",
                "unique",
                "reachable",
                "java_or_go",
                "not_fork",
                "not_archived",
                "stars_ge_10",
                "java_go_selected",
                "selected_java",
                "selected_go",
            ]
        }
        | {
            "renamed": funnel["renamed"],
            "resolved_duplicates": funnel["resolved_duplicates"],
            "unreachable": funnel["unique"] - funnel["reachable"] - funnel["resolved_duplicates"],
            "selected_without_root_build_file": funnel["selected_without_root_build_file"],
        },
        "scan": {
            "repos_attempted": len(log),
            "repos_ok": status_counts.get("ok", 0),
            "repos_failed": len(log) - status_counts.get("ok", 0),
            "by_status": status_counts,
            "prs_scanned": len(prs),
            "repos_ok_without_pr_refs": int((log[log["status"] == "ok"]["pr_refs"] == 0).sum()),
        },
        "filters": {
            r.filter: {"removed": int(r.removed), "remaining": int(r.remaining)} for r in filters.itertuples()
        },
        "prs": {
            "in_scope": len(ins),
            "apr_build_ci": int((lab == "apr").sum()),
            "hpr_build_ci": int((lab == "hpr").sum()),
            "mixed": int((lab == "mixed").sum()),
            "mixed_copilot_suggestion": int((ins["mixed_subtype"] == "copilot_review_suggestion").sum()),
            "bot": int((lab == "bot").sum()),
            "review_assistant": int((lab == "review_assistant").sum()),
            f"apr_build_ci_{alt}": int((ins[f"label_{alt}"] == "apr").sum()),
            f"hpr_build_ci_{alt}": int((ins[f"label_{alt}"] == "hpr").sum()),
            "hpr_with_weak_marker": int(
                ((lab == "hpr") & ins["weak_marker"].fillna(False).astype(bool)).sum()
            ),
            "extension_only": len(ext),
            "extension_only_apr": int((ext["label"] == "apr").sum()),
            "extension_only_hpr": int((ext["label"] == "hpr").sum()),
            "apr_truncated_history": int(((lab == "apr") & ins["truncated"].astype(bool)).sum()),
            "hpr_truncated_history": int(((lab == "hpr") & ins["truncated"].astype(bool)).sum()),
            "apr_by_basis": {k: int(v) for k, v in ins[lab == "apr"]["apr_basis"].value_counts().items()},
            "by_category": by_cat,
            "apr_by_agent": {
                r.agent_tool: int(r.apr) for r in by_agent[by_agent["threshold"] == th].itertuples()
            },
            "apr_concentration": concentration,
        },
        "eligibility": {
            "repos_inspected": len(summ),
            "eligible": int(summ["eligible"].sum()),
            f"eligible_{alt}": int(summ[f"eligible_{alt}"].sum()),
            "eligible_build_only": int(summ["eligible_build_only"].sum()),
            "eligible_ci_only": int(summ["eligible_ci_only"].sum()),
            "repos_with_any_apr": int((summ["apr"] > 0).sum()),
            "repos_with_any_hpr": int((summ["hpr"] > 0).sum()),
            "curve_file": "data/pilot/processed/eligibility_curve.csv",
            "curve_every_25": [
                {"repos_inspected": int(r.repos_inspected), "eligible_so_far": int(r.eligible_so_far)}
                for r in every25.itertuples()
            ],
        },
        "validation": {
            "apr_precision": prec["precision"] if prec_done else None,
            "apr_precision_ci95": prec["ci95"] if prec_done else None,
            "precision_n": prec["n"] if prec else 0,
            "precision_status": prec["status"] if prec else "not run",
            "precision_sample_size": prec["sample_size"] if prec else 0,
            "precision_unclear": prec["unclear"] if prec else None,
            "leakage_share_safe": cross["leakage_share_safe"] if cross else None,
            "leakage_share_naive": cross["leakage_share_naive"] if cross else None,
            "crosscheck": cross,
        },
        "null_reasons": {
            "validation.apr_precision": None
            if prec_done
            else "manual verdicts in validation/pilot/apr_precision_sample.csv are not filled in yet",
        },
    }


def log_dates(log: pd.DataFrame):
    files = [config.PILOT_RAW / "pr_scan" / f"{r.replace('/', '__')}.status.json" for r in log["repo"]]
    ds = [json.loads(f.read_text())["scanned_at"] for f in files if f.exists()]
    return (min(ds)[:10], max(ds)[:10]) if ds else (None, None)


# --- figure -----------------------------------------------------------------------------------
def plot_curve(curve: pd.DataFrame, s: dict) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    surface, ink, ink2, grid, blue = "#fcfcfb", "#0b0b0b", "#52514e", "#e6e5e1", "#2a78d6"
    fig, ax = plt.subplots(figsize=(7, 3.6), dpi=200)
    fig.patch.set_facecolor(surface)
    ax.set_facecolor(surface)
    ax.step(curve["repos_inspected"], curve["eligible_so_far"], where="post", color=blue, linewidth=2)
    last = curve.iloc[-1]
    ax.plot(
        [last["repos_inspected"]],
        [last["eligible_so_far"]],
        "o",
        color=blue,
        markersize=6,
        markeredgecolor=surface,
        markeredgewidth=2,
    )
    ax.annotate(
        f"{int(last['eligible_so_far'])} eligible",
        (last["repos_inspected"], last["eligible_so_far"]),
        textcoords="offset points",
        xytext=(-6, 8),
        ha="right",
        color=ink,
        fontsize=9,
    )
    ax.set_title(
        f"Eligible repositories (≥{config.MIN_APR} APR & ≥{config.MIN_HPR} HPR build/CI PRs) "
        "by repositories inspected",
        loc="left",
        color=ink,
        fontsize=10,
    )
    ax.set_xlabel("Repositories inspected (seeded random order, scan status ok)", color=ink2, fontsize=9)
    ax.set_ylabel("Eligible so far", color=ink2, fontsize=9)
    ax.grid(axis="y", color=grid, linewidth=1)
    ax.set_axisbelow(True)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(grid)
    ax.tick_params(colors=ink2, labelsize=8, length=0)
    ax.set_xlim(0, max(1, int(last["repos_inspected"])) * 1.02)
    ax.set_ylim(0, max(1, int(last["eligible_so_far"])) * 1.15)
    fig.tight_layout()
    out = R / "figures" / "eligibility_curve.png"
    fig.savefig(out, facecolor=surface)
    plt.close(fig)


# --- markdown ---------------------------------------------------------------------------------
def pct(x) -> str:
    return NA if x is None else f"{x:.1%}"


def write_report(s: dict) -> None:
    f, sc, p, e, v = s["funnel"], s["scan"], s["prs"], s["eligibility"], s["validation"]
    alt = [t for t in config.APR_COMMIT_THRESHOLDS if t != config.APR_COMMIT_THRESHOLD][0]
    prec_txt = (
        pct(v["apr_precision"]) if v["apr_precision"] is not None else f"{NA} (pending manual verdicts)"
    )
    ci = v["apr_precision_ci95"]
    prec_ci = f"{pct(ci[0])}–{pct(ci[1])}" if ci else NA
    prec_phrase = (
        f"{pct(v['apr_precision'])} precision"
        if v["apr_precision"] is not None
        else "precision: pending manual verdicts"
    )
    slide2 = (
        f"Git Pilot: {p['apr_build_ci']:,} agent PRs & {p['hpr_build_ci']:,} human PRs across {e['eligible']} "
        f"eligible repos ({prec_phrase})."
    )
    slide13 = (
        f"{e['eligible']} repos in the first {e['repos_inspected']} inspected already meet the "
        f"{config.MIN_APR} APR & {config.MIN_HPR} HPR threshold."
    )
    fill = pd.DataFrame(
        [
            [
                "2, 13",
                "[X] Java/Go repos",
                f"{f['java_go_selected']:,}",
                "pilot_summary.json → funnel.java_go_selected",
            ],
            ["2, 13", "[X] pilot agent PRs (APRs)", p["apr_build_ci"], "prs.apr_build_ci"],
            ["2, 13", "[X] pilot human PRs (HPRs)", p["hpr_build_ci"], "prs.hpr_build_ci"],
            ["2, 13", "[X]% verified APR precision", prec_txt, "validation.apr_precision"],
            [
                "2, 13, 18",
                "[X] eligible repos in the first [X] inspected",
                f"{e['eligible']} of {e['repos_inspected']}",
                "eligibility.eligible / eligibility.repos_inspected",
            ],
            ["10", "Funnel 10,278 → 1,269", f"{f['listed']:,} → {f['java_go_selected']:,}", "funnel"],
            [
                "13",
                "Squash-merge leakage",
                f"naive {pct(v['leakage_share_naive'])} vs. leakage-safe "
                f"{pct(v['leakage_share_safe'])} of sampled PRs",
                "validation_report.md",
            ],
            [
                "13",
                "Copilot-suggestion noise",
                f"{p['mixed_copilot_suggestion']} mixed PRs",
                "prs.mixed_copilot_suggestion",
            ],
        ],
        columns=["Slide", "Placeholder", "Value", "Source"],
    )

    funnel_tbl = pd.DataFrame(
        [
            [k, f"{f[k]:,}"]
            for k in [
                "listed",
                "unique",
                "reachable",
                "java_or_go",
                "not_fork",
                "not_archived",
                "stars_ge_10",
            ]
        ],
        columns=["Filter (in order)", "Repositories"],
    )
    filt_tbl = pd.DataFrame(
        [[k, d["removed"], d["remaining"]] for k, d in s["filters"].items()],
        columns=["Scope filter (in order)", "Removed", "Remaining"],
    )
    labels_tbl = pd.DataFrame(
        [
            [lbl, p[key], *(p["by_category"].get(lbl, {}).get(c, 0) for c in ("build", "ci", "both"))]
            for lbl, key in [
                ("apr", "apr_build_ci"),
                ("hpr", "hpr_build_ci"),
                ("mixed", "mixed"),
                ("bot", "bot"),
                ("review_assistant", "review_assistant"),
            ]
        ],
        columns=["Label", "PRs", "build", "ci", "both"],
    )
    agent_tbl = pd.DataFrame(
        sorted(p["apr_by_agent"].items(), key=lambda x: -x[1]), columns=["Agent tool", "APRs"]
    )
    curve_tbl = pd.DataFrame(e["curve_every_25"]).rename(
        columns={"repos_inspected": "Repos inspected", "eligible_so_far": "Eligible so far"}
    )
    cc = v["crosscheck"] or {}
    failed = ", ".join(f"{k} {n}" for k, n in sc["by_status"].items() if k != "ok") or "none"

    md = f"""# Git pilot report (T07)

Generated by `python -m agents_in_the_wild.pilot.report` on {s["run"]["date"]} from `data/pilot/` and
`validation/pilot/`; every number below is also in `reports/pilot/pilot_summary.json`.
Agent Mining Repository commit `{s["run"]["agent_mining_commit"]}`, seed {s["run"]["seed"]},
APR commit threshold `{s["run"]["apr_threshold"]}`, study window {s["run"]["window"][0]} – {s["run"]["window"][1]}.
Repository metadata collected {s["run"]["metadata_collected"][0][:10]}; git scan {s["run"]["scan_collected"][0]} – {s["run"]["scan_collected"][1]}.

## Slide fill-in

{md_table(fill)}

- **Slide 2:** "{slide2}"
- **Slide 13:** "{slide13}"
- **Slide 10:** the funnel ends at {f["java_go_selected"]:,} instead of 1,269 (see *Funnel*).

## Funnel (T02, slide 10)

{md_table(funnel_tbl)}

Selected: {f["selected_java"]:,} Java and {f["selected_go"]:,} Go repositories. {f["renamed"]:,} reachable repositories
were renamed since listing; {f["resolved_duplicates"]:,} listed names resolved to a repository already listed under
another name and were counted once; {f["unreachable"]:,} listed repositories no longer resolve. {f["selected_without_root_build_file"]:,}
selected repositories have no root build file (kept, as specified). Stars, language and archive state are read
at collection time, so the count differs from the slide's 1,269; the filters were not tuned to match it.

## Scan (T04)

{sc["repos_attempted"]} repositories attempted (first {config.PILOT_N} of the seeded order): {sc["repos_ok"]} ok, {sc["repos_failed"]} failed ({failed}).
{sc["repos_ok_without_pr_refs"]} ok repositories expose no PR refs. {sc["prs_scanned"]:,} PR records were extracted.

## Classification (T05)

{md_table(filt_tbl)}

{md_table(labels_tbl)}

Mixed PRs whose only agent trace is an accepted Copilot review suggestion: {p["mixed_copilot_suggestion"]}.
APR basis: {", ".join(f"{k} {n}" for k, n in p["apr_by_basis"].items()) or NA}.

### APR concentration

APRs come from {p["apr_concentration"]["repos_with_apr"]} repositories but are highly concentrated:
`{p["apr_concentration"]["top_repo"]}` alone contributes {p["apr_concentration"]["top_repo_apr"]:,} APRs
({pct(p["apr_concentration"]["top_repo_share"])}), the ten largest contributors {pct(p["apr_concentration"]["top10_share"])}.
Without the largest contributor there are {p["apr_concentration"]["apr_excluding_top_repo"]:,} APRs. In eligible repositories the median
is {p["apr_concentration"]["eligible_median_apr"]:g} APRs and {p["apr_concentration"]["eligible_median_hpr"]:g} HPRs per repository.
The final study should cap or weight per-repository contributions.

### APR by agent

{md_table(agent_tbl) if len(agent_tbl) else NA}

## Eligibility (slides 13, 18)

{e["eligible"]} of {e["repos_inspected"]} inspected repositories have at least {config.MIN_APR} APR and {config.MIN_HPR} HPR build/CI PRs
({e["repos_with_any_apr"]} have at least one APR, {e["repos_with_any_hpr"]} at least one HPR). Restricted to build-only PRs:
{e["eligible_build_only"]}; CI-only PRs: {e["eligible_ci_only"]}.

{md_table(curve_tbl)}

![Eligibility curve](figures/eligibility_curve.png)

## Validation (T06)

- APR precision: {prec_txt} (95% CI {prec_ci}; n = {v["precision_n"]} of a sample of {v["precision_sample_size"]}; status: {v["precision_status"]}).
- Commit-range leakage in the cross-check sample (n = {cc.get("n", NA)}): naive range {pct(v["leakage_share_naive"])},
  leakage-safe range {pct(v["leakage_share_safe"])}.
- Details: `reports/pilot/validation_report.md`.

## Sensitivity

| Variant | Value |
|---|---|
| APR under `{alt}` | {p[f"apr_build_ci_{alt}"]:,} (HPR {p[f"hpr_build_ci_{alt}"]:,}); eligible repos {e[f"eligible_{alt}"]} |
| HPRs with a weak (name-only) agent marker | {p["hpr_with_weak_marker"]} |
| PRs qualifying only through extension patterns | {p["extension_only"]:,} (APR {p["extension_only_apr"]}, HPR {p["extension_only_hpr"]}) |
| Review-assistant PRs (not counted as APR) | {p["review_assistant"]} |
| PRs whose own range reaches the shallow history limit | APR {p["apr_truncated_history"]}, HPR {p["hpr_truncated_history"]} |

## Limitations

Git cannot see: PR author account, title/body, labels, draft state, open/closed state, base branch, CI results,
reviews and comments. Branch names are visible only when the PR's head branch still exists in the repository.
Stars and language are read at collection time, not at PR time. The pilot's counts are a feasibility estimate;
the final sample is collected through the API.

## Deviations from the paper's definitions

1. **PR creation date** is approximated by the author date of the PR's first own commit; **closed state** by
   the absence of a `refs/pull/<n>/merge` ref (both validated in T06).
2. **PR-level markers** are limited to the head branch name, when the branch still exists; author accounts,
   labels and body footers are invisible to git.
3. **Commit range:** for PRs already reachable from the default branch (merge commits), the target-branch state
   just before the merge replaces the current default-branch tip, and branch tips or earlier PR heads that
   contain the PR head are not excluded (open question Q6).
4. **Review assistants** (CodeRabbit, Sourcery, DeepSource, Qodo, Sentry Seer, cubic, Gemini Code Assist,
   Copilot code review) are counted separately, not as APR (Q2, Q3, Q7); commits co-authored by the Copilot
   code-review identity count as accepted review suggestions, not only `Apply suggestion…` commits (Q7).
5. **Agent accounts** are strong markers only in their noreply-e-mail or `[bot]` forms; one-word logins only
   as `[bot]` (Q4). E-mails match exactly, not as substrings.
6. **Build/CI patterns** include small extensions (`.yaml` variants, `gradlew`, `mvnw.cmd`), reported separately.
7. **APR threshold** `gt_half` follows the paper; slide 11's `≥50%` is reported as a sensitivity (Q1).
"""
    (R / "pilot_report.md").write_text(md, encoding="utf-8")

    paragraph = f"""# Pilot and Feasibility (draft paragraph)

To assess feasibility before the full API-based collection, we ran a git-only pilot. From the
{f["listed"]:,} repositories in the Agent Mining Repository's list of projects with agent traces (commit
`{config.AGENT_MINING_COMMIT}`), {f["reachable"]:,} were still reachable, and {f["java_go_selected"]:,}
({f["selected_java"]:,} Java, {f["selected_go"]:,} Go) met our selection criteria (primary language Java or Go,
not a fork, not archived, at least {config.MIN_STARS} stars). We attempted {sc["repos_attempted"]} of them, drawn as a
seeded random sample (seed {config.SEED}) rather than the first ones in list order, and reconstructed every
pull request from its `refs/pull/*/head` ref; {sc["repos_ok"]} repositories were scanned completely
({sc["repos_failed"]} exceeded the time limit). Within the study window, we identified {p["apr_build_ci"]:,}
agent-authored and {p["hpr_build_ci"]:,} human-authored build/CI pull requests; {e["eligible"]} of the
{e["repos_inspected"]} scanned repositories already contain at least {config.MIN_APR} of each. Agent-authored pull
requests are, however, highly concentrated: one repository (`{p["apr_concentration"]["top_repo"]}`) contributes
{pct(p["apr_concentration"]["top_repo_share"])} of them, and the median eligible repository has
{p["apr_concentration"]["eligible_median_apr"]:g} agent-authored and {p["apr_concentration"]["eligible_median_hpr"]:g}
human-authored build/CI pull requests, so the main study must limit per-repository contributions.
{precision_sentence(v)} The pilot exposed two pitfalls. First, deriving a pull request's commits as its head
minus the current default branch leaks commits of earlier squash-merged pull requests and long-lived branches
({pct(v["leakage_share_naive"])} of a cross-checked sample of {cc.get("n", NA)} pull requests, versus
{pct(v["leakage_share_safe"])} with a leakage-safe range). Second, accepted Copilot review suggestions add an
agent co-author to otherwise human pull requests ({p["mixed_copilot_suggestion"]} build/CI pull requests), which
we label as mixed and exclude from both groups. These counts are a feasibility estimate only: git cannot observe
pull-request authors, labels, draft or open state, or base branches, so the final sample will be collected and
labelled through the GitHub API.
"""
    (R / "paper_pilot_paragraph.md").write_text(paragraph, encoding="utf-8")


def precision_sentence(v: dict) -> str:
    if v["apr_precision"] is None:
        return (
            f"A manual check of {v['precision_sample_size']} randomly drawn agent-authored pull requests is "
            f"pending ({NA})."
        )
    lo, hi = v["apr_precision_ci95"]
    return (
        f"A manual check of {v['precision_n']} randomly drawn agent-authored pull requests confirmed "
        f"{pct(v['apr_precision'])} of them as agent-authored (Wilson 95% CI {pct(lo)}–{pct(hi)})."
    )


def unexplained_numbers(summary: dict, md: str) -> list[str]:
    """Numbers in the report that do not occur in the summary (labels such as T04, slide numbers, list
    markers and the slide's original 1,269 are ignored)."""
    vals: set[str] = set()

    def walk(x):
        if isinstance(x, dict):
            for k, v in x.items():
                walk(k)
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
        elif isinstance(x, bool) or x is None:
            return
        elif isinstance(x, int | float):
            vals.update({str(x), f"{x:g}"} | ({f"{x * 100:.1f}"} if isinstance(x, float) else set()))
        elif isinstance(x, str):
            vals.update(re.findall(r"\d+", x))

    walk(summary)
    text = re.sub(r"`[^`]*`", "", md)
    text = re.sub(
        r"\bT0\d\b|\bQ\d+\b|[Ss]lides? [\d, ]+|^\| [\d, ]+ \||^\d+\. |1,269|≥\d+%|\[X\]",
        " ",
        text,
        flags=re.M,
    )
    nums = {n.replace(",", "") for n in re.findall(r"\d[\d,]*(?:\.\d+)?", text)}
    return sorted(nums - vals, key=float)


def main() -> None:
    (R / "figures").mkdir(parents=True, exist_ok=True)
    s = build_summary()
    (R / "pilot_summary.json").write_text(json.dumps(s, indent=2, default=str) + "\n", encoding="utf-8")
    plot_curve(pd.read_csv(P / "eligibility_curve.csv"), s)
    write_report(s)
    missing = unexplained_numbers(s, (R / "pilot_report.md").read_text(encoding="utf-8"))
    if missing:
        raise SystemExit(f"numbers in pilot_report.md missing from pilot_summary.json: {missing}")
    print(json.dumps({k: s[k] for k in ("funnel", "scan", "eligibility")}, indent=1, default=str)[:2500])
    print(json.dumps({k: v for k, v in s["prs"].items() if not isinstance(v, dict)}, indent=1))


if __name__ == "__main__":
    main()
