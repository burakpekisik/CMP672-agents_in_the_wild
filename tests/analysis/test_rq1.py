"""RQ1 analysis: statistics on hand-computed examples, Fisher wiring, report traceability, R bridge."""

import shutil

import numpy as np
import pandas as pd
import pytest
from scipy import stats

from agents_in_the_wild.analysis import rq1


def test_cliffs_delta_hand_computed():
    # x=[1,2,3], y=[2,3,4]: x>y once (3,2); x<y six times; two ties (2,2), (3,3)
    assert rq1.cliffs_delta([1, 2, 3], [2, 3, 4]) == pytest.approx((1 - 6) / 9)
    assert rq1.cliffs_delta([2, 3, 4], [1, 2, 3]) == pytest.approx((6 - 1) / 9)
    assert rq1.cliffs_delta([5, 6], [1, 2]) == 1.0
    assert rq1.cliffs_delta([1, 1], [1, 1]) == 0.0


def test_cliffs_delta_matches_mann_whitney_identity():
    rng = np.random.default_rng(672)
    x, y = rng.poisson(3, 40), rng.poisson(4, 55)
    u = stats.mannwhitneyu(x, y).statistic
    assert rq1.cliffs_delta(x, y) == pytest.approx(2 * u / (len(x) * len(y)) - 1)


@pytest.mark.parametrize(
    ("d", "label"),
    [
        (0.0, "negligible"),
        (-0.146, "negligible"),
        (0.147, "small"),
        (-0.329, "small"),
        (0.33, "medium"),
        (0.473, "medium"),
        (-0.474, "large"),
        (1.0, "large"),
    ],
)
def test_delta_magnitude(d, label):
    assert rq1.delta_magnitude(d) == label


def test_holm_hand_computed_and_none_skipped():
    # sorted p: .01 -> x3 = .03, .02 -> x2 = .04, .04 -> x1 = .04 (monotone max) ; None stays None
    out = rq1.holm([0.04, None, 0.01, 0.02], alpha=0.05)
    assert out[1] is None
    assert out[2] == pytest.approx(0.03)
    assert out[3] == pytest.approx(0.04)
    assert out[0] == pytest.approx(0.04)


def test_fisher_wiring():
    res = rq1.fisher(3, 4, 1, 4)  # [[3, 1], [1, 3]]: two-sided p = 34/70, sample OR = 9
    assert res["p"] == pytest.approx(0.4857142857)
    assert res["or_lo"] < 9 < res["or_hi"] or res["or_hi"] is None
    flipped = rq1.fisher(1, 4, 3, 4)
    assert flipped["odds_ratio"] == pytest.approx(1 / res["odds_ratio"], rel=1e-6)


def synthetic(n_repos=12, per=40, seed=672) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    rows = []
    for r in range(n_repos):
        eff = rng.normal(0, 0.8)
        for i in range(per):
            grp = "apr" if i % 2 else "hpr"
            size = int(rng.integers(0, 500))
            logit = 0.3 + eff + (0.5 if grp == "apr" else 0.0) - 0.002 * size
            merged = int(rng.random() < 1 / (1 + np.exp(-logit)))
            rows.append(
                {
                    "repo": f"o/r{r}",
                    "number": i,
                    "group": grp,
                    "label": grp,
                    "label_ge_half": grp,
                    "excluded_by": None,
                    "merged": bool(merged),
                    "ci_last_pass": float(rng.random() < 0.6),
                    "ci_first_pass": float(rng.random() < 0.5),
                    "ci_last_checks": 3,
                    "failed_check_runs_last": int(rng.integers(0, 3)),
                    "followup_commits": int(rng.integers(0, 5)),
                    "followup_commits_agent": 0,
                    "followup_commits_other": 1,
                    "lines_changed_after": int(rng.integers(0, 300)),
                    "buildci_changed_review": bool(rng.random() < 0.4),
                    "review_comments": int(rng.integers(0, 4)),
                    "time_to_merge_h": float(rng.exponential(10)),
                    "change_category": ["build", "ci", "both"][i % 3],
                    "dependency_only": bool(i % 7 == 0),
                    "initial_lines": size,
                    "author_association": ["MEMBER", "CONTRIBUTOR"][(i // 2) % 2],
                    "agent_tool": "copilot" if grp == "apr" else None,
                    "author_login": f"u{i % 5}",
                    "body_agent_footer_other": False,
                }
            )
    return pd.DataFrame(rows)


def test_population_recomputes_eligibility():
    df = synthetic(n_repos=3, per=10)
    df.loc[df["repo"] == "o/r2", "group"] = "hpr"
    df.loc[df["repo"] == "o/r2", "label"] = "hpr"  # repo without APRs is not eligible
    assert set(rq1.analysis_set(df)["repo"]) == {"o/r0", "o/r1"}
    df.loc[0, "excluded_by"] = "EC1"
    assert len(rq1.population(df)) == len(df) - 1


def test_compare_all_on_synthetic():
    df = synthetic()
    apr, hpr = df[df["group"] == "apr"], df[df["group"] == "hpr"]
    rows = {r["metric"]: r for r in rq1.compare_all(apr, hpr)}
    assert rows["merged"]["n_apr"] == len(apr) and rows["merged"]["test"] == "Fisher's exact"
    assert rows["lines_changed_after"]["test"] == "Mann-Whitney U"
    assert all(r["p_holm"] is None or 0 <= r["p_holm"] <= 1 for r in rows.values())
    assert all(r["p_holm"] is None for r in rq1.compare_all(apr, hpr, descriptive_only=True))


@pytest.mark.skipif(shutil.which("Rscript") is None, reason="Rscript not installed")
def test_r_bridge_converges_on_tiny_dataset():
    data = synthetic()
    frame, info = rq1.model_frame(data, "merged")
    out = rq1.run_glmer(frame, info["ref_assoc"])
    assert out["converged"] is True
    assert out["n"] == len(frame) and out["n_repos"] == 12
    terms = {c["term"]: c for c in out["coefficients"]}
    assert "author_typeapr" in terms
    c = terms["author_typeapr"]
    assert c["or_lo"] < c["or"] < c["or_hi"]


def test_unexplained_numbers_detects_invented_value():
    summary = {"a": 12.34, "n": 7}
    assert rq1.unexplained_numbers(summary, "rate 12.3% over 7 PRs, see `99`") == []
    assert rq1.unexplained_numbers(summary, "rate 12.9%") == ["12.9"]


def test_unexplained_numbers_accepts_negative_summary_values():
    """Report tokens lose their sign ("delta=-0.39" -> 0.39), so negative summary values must match."""
    summary = {"cliffs_delta": -0.39374437085808006}
    assert rq1.unexplained_numbers(summary, "delta=-0.39 (medium)") == []
    assert rq1.unexplained_numbers(summary, "delta=-0.41") == ["0.41"]
