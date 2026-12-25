"""F5: RQ1 analysis (agent vs. human build/CI PRs) from data/mining/processed/api_prs.csv.gz.

Usage: python -m agents_in_the_wild.analysis.rq1   (or: make analysis-rq1)

Population: rows with analysis_group in {apr, hpr} in repositories that are eligible after the API labels
(at least MIN_APR agent and MIN_HPR human PRs; recomputed here from the rows, no stale file is read).

Tests per metric (Table V of the paper): Fisher's exact test with the conditional-MLE odds ratio (binary) and
Mann-Whitney U with Cliff's delta (continuous); Holm correction over the family of tested metrics; alpha from
configs/analysis.toml. Mixed-effects logistic regression: R lme4::glmer through `r/glmer_binomial.R`
(CSV in, JSON out). Breakdowns per agent and per change category; sensitivity analyses (strict humans,
without the largest APR repository, ge_half threshold).

Outputs: data/analysis/processed/rq1_*.csv, reports/analysis/rq1_summary.json, rq1_report.md, table_rq1.tex.
Every number in the report and in the table is produced from rq1_summary.json (checked on every run).
"""

# ruff: noqa: E501  (report/table templates and metric specs are long lines)
from __future__ import annotations

import datetime as dt
import json
import math
import re
import subprocess
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats
from statsmodels.stats.multitest import multipletests

from agents_in_the_wild import config

CFG = config.ANALYSIS["rq1"]
MODEL_CFG = config.ANALYSIS["model"]
EXCLUDE_REPO = config.ANALYSIS["sensitivity"]["exclude_repo"]
IN = config.MINING_PROCESSED / "api_prs.csv.gz"
P = config.ANALYSIS_PROCESSED
R = config.ANALYSIS_REPORTS
R_SCRIPT = Path(__file__).parent / "r" / "glmer_binomial.R"
NA = "NOT AVAILABLE"

# (key, table label, kind, column, restriction note)
METRICS: list[tuple[str, str, str, str, str]] = [
    (
        "ci_first_pass",
        "First-commit CI pass rate (%)",
        "binary",
        "ci_first_pass",
        "PRs with a CI signal at the first commit",
    ),
    (
        "ci_last_pass",
        "Last-commit CI pass rate (%)",
        "binary",
        "ci_last_pass",
        "PRs with a CI signal at the last commit",
    ),
    (
        "failed_checks_last",
        "Failed checks at last commit",
        "continuous",
        "failed_check_runs_last",
        "PRs with at least one check at the last commit",
    ),
    ("merged", "Overall merge rate (%)", "binary", "merged", "all PRs"),
    ("followup_commits", "Follow-up commits", "continuous", "followup_commits", "all PRs"),
    (
        "followup_commits_agent",
        "Follow-up commits, agent-marked",
        "continuous",
        "followup_commits_agent",
        "all PRs",
    ),
    ("followup_commits_other", "Follow-up commits, other", "continuous", "followup_commits_other", "all PRs"),
    ("lines_changed_after", "Lines changed in review", "continuous", "lines_changed_after", "all PRs"),
    (
        "buildci_changed_review",
        "Build/CI edited in review (%)",
        "binary",
        "buildci_changed_review",
        "PRs whose follow-up paths are known",
    ),
    ("review_comments", "Review comments per PR", "continuous", "review_comments", "all PRs"),
    ("time_to_merge_h", "Time to merge (hours)", "continuous", "time_to_merge_h", "merged PRs only"),
]


# --- statistics ---------------------------------------------------------------------------------------
def cliffs_delta(x, y) -> float:
    """Cliff's delta = (#(x > y) - #(x < y)) / (n_x * n_y); positive when x tends to be larger."""
    x, y = np.asarray(x, float), np.asarray(y, float)
    ys = np.sort(y)
    greater = np.searchsorted(ys, x, side="left").sum()  # pairs with y < x
    less = (len(ys) - np.searchsorted(ys, x, side="right")).sum()  # pairs with y > x
    return float((greater - less) / (len(x) * len(y)))


def delta_magnitude(d: float) -> str:
    """Romano et al. (2006) labels from the thresholds in configs/analysis.toml."""
    a = abs(d)
    if a < CFG["cliff_negligible"]:
        return "negligible"
    if a < CFG["cliff_small"]:
        return "small"
    if a < CFG["cliff_medium"]:
        return "medium"
    return "large"


def holm(pvals: list[float | None], alpha: float) -> list[float | None]:
    """Holm-adjusted p-values; None entries (untested metrics) are skipped and stay None."""
    idx = [i for i, p in enumerate(pvals) if p is not None]
    out: list[float | None] = [None] * len(pvals)
    if idx:
        adj = multipletests([pvals[i] for i in idx], alpha=alpha, method="holm")[1]
        for i, v in zip(idx, adj, strict=True):
            out[i] = float(v)
    return out


def _finite(v):
    return None if v is None or (isinstance(v, float) and not math.isfinite(v)) else v


def fisher(a_succ: int, a_n: int, h_succ: int, h_n: int) -> dict:
    """Fisher's exact test, two-sided, rows APR / HPR, columns success / failure; conditional-MLE OR."""
    table = [[a_succ, a_n - a_succ], [h_succ, h_n - h_succ]]
    p = float(stats.fisher_exact(table)[1])
    res = stats.contingency.odds_ratio(table, kind="conditional")
    lo, hi = res.confidence_interval(0.95)
    return {
        "p": p,
        "odds_ratio": _finite(float(res.statistic)),
        "or_lo": _finite(float(lo)),
        "or_hi": _finite(float(hi)),
    }


def compare_metric(a: pd.Series, h: pd.Series, kind: str) -> dict:
    """Descriptives and the test for one metric; a = APR values, h = HPR values (NA allowed)."""
    out: dict = {"na_apr": int(a.isna().sum()), "na_hpr": int(h.isna().sum())}
    a, h = a.dropna().astype(float), h.dropna().astype(float)
    out.update(n_apr=len(a), n_hpr=len(h), p=None)
    if kind == "binary":
        out.update(
            successes_apr=int(a.sum()),
            successes_hpr=int(h.sum()),
            rate_apr_pct=float(100 * a.mean()) if len(a) else None,
            rate_hpr_pct=float(100 * h.mean()) if len(h) else None,
            test="Fisher's exact",
        )
        if len(a) and len(h):
            out.update(fisher(int(a.sum()), len(a), int(h.sum()), len(h)))
    else:
        for tag, v in (("apr", a), ("hpr", h)):
            q = np.percentile(v, [25, 50, 75]) if len(v) else [None] * 3
            out.update(
                {f"q1_{tag}": _finite(q[0]), f"median_{tag}": _finite(q[1]), f"q3_{tag}": _finite(q[2])}
            )
        out["test"] = "Mann-Whitney U"
        if len(a) and len(h):
            u = stats.mannwhitneyu(a, h, alternative="two-sided")
            d = cliffs_delta(a, h)
            out.update(
                u=float(u.statistic), p=_finite(float(u.pvalue)), cliffs_delta=d, magnitude=delta_magnitude(d)
            )
    return out


def compare_all(apr: pd.DataFrame, hpr: pd.DataFrame, descriptive_only: bool = False) -> list[dict]:
    rows = []
    for key, label, kind, col, restriction in METRICS:
        a, h = apr[col], hpr[col]
        if key == "failed_checks_last":
            a, h = a.where(apr["ci_last_checks"] > 0), h.where(hpr["ci_last_checks"] > 0)
        if key == "time_to_merge_h":
            a, h = a.where(apr["merged"]), h.where(hpr["merged"])
        if kind == "binary":
            a, h = a.astype(float), h.astype(float)
        r = {"metric": key, "label": label, "kind": kind, "restriction": restriction}
        r.update(compare_metric(a, h, kind))
        if descriptive_only:
            r["p"] = None
        rows.append(r)
    adj = holm([r["p"] for r in rows], CFG["alpha"])
    for r, p_adj in zip(rows, adj, strict=True):
        r["p_holm"] = p_adj
        r["significant"] = None if p_adj is None else p_adj < CFG["alpha"]
    return rows


# --- population ---------------------------------------------------------------------------------------
PRE_LABEL_EXCLUSIONS = {"open", "outside_window", "EC1"}


def population(df: pd.DataFrame, label_col: str = "label") -> pd.DataFrame:
    """Closed, in-window, non-draft PRs with their group (apr/hpr) under the given label column."""
    base = df[~df["excluded_by"].isin(PRE_LABEL_EXCLUSIONS)].copy()
    base["group"] = base[label_col].where(base[label_col].isin(["apr", "hpr"]))
    return base[base["group"].notna()]


def eligible_repos(pop: pd.DataFrame) -> pd.Series:
    counts = (
        pop.groupby(["repo", "group"])
        .size()
        .unstack(fill_value=0)
        .reindex(columns=["apr", "hpr"], fill_value=0)
    )
    ok = (counts["apr"] >= config.MIN_APR) & (counts["hpr"] >= config.MIN_HPR)
    return ok[ok].index.to_series()


def analysis_set(df: pd.DataFrame, label_col: str = "label") -> pd.DataFrame:
    pop = population(df, label_col)
    return pop[pop["repo"].isin(eligible_repos(pop))].copy()


def strict_human_mask(df: pd.DataFrame, data: pd.DataFrame) -> pd.Series:
    """True for rows that are APRs or HPRs whose author has no agent trace in the repository.

    Agent trace (only data available: the collected candidate PRs of the repository): the author of the HPR
    (login) also authored, in the same repository, a PR labelled apr / mixed / review_assistant (gt_half or
    ge_half) or whose body carries an agent footer; or the HPR itself carries an agent footer or is apr under
    ge_half. Authors without a login are kept. Commit-level traces of other PRs are not available per author.
    """
    traced = df[
        df["label"].isin(["apr", "mixed", "review_assistant"])
        | df["label_ge_half"].isin(["apr", "mixed", "review_assistant"])
        | df["body_agent_footer_other"].fillna(False).astype(bool)
    ]
    pairs = set(zip(traced["repo"], traced["author_login"].fillna(""), strict=True))
    own = data["body_agent_footer_other"].fillna(False).astype(bool) | (
        data["label_ge_half"] != data["label"]
    )
    has_trace = [
        (r, a) in pairs and a != ""
        for r, a in zip(data["repo"], data["author_login"].fillna(""), strict=True)
    ]
    return (data["group"] == "apr") | (~pd.Series(has_trace, index=data.index) & ~own)


# --- mixed-effects models (R bridge) -------------------------------------------------------------------
def model_frame(data: pd.DataFrame, response: str) -> tuple[pd.DataFrame, dict]:
    """Rows and columns for glmer; documents the preparation in the returned notes."""
    d = data.copy()
    d = d[d[response].notna()]
    dep = d["dependency_only"].map({True: 1, False: 0, "True": 1, "False": 0})
    n0 = len(d)
    ok = (
        dep.notna()
        & d["initial_lines"].notna()
        & d["author_association"].notna()
        & d["change_category"].notna()
    )
    d, dep = d[ok], dep[ok]
    counts = d["author_association"].value_counts()
    rare = sorted(counts[counts < MODEL_CFG["min_level_n"]].index)
    assoc = d["author_association"].where(~d["author_association"].isin(rare), "OTHER")
    ref = assoc.value_counts().idxmax()
    z = np.log1p(d["initial_lines"].astype(float))
    sd = float(z.std(ddof=0))
    frame = pd.DataFrame(
        {
            "y": d[response].astype(float).astype(int).to_numpy(),
            "repo": d["repo"].to_numpy(),
            "author_type": d["group"].to_numpy(),
            "change_category": d["change_category"].to_numpy(),
            "dependency_only": dep.astype(int).to_numpy(),
            "log_initial_size": ((z - z.mean()) / sd if sd > 0 else z * 0).to_numpy(),
            "author_association": assoc.to_numpy(),
        }
    )
    notes = {
        "rows_before_complete_case": n0,
        "rows_dropped_missing_covariate": n0 - len(frame),
        "collapsed_into_OTHER": rare,
        "association_reference": ref,
        "log_initial_size": "log1p(initial_lines), standardised (OR per 1 SD)",
    }
    return frame, {"preparation": notes, "ref_assoc": ref}


def run_glmer(
    frame: pd.DataFrame,
    ref_assoc: str,
    retry_maxfun: int | None = None,
    random_slope: str | None = None,
    timeout_s: int | None = None,
) -> dict:
    """Fit y ~ fixed + (1 | repo), or (1 + random_slope | repo) when a predictor is named."""
    spec = {
        "fixed": [
            "author_type",
            "change_category",
            "dependency_only",
            "log_initial_size",
            "author_association",
        ],
        "factors": {"author_type": "hpr", "change_category": "build", "author_association": ref_assoc},
    }
    if random_slope:
        spec["random_slope"] = random_slope
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        frame.to_csv(t / "data.csv", index=False)
        (t / "spec.json").write_text(json.dumps(spec), encoding="utf-8")
        cmd = ["Rscript", str(R_SCRIPT), str(t / "data.csv"), str(t / "spec.json"), str(t / "out.json")]
        cmd.append(str(retry_maxfun or MODEL_CFG["retry_maxfun"]))
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout_s or MODEL_CFG["rscript_timeout_s"]
        )
        if proc.returncode != 0 or not (t / "out.json").exists():
            return {"converged": False, "error": f"Rscript failed: {proc.stderr.strip()[-400:]}"}
        return json.loads((t / "out.json").read_text(encoding="utf-8"))


def fit_models(data: pd.DataFrame) -> dict:
    out = {}
    for name, response in (("merged", "merged"), ("ci_last_pass", "ci_last_pass")):
        frame, info = model_frame(data, response)
        if frame["y"].nunique() < 2 or frame["author_type"].nunique() < 2:
            out[name] = {"converged": False, "error": "response or author type has a single level", **info}
            continue
        out[name] = {**run_glmer(frame, info["ref_assoc"]), **info}
    return out


# --- breakdowns and sensitivity -----------------------------------------------------------------------
def split(data: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    return data[data["group"] == "apr"], data[data["group"] == "hpr"]


def block(data: pd.DataFrame, with_models: bool = False, descriptive_only: bool = False) -> dict:
    apr, hpr = split(data)
    res = {
        "n_apr": len(apr),
        "n_hpr": len(hpr),
        "n_repos": int(data["repo"].nunique()),
        "descriptive_only": descriptive_only,
        "metrics": compare_all(apr, hpr, descriptive_only),
    }
    if with_models:
        res["models"] = fit_models(data)
    return res


def build_summary(df: pd.DataFrame, with_models: bool = True) -> dict:
    data = analysis_set(df)
    pop = population(df)
    apr, hpr = split(data)
    counts = (
        pop.groupby(["repo", "group"])
        .size()
        .unstack(fill_value=0)
        .reindex(columns=["apr", "hpr"], fill_value=0)
    )
    min_n = CFG["min_group_n"]
    summary: dict = {
        "run": {
            "date": dt.date.today().isoformat(),
            "input": str(IN.relative_to(config.ROOT)),
            "rows_in_input": len(df),
        },
        "params": {
            "alpha": CFG["alpha"],
            "ci_level_pct": 95,
            "min_apr": config.MIN_APR,
            "min_hpr": config.MIN_HPR,
            "min_group_n": min_n,
            "cliff_negligible": CFG["cliff_negligible"],
            "cliff_small": CFG["cliff_small"],
            "cliff_medium": CFG["cliff_medium"],
            "p_floor": CFG["p_floor"],
            "min_level_n": MODEL_CFG["min_level_n"],
            "apr_commit_threshold": config.APR_COMMIT_THRESHOLD,
            "exclude_repo": EXCLUDE_REPO,
        },
        "population": {
            "prs_in_input": len(df),
            "excluded_by": {
                str(k): int(v) for k, v in df["excluded_by"].fillna("kept").value_counts().items()
            },
            "apr_hpr_before_eligibility": len(pop),
            "repos_with_apr_or_hpr": int(counts.shape[0]),
            "repos_eligible": int(
                ((counts["apr"] >= config.MIN_APR) & (counts["hpr"] >= config.MIN_HPR)).sum()
            ),
            "n_apr": len(apr),
            "n_hpr": len(hpr),
            "n_repos": int(data["repo"].nunique()),
            "apr_by_agent": {
                str(k): int(v) for k, v in apr["agent_tool"].fillna("unknown").value_counts().items()
            },
            "apr_share_top_repo": {
                "repo": str(apr["repo"].value_counts().index[0]) if len(apr) else None,
                "share_pct": float(100 * apr["repo"].value_counts(normalize=True).iloc[0])
                if len(apr)
                else None,
            },
        },
        "main": block(data, with_models),
        "by_agent": {},
        "by_category": {},
        "sensitivity": {},
    }
    for tool, sub in apr.groupby(apr["agent_tool"].fillna("unknown")):
        summary["by_agent"][str(tool)] = block(pd.concat([sub, hpr]), descriptive_only=len(sub) < min_n)
    for cat in ("build", "ci", "both"):
        sub = data[data["change_category"] == cat]
        summary["by_category"][cat] = block(sub, descriptive_only=len(split(sub)[0]) < min_n)
    strict = data[strict_human_mask(df, data)]
    summary["sensitivity"]["strict_humans"] = {
        "definition": strict_human_mask.__doc__.strip(),
        "hpr_removed": len(hpr) - len(split(strict)[1]),
        **block(strict, with_models),
    }
    summary["sensitivity"]["without_largest_repo"] = {
        "excluded_repo": EXCLUDE_REPO,
        **block(data[data["repo"] != EXCLUDE_REPO], with_models),
    }
    if "label_ge_half" in df.columns:
        ge = analysis_set(df, "label_ge_half")
        summary["sensitivity"]["ge_half"] = {
            "repos_eligible": int(ge["repo"].nunique()),
            **block(ge, with_models),
        }
    else:
        summary["sensitivity"]["ge_half"] = {"available": False, "reason": "column label_ge_half missing"}
    return summary


# --- outputs ------------------------------------------------------------------------------------------
def metric_frame(summary_block: dict, **ids) -> pd.DataFrame:
    return pd.DataFrame([{**ids, **m} for m in summary_block["metrics"]])


def write_csvs(s: dict, data: pd.DataFrame) -> None:
    P.mkdir(parents=True, exist_ok=True)
    metric_frame(s["main"]).to_csv(P / "rq1_metrics_main.csv", index=False)
    pd.concat(
        [metric_frame(b, agent=k, descriptive_only=b["descriptive_only"]) for k, b in s["by_agent"].items()]
    ).to_csv(P / "rq1_by_agent.csv", index=False)
    pd.concat(
        [
            metric_frame(b, change_category=k, descriptive_only=b["descriptive_only"])
            for k, b in s["by_category"].items()
        ]
    ).to_csv(P / "rq1_by_category.csv", index=False)
    sens = [metric_frame(b, variant=k) for k, b in s["sensitivity"].items() if "metrics" in b]
    pd.concat(sens).to_csv(P / "rq1_sensitivity.csv", index=False)
    rows = []
    variants = {"main": s["main"], **{k: b for k, b in s["sensitivity"].items() if "models" in b}}
    for variant, b in variants.items():
        for mname, m in b.get("models", {}).items():
            for c in m.get("coefficients", []):
                rows.append(
                    {
                        "variant": variant,
                        "model": mname,
                        "n": m["n"],
                        "n_repos": m["n_repos"],
                        "converged": m["converged"],
                        **c,
                    }
                )
    pd.DataFrame(rows).to_csv(P / "rq1_models.csv", index=False)
    data.to_csv(P / "rq1_population.csv.gz", index=False, compression={"method": "gzip", "mtime": 0})


def fmt_p(p: float | None) -> str:
    if p is None:
        return NA
    return f"<{CFG['p_floor']}" if p < CFG["p_floor"] else f"{p:.3f}"


def fmt(v, nd=1) -> str:
    return NA if v is None else f"{v:.{nd}f}"


def effect(m: dict) -> str:
    if m["kind"] == "binary":
        if m.get("odds_ratio") is None:
            return "OR=" + NA
        return f"OR={m['odds_ratio']:.2f} [{fmt(m['or_lo'], 2)}, {fmt(m['or_hi'], 2)}]"
    if m.get("cliffs_delta") is None:
        return "delta=" + NA
    return f"delta={m['cliffs_delta']:.2f} ({m['magnitude']})"


def cell(m: dict, tag: str) -> str:
    if m["kind"] == "binary":
        return f"{fmt(m[f'rate_{tag}_pct'])}%" if m[f"n_{tag}"] else NA
    if m[f"median_{tag}"] is None:
        return NA
    return f"{m[f'median_{tag}']:.1f} ({m[f'q1_{tag}']:.1f}-{m[f'q3_{tag}']:.1f})"


def metrics_table(b: dict) -> str:
    lines = [
        f"| Metric | APR (n={b['n_apr']}) | HPR (n={b['n_hpr']}) | NA APR / HPR | p (Holm) | Effect |",
        "|---|---|---|---|---|---|",
    ]
    for m in b["metrics"]:
        sig = "" if m["significant"] is None else (" *" if m["significant"] else "")
        lines.append(
            f"| {m['label']} | {cell(m, 'apr')} | {cell(m, 'hpr')} | {m['na_apr']} / {m['na_hpr']} | "
            f"{fmt_p(m['p_holm'])}{sig} | {effect(m)} |"
        )
    return "\n".join(lines)


def model_section(models: dict) -> str:
    out = []
    for name, m in models.items():
        out.append(
            f"**Model `{name}`**: n={m['n']} PRs in {m['n_repos']} repositories"
            if "n" in m
            else f"**Model `{name}`**"
        )
        if not m.get("coefficients"):
            out.append(f"- Not fitted: {m.get('error', NA)}")
            continue
        status = "converged" if m["converged"] else "did NOT converge cleanly"
        tries = "; ".join(f"{a['optimizer']}: {'ok' if a['ok'] else 'warnings'}" for a in m["attempts"])
        out.append(
            f"- {status} ({tries}); singular fit: {m['singular']}; repository variance {fmt(m['repo_variance'], 2)}."
        )
        for w in m.get("warnings", []) + m.get("optimizer_messages", []):
            out.append(f"- lme4 message: {w}")
        out += ["", "| Term | OR | 95% CI (Wald) | p |", "|---|---|---|---|"]
        for c in m["coefficients"]:
            if c["term"] == "(Intercept)":
                continue
            out.append(
                f"| `{c['term']}` | {fmt(c['or'], 2)} | {fmt(c['or_lo'], 2)}-{fmt(c['or_hi'], 2)} | {fmt_p(c['p'])} |"
            )
        prep = m.get("preparation", {})
        out.append(
            f"\nComplete cases: {prep.get('rows_dropped_missing_covariate', 0)} rows dropped for missing covariates; "
            f"association levels collapsed into OTHER: {', '.join(prep.get('collapsed_into_OTHER', [])) or 'none'}; "
            f"reference association {prep.get('association_reference')}."
        )
        out.append("")
    return "\n".join(out)


def write_report(s: dict) -> None:
    pop, p = s["population"], s["params"]
    top = pop["apr_share_top_repo"]
    md = f"""# RQ1 report: agent vs. human build/CI PRs (F5)

Generated by `python -m agents_in_the_wild.analysis.rq1` on {s["run"]["date"]} from `{s["run"]["input"]}`; every number
below is also in `reports/analysis/rq1_summary.json`. APR = agent-authored, HPR = human-authored, closed build/CI PRs
created in the study window; the labels use the `{p["apr_commit_threshold"]}` commit-share rule.

## Population

- PRs in the input: {pop["prs_in_input"]}; APR/HPR before the eligibility filter: {pop["apr_hpr_before_eligibility"]}
  in {pop["repos_with_apr_or_hpr"]} repositories; **eligible repositories** (at least {p["min_apr"]} APRs and
  {p["min_hpr"]} HPRs): {pop["repos_eligible"]}.
- **Analysis set:** {pop["n_apr"]} APRs and {pop["n_hpr"]} HPRs in {pop["n_repos"]} repositories.
- Largest APR contributor: `{top["repo"]}` with {fmt(top["share_pct"])}% of the APRs of the analysis set.
- APRs by agent: {", ".join(f"{k} {v}" for k, v in pop["apr_by_agent"].items())}.
- Excluded rows by reason: {", ".join(f"{k} {v}" for k, v in pop["excluded_by"].items())}.

## Metrics (Table V)

Cells: rate (binary) or median (Q1-Q3) (continuous). Tests: Fisher's exact test with the conditional-MLE odds ratio
[{p["ci_level_pct"]}% CI] (OR above 1: APRs have higher odds); Mann-Whitney U with Cliff's delta (positive: APRs larger;
magnitude labels of Romano et al.: negligible below {p["cliff_negligible"]}, small below {p["cliff_small"]}, medium below
{p["cliff_medium"]}). Holm correction over all {sum(1 for m in s["main"]["metrics"] if m["p"] is not None)} tested metrics;
`*` marks p (Holm) below {p["alpha"]}.

{metrics_table(s["main"])}

Restrictions: {"; ".join(f"{m['label']}: {m['restriction']}" for m in s["main"]["metrics"])}.

## Mixed-effects logistic regression

`y ~ author_type + change_category + dependency_only + log_initial_size + author_association + (1 | repo)`,
binomial logit, `lme4::glmer` ({s["main"]["models"]["merged"].get("lme4_version", NA)}). OR above 1 for `author_typeapr`
means higher odds for APRs at equal covariates. Author-association levels with fewer than {p["min_level_n"]} model rows
are collapsed into OTHER.

{model_section(s["main"]["models"])}

## Per agent (APR of the agent vs. all HPRs)

Groups with fewer than {p["min_group_n"]} APRs are descriptive only (no p-values).
"""
    for k, b in s["by_agent"].items():
        tag = " (descriptive only)" if b["descriptive_only"] else ""
        md += f"\n### {k}{tag}\n\n{metrics_table(b)}\n"
    md += "\n## Per change category (APR vs. HPR within the category)\n"
    for k, b in s["by_category"].items():
        tag = " (descriptive only)" if b["descriptive_only"] else ""
        md += f"\n### {k}{tag}\n\n{metrics_table(b)}\n"
    sens = s["sensitivity"]
    sh, gx, ge = sens["strict_humans"], sens["without_largest_repo"], sens["ge_half"]
    md += f"""
## Sensitivity analyses

### (a) Strict humans: {sh["hpr_removed"]} HPRs removed

Definition: {sh["definition"]}

{metrics_table(sh)}

{model_section(sh["models"])}

### (b) Without `{gx["excluded_repo"]}`

{metrics_table(gx)}

{model_section(gx["models"])}
"""
    if "metrics" in ge:
        md += f"\n### (c) `ge_half` threshold ({ge['repos_eligible']} eligible repositories)\n\n{metrics_table(ge)}\n\n{model_section(ge['models'])}\n"
    else:
        md += f"\n### (c) `ge_half` threshold\n\n{NA}: {ge['reason']}.\n"
    md += """
## Notes and limitations

- The input is the flattened API collection (`mining/api_flatten.py`); operationalisation choices beyond the paper text
  are listed in `reports/open_questions.md`.
- Holm correction spans every metric of a block (main table, each agent, each category, each sensitivity run).
- Sensitivity runs keep the repositories that are eligible in the main analysis (they are not re-filtered).
- Observational data: differences are not causal. P-values of per-agent and per-category blocks are exploratory.
"""
    R.mkdir(parents=True, exist_ok=True)
    (R / "rq1_report.md").write_text(md, encoding="utf-8")


def write_tex(s: dict) -> None:
    b = s["main"]
    ms = {m["metric"]: m for m in b["metrics"]}

    def pct(m, tag):
        return f"{fmt(m[f'rate_{tag}_pct'])}\\%" if m[f"n_{tag}"] else NA

    def med(m, tag):
        return fmt(m[f"median_{tag}"])

    def eff(m):
        if m["kind"] == "binary":
            return f"OR={fmt(m.get('odds_ratio'), 2)}"
        return f"$\\delta$={fmt(m.get('cliffs_delta'), 2)}"

    def row(label, ca, ch, m):
        return f"{label} & {ca} & {ch} & {fmt_p(m['p_holm']).replace('<', '$<$')} / {eff(m)} \\\\"

    fa, fo = ms["followup_commits_agent"], ms["followup_commits_other"]
    fu = ms["followup_commits"]
    rows = [
        row(
            "First-commit CI pass rate (\\%)",
            pct(ms["ci_first_pass"], "apr"),
            pct(ms["ci_first_pass"], "hpr"),
            ms["ci_first_pass"],
        ),
        row(
            "Last-commit CI pass rate (\\%)",
            pct(ms["ci_last_pass"], "apr"),
            pct(ms["ci_last_pass"], "hpr"),
            ms["ci_last_pass"],
        ),
        row(
            "Failed checks at last commit (med.)",
            med(ms["failed_checks_last"], "apr"),
            med(ms["failed_checks_last"], "hpr"),
            ms["failed_checks_last"],
        ),
        "\\midrule",
        row("Overall merge rate (\\%)", pct(ms["merged"], "apr"), pct(ms["merged"], "hpr"), ms["merged"]),
        "\\midrule",
        row(
            "Follow-up commits (med.; ag./hum.)",
            f"{med(fu, 'apr')} ({med(fa, 'apr')}/{med(fo, 'apr')})",
            med(fu, "hpr"),
            fu,
        ),
        row(
            "Lines changed in review (med.)",
            med(ms["lines_changed_after"], "apr"),
            med(ms["lines_changed_after"], "hpr"),
            ms["lines_changed_after"],
        ),
        row(
            "Build/CI edited in review (\\%)",
            pct(ms["buildci_changed_review"], "apr"),
            pct(ms["buildci_changed_review"], "hpr"),
            ms["buildci_changed_review"],
        ),
        row(
            "Review comments per PR (med.)",
            med(ms["review_comments"], "apr"),
            med(ms["review_comments"], "hpr"),
            ms["review_comments"],
        ),
        row(
            "Time to merge in hours (med.)",
            med(ms["time_to_merge_h"], "apr"),
            med(ms["time_to_merge_h"], "hpr"),
            ms["time_to_merge_h"],
        ),
    ]
    body = "\n".join(rows)
    tex = f"""\\begin{{table}}[t]
\\centering
\\caption{{Comparison of Agent (APR) and Human (HPR) Build/CI PRs (RQ1)}}
\\label{{tab:rq1}}
\\renewcommand{{\\arraystretch}}{{1.05}}
\\setlength{{\\tabcolsep}}{{3.5pt}}
\\begin{{tabular}}{{@{{}}p{{4.2cm}}ccc@{{}}}}
\\toprule
\\textbf{{Metric}} & \\textbf{{APR}} & \\textbf{{HPR}} & \\textbf{{$p_{{\\text{{Holm}}}}$ / Effect}} \\\\
 & \\textbf{{($n_A={b["n_apr"]}$)}} & \\textbf{{($n_H={b["n_hpr"]}$)}} & \\textbf{{(OR or $\\delta$)}} \\\\
\\midrule
{body}
\\bottomrule
\\end{{tabular}}
\\end{{table}}
"""
    (R / "table_rq1.tex").write_text(tex, encoding="utf-8")


# --- number traceability --------------------------------------------------------------------------------
def _json_numbers(x, acc: list[float]) -> None:
    if isinstance(x, dict):
        for k, v in x.items():
            _json_numbers(k, acc)
            _json_numbers(v, acc)
    elif isinstance(x, list):
        for v in x:
            _json_numbers(v, acc)
    elif isinstance(x, bool) or x is None:
        return
    elif isinstance(x, int | float):
        # report tokens are matched without their sign ("delta=-0.39" -> 0.39), so compare magnitudes
        acc.append(abs(float(x)))
        if isinstance(x, float):
            acc.append(abs(100 * x))
    elif isinstance(x, str):
        acc.extend(float(t) for t in re.findall(r"\d+(?:\.\d+)?", x))


def unexplained_numbers(summary: dict, text: str) -> list[str]:
    """Numbers of the report/table that no number of the summary reproduces (compared at the printed precision).
    Ignored: code spans, ISO dates, labels such as RQ1, F5, Q9, Table V, LaTeX commands and table setup lines."""
    vals: list[float] = []
    _json_numbers(summary, vals)
    t = re.sub(r"`[^`]*`", " ", text)
    t = re.sub(r"\\(renewcommand|setlength|begin|end)\{[^\n]*|\\label\{[^}]*\}", " ", t)
    t = re.sub(r"\d{4}-\d{2}-\d{2}|\bRQ\d\b|\b[A-Z]\d+\b|\\[a-zA-Z]+|Q\d+-Q\d+|\bQ[13]\b", " ", t)
    bad = []
    for tok in re.findall(r"\d+(?:\.\d+)?", t):
        nd = len(tok.split(".")[1]) if "." in tok else 0
        v = float(tok)
        if not any(round(x, nd) == v or abs(x - v) < 1e-9 for x in vals):
            bad.append(tok)
    return sorted(set(bad), key=float)


def _clean(x):
    if isinstance(x, dict):
        return {k: _clean(v) for k, v in x.items()}
    if isinstance(x, list):
        return [_clean(v) for v in x]
    if isinstance(x, np.generic):
        return _clean(x.item())
    if isinstance(x, float) and not math.isfinite(x):
        return None
    return x


def main() -> None:
    df = pd.read_csv(IN, low_memory=False)
    s = _clean(build_summary(df))
    R.mkdir(parents=True, exist_ok=True)
    (R / "rq1_summary.json").write_text(json.dumps(s, indent=2) + "\n", encoding="utf-8")
    write_csvs(s, analysis_set(df))
    write_report(s)
    write_tex(s)
    for name in ("rq1_report.md", "table_rq1.tex"):
        missing = unexplained_numbers(s, (R / name).read_text(encoding="utf-8"))
        if missing:
            raise SystemExit(f"numbers in {name} missing from rq1_summary.json: {missing}")
    print(json.dumps({"population": s["population"]}, indent=1)[:1500])
    for name, m in s["main"]["models"].items():
        print(name, "converged:", m.get("converged"), "n:", m.get("n"), m.get("error", ""))


if __name__ == "__main__":
    main()
