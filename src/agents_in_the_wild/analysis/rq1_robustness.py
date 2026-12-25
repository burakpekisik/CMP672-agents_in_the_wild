"""F5: robustness of the RQ1 results. Leaves every output of `rq1.py` untouched.

Usage: python -m agents_in_the_wild.analysis.rq1_robustness   (or: make analysis-rq1-robustness)

1. Mixed models for merged, ci_last_pass and buildci_changed_review, each with a repository random intercept
   and with a random author-type slope, (1 + author_type | repo).
2. Repository clustering for all 11 metrics: the pooled effect with a repository (cluster) bootstrap interval, and
   a repository-stratified effect that compares APRs and HPRs only within the same repository.
3. The same analyses without the largest APR repository, and with the mixed PRs (EC3) counted as HPRs. The latter is
   an upper bound: the pilot found most, not all, mixed PRs to be human-written.
4. Time to merge from creation and from the review anchor (first ready-for-review event of PRs opened as drafts), and
   the HPR median when repositories are weighted by their number of merged APRs.
5. CI pass rates and the last-commit CI models without the passes in which no check succeeded (all skipped or
   neutral), from data/mining/processed/ci_conclusions.csv.gz.

Outputs: reports/analysis/rq1_robustness.json, rq1_robustness.md.
"""

# ruff: noqa: E501  (report templates are long lines)
from __future__ import annotations

import datetime as dt
import json
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd
from scipy import stats

from agents_in_the_wild import config
from agents_in_the_wild.analysis import rq1

CFG = config.ANALYSIS["robustness"]
RESPONSES = ("merged", "ci_last_pass", "buildci_changed_review")
OUT = config.ANALYSIS_REPORTS


def with_mixed_as_hpr(df: pd.DataFrame) -> pd.DataFrame:
    """Analysis set when every mixed PR counts as an HPR; repository eligibility is recomputed."""
    d = df.copy()
    d["label_mixed_hpr"] = d["label"].replace("mixed", "hpr")
    return rq1.analysis_set(d, "label_mixed_hpr")


# --- repository clustering ----------------------------------------------------------------------------
def metric_values(data: pd.DataFrame, key: str, col: str) -> pd.DataFrame:
    """Rows of one metric (repo, group, v) under the same restrictions as rq1.compare_all."""
    v = data[col]
    if key == "failed_checks_last":
        v = v.where(data["ci_last_checks"] > 0)
    if key == "time_to_merge_h":
        v = v.where(data["merged"])
    out = pd.DataFrame({"repo": data["repo"], "group": data["group"], "v": v.astype(float)})
    return out[out["v"].notna()]


def dominance(d: pd.DataFrame) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """D[i, j] = #(APR of repo i > HPR of repo j) - #(APR of i < HPR of j), and the APR / HPR counts per repo."""
    codes, repos = pd.factorize(d["repo"], sort=True)
    v, is_apr = d["v"].to_numpy(), (d["group"] == "apr").to_numpy()
    k = len(repos)
    av, ac = v[is_apr], codes[is_apr]
    hv, hc = v[~is_apr], codes[~is_apr]
    D = np.zeros((k, k))
    for j in range(k):
        ys = np.sort(hv[hc == j])
        if len(ys):
            less_than_x = np.searchsorted(ys, av, side="left")
            more_than_x = len(ys) - np.searchsorted(ys, av, side="right")
            D[:, j] = np.bincount(ac, weights=less_than_x - more_than_x, minlength=k)
    return D, np.bincount(ac, minlength=k).astype(float), np.bincount(hc, minlength=k).astype(float)


def clustered_effects(d: pd.DataFrame, reps: int, seed: int) -> dict:
    """Cliff's delta (for a binary metric: the rate difference), pooled and repository-stratified.

    Repositories are resampled with replacement. The stratified effect averages the within-repository deltas with
    weights n_apr * n_hpr / (n_apr + n_hpr), so differences between repositories cannot contribute to it.
    """
    D, na, nh = dominance(d)
    both = (na > 0) & (nh > 0)
    pairs = np.where(both, na * nh, 1.0)
    within = np.where(both, np.diag(D) / pairs, 0.0)
    w_strat = np.where(both, na * nh / np.maximum(na + nh, 1.0), 0.0)
    k = len(na)
    W = np.random.default_rng(seed).multinomial(k, np.full(k, 1 / k), size=reps).astype(float)
    pooled = ((W @ D) * W).sum(axis=1) / ((W @ na) * (W @ nh))
    strat = (W @ (w_strat * within)) / (W @ w_strat)

    def pack(point: float, boot: np.ndarray) -> dict:
        lo, hi = np.percentile(boot, [2.5, 97.5])
        return {"effect": float(point), "lo": float(lo), "hi": float(hi)}

    return {
        "n_repos": k,
        "n_repos_both": int(both.sum()),
        "pooled": pack(D.sum() / (na.sum() * nh.sum()), pooled),
        "stratified": pack((w_strat * within).sum() / w_strat.sum(), strat),
    }


# --- merge time ---------------------------------------------------------------------------------------
def weighted_median(v: np.ndarray, w: np.ndarray) -> float:
    order = np.argsort(v)
    c = np.cumsum(w[order])
    return float(v[order][np.searchsorted(c, c[-1] / 2)])


def merge_time(data: pd.DataFrame, anchors: pd.DataFrame, reps: int, seed: int) -> dict:
    """Merged PRs only: time to merge from creation and from the review anchor, in hours."""
    d = data[data["merged"].astype(bool)].merge(
        anchors[["repo", "number", "anchor_at"]], on=["repo", "number"], how="left", validate="1:1"
    )
    ready = pd.to_datetime(d["merged_at"], utc=True) - pd.to_datetime(d["anchor_at"], utc=True)
    d["from_creation"] = d["time_to_merge_h"].astype(float)
    d["from_ready"] = ready.dt.total_seconds() / 3600
    out: dict = {}
    for col in ("from_creation", "from_ready"):
        x = d[["repo", "group"]].assign(v=d[col]).dropna(subset=["v"])
        a, h = x[x["group"] == "apr"], x[x["group"] == "hpr"]
        weight = h["repo"].map(a.groupby("repo").size()).fillna(0) / h["repo"].map(h.groupby("repo").size())
        g = x.groupby(["repo", "group"])["v"].agg(["median", "size"]).unstack()
        med = g["median"][g["size"].min(axis=1, skipna=False) >= CFG["merge_time_min_n"]]
        out[col] = {
            "n": len(x),
            "median_apr": float(a["v"].median()),
            "median_hpr": float(h["v"].median()),
            "median_hpr_apr_weighted": weighted_median(h["v"].to_numpy(), weight.to_numpy()),
            "repos_compared": len(med),
            "repos_apr_slower": int((med["apr"] > med["hpr"]).sum()),
            "repos_apr_faster": int((med["apr"] < med["hpr"]).sum()),
            **clustered_effects(x, reps, seed),
        }
    return out


# --- executed CI --------------------------------------------------------------------------------------
def require_success(data: pd.DataFrame, conclusions: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    """Drop the CI signal of passes without a successful check; returns the data and the dropped counts."""
    cols = ["ci_first_succeeded", "ci_last_succeeded"]
    d = data.merge(conclusions[["repo", "number", *cols]], on=["repo", "number"], how="left", validate="1:1")
    if d[cols].isna().any().any():
        raise SystemExit(
            "ci_conclusions.csv.gz does not cover the analysis set: run `make mining-ci-conclusions`"
        )
    dropped = {}
    for tag in ("first", "last"):
        empty = (d[f"ci_{tag}_pass"] == 1) & (d[f"ci_{tag}_succeeded"] == 0)
        dropped[tag] = {g: int((empty & (d["group"] == g)).sum()) for g in ("apr", "hpr")}
        d.loc[empty, f"ci_{tag}_pass"] = np.nan
    return d, dropped


# --- models -------------------------------------------------------------------------------------------
def fit(data: pd.DataFrame, response: str, slope: bool) -> dict:
    frame, info = rq1.model_frame(data, response)
    m = rq1.run_glmer(
        frame,
        info["ref_assoc"],
        random_slope="author_type" if slope else None,
        timeout_s=CFG["rscript_timeout_s"],
    )
    return {**m, **info}


def author_effect(m: dict) -> dict | None:
    return next((c for c in m.get("coefficients", []) if c["term"] == "author_typeapr"), None)


def slope_test(intercept: dict, slope: dict) -> dict | None:
    """Likelihood-ratio test of the random slope: 50:50 mixture of chi2(1) and chi2(2) (variance on the boundary)."""
    if "log_lik" not in intercept or "log_lik" not in slope:
        return None
    x = max(0.0, 2 * (slope["log_lik"] - intercept["log_lik"]))
    return {"chi2": x, "p": float(0.5 * stats.chi2.sf(x, 1) + 0.5 * stats.chi2.sf(x, 2))}


# --- output -------------------------------------------------------------------------------------------
def _p(p: float) -> str:
    return "<0.001" if p < 0.001 else f"{p:.3f}"


def report(s: dict) -> str:
    md = [
        "# RQ1 robustness report",
        "",
        f"Generated by `python -m agents_in_the_wild.analysis.rq1_robustness` on {s['date']}. Every number is in "
        "`rq1_robustness.json`. The main RQ1 outputs are unchanged.",
        "",
        "Variants: `main` = published analysis set; `without_largest_repo` = without "
        f"`{rq1.EXCLUDE_REPO}`; `mixed_as_hpr` = all mixed PRs (EC3) counted as HPRs, an upper bound.",
        "",
        "## Mixed models (APR vs. HPR)",
        "",
        "Same covariates as the main models. With a random slope the odds ratio is the effect in an average repository; "
        "the slope test asks whether the effect differs between repositories (likelihood ratio).",
        "",
        "| Variant | Outcome | Random part | n | Repos | OR [95% CI] | p | Slope SD | Slope test p | Converged |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for v, b in s["variants"].items():
        for r in RESPONSES:
            for kind in ("intercept", "slope"):
                m = b["models"][r][kind]
                c = author_effect(m)
                if c is None:
                    md.append(f"| {v} | {r} | {kind} | | | not fitted: {m.get('error')} | | | | False |")
                    continue
                sd = f"{m['slope_variance'] ** 0.5:.2f}" if kind == "slope" else ""
                lrt = b["models"][r].get("slope_test")
                lrt_p = _p(lrt["p"]) if kind == "slope" and lrt else ""
                md.append(
                    f"| {v} | {r} | {kind} | {m['n']} | {m['n_repos']} | {c['or']:.3f} [{c['or_lo']:.3f}, "
                    f"{c['or_hi']:.3f}] | {_p(c['p'])} | {sd} | {lrt_p} | {m['converged']} |"
                )
    md += [
        "",
        "## Repository clustering, all metrics",
        "",
        f"Cliff's delta, for binary metrics the rate difference; 95% intervals from {CFG['bootstrap_reps']} repository "
        "bootstrap replicates. Stratified = within-repository comparison only.",
    ]
    for v, b in s["variants"].items():
        md += [
            "",
            f"### {v} ({b['n_apr']} APRs, {b['n_hpr']} HPRs, {b['n_repos']} repositories)",
            "",
            "| Metric | Pooled [95% CI] | Stratified [95% CI] |",
            "|---|---|---|",
        ]
        for key, c in b["clustered"].items():
            cells = [
                f"{c[t]['effect']:.3f} [{c[t]['lo']:.3f}, {c[t]['hi']:.3f}]" for t in ("pooled", "stratified")
            ]
            md.append(f"| {key} | {cells[0]} | {cells[1]} |")
    md += [
        "",
        "## Time to merge (merged PRs, hours)",
        "",
        "`from_ready` starts at the first ready-for-review event for PRs opened as drafts. HPR reweighted = HPR median "
        "when each repository counts as often as it has merged APRs. The last column compares repository medians "
        f"(at least {CFG['merge_time_min_n']} merged PRs per group).",
        "",
        "| Variant | Start | APR median | HPR median | HPR reweighted | Pooled [95% CI] | Stratified [95% CI] | Repos APR slower / faster |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for v, b in s["variants"].items():
        for start, t in b["merge_time"].items():
            cells = [
                f"{t[k]['effect']:.3f} [{t[k]['lo']:.3f}, {t[k]['hi']:.3f}]" for k in ("pooled", "stratified")
            ]
            md.append(
                f"| {v} | {start} | {t['median_apr']:.1f} | {t['median_hpr']:.1f} | "
                f"{t['median_hpr_apr_weighted']:.1f} | {cells[0]} | {cells[1]} | "
                f"{t['repos_apr_slower']} / {t['repos_apr_faster']} of {t['repos_compared']} |"
            )
    md += [
        "",
        "## CI passes without a successful check",
        "",
        "A pass counts success, neutral and skipped checks. Here the passes in which no check succeeded have no CI signal.",
        "",
        "| Variant | Commit | Dropped APR / HPR | APR pass rate (n) | HPR pass rate (n) | OR [95% CI] |",
        "|---|---|---|---|---|---|",
    ]
    for v, b in s["ci_executed"].items():
        for m in b["metrics"]:
            tag = "first" if m["metric"] == "ci_first_pass" else "last"
            drop = b["dropped"][tag]
            md.append(
                f"| {v} | {tag} | {drop['apr']} / {drop['hpr']} | {m['rate_apr_pct']:.1f}% ({m['n_apr']}) | "
                f"{m['rate_hpr_pct']:.1f}% ({m['n_hpr']}) | {m['odds_ratio']:.2f} [{m['or_lo']:.2f}, {m['or_hi']:.2f}] |"
            )
    md += [
        "",
        "| Variant | Last-commit CI model | n | OR [95% CI] | p | Converged |",
        "|---|---|---|---|---|---|",
    ]
    for v, b in s["ci_executed"].items():
        for kind in ("intercept", "slope"):
            m = b["models"][kind]
            c = author_effect(m)
            est = (
                f"{c['or']:.3f} [{c['or_lo']:.3f}, {c['or_hi']:.3f}] | {_p(c['p'])}" if c else "not fitted |"
            )
            md.append(f"| {v} | {kind} | {m.get('n')} | {est} | {m['converged']} |")
    md += [
        "",
        "## Unadjusted metrics with mixed PRs as HPRs",
        "",
        rq1.metrics_table(s["variants"]["mixed_as_hpr"]),
    ]
    return "\n".join(md) + "\n"


def main() -> None:
    df = pd.read_csv(rq1.IN, low_memory=False)
    anchors = pd.read_csv(config.MINING_PROCESSED / "review_anchor.csv", low_memory=False)
    data = rq1.analysis_set(df)
    sets = {
        "main": data,
        "without_largest_repo": data[data["repo"] != rq1.EXCLUDE_REPO],
        "mixed_as_hpr": with_mixed_as_hpr(df),
    }
    s: dict = {"date": dt.date.today().isoformat(), "params": dict(CFG), "variants": {}, "ci_executed": {}}
    conclusions = pd.read_csv(config.MINING_PROCESSED / "ci_conclusions.csv.gz")
    executed = {}
    for v in ("main", "without_largest_repo"):
        executed[v], dropped = require_success(sets[v], conclusions)
        rows = rq1.compare_all(*rq1.split(executed[v]))
        s["ci_executed"][v] = {
            "dropped": dropped,
            "metrics": [m for m in rows if m["metric"] in ("ci_first_pass", "ci_last_pass")],
            "models": {},
        }
    for v, d in sets.items():
        apr, hpr = rq1.split(d)
        s["variants"][v] = {
            "n_apr": len(apr),
            "n_hpr": len(hpr),
            "n_repos": int(d["repo"].nunique()),
            "metrics": rq1.compare_all(apr, hpr),
            "clustered": {
                key: clustered_effects(
                    metric_values(d, key, col), CFG["bootstrap_reps"], CFG["bootstrap_seed"]
                )
                for key, _, _, col, _ in rq1.METRICS
            },
            "merge_time": merge_time(d, anchors, CFG["bootstrap_reps"], CFG["bootstrap_seed"]),
            "models": {r: {} for r in RESPONSES},
        }
        print("clustered effects done:", v, flush=True)

    def job(args):
        block, v, r, slope = args
        m = fit((sets if block == "variants" else executed)[v], r, slope)
        models = s[block][v]["models"]
        (models[r] if block == "variants" else models)["slope" if slope else "intercept"] = m
        c = author_effect(m)
        print(
            block,
            v,
            r,
            "slope" if slope else "intercept",
            c and [round(c[k], 4) for k in ("or", "or_lo", "or_hi", "p")],
            "converged:",
            m.get("converged"),
            m.get("error", ""),
            flush=True,
        )

    jobs = [("variants", v, r, slope) for slope in (True, False) for v in sets for r in RESPONSES]
    jobs += [("ci_executed", v, "ci_last_pass", slope) for slope in (True, False) for v in executed]
    with ThreadPoolExecutor(CFG["workers"]) as ex:
        list(ex.map(job, jobs))
    for b in s["variants"].values():
        for r in RESPONSES:
            b["models"][r]["slope_test"] = slope_test(b["models"][r]["intercept"], b["models"][r]["slope"])
    s = rq1._clean(s)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "rq1_robustness.json").write_text(json.dumps(s, indent=2) + "\n", encoding="utf-8")
    (OUT / "rq1_robustness.md").write_text(report(s), encoding="utf-8")


if __name__ == "__main__":
    main()
