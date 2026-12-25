"""RQ1 robustness: clustered effects on hand-computed examples, mixed relabelling, random slope."""

import shutil

import numpy as np
import pandas as pd
import pytest

from agents_in_the_wild.analysis import rq1
from agents_in_the_wild.analysis import rq1_robustness as rob
from tests.analysis.test_rq1 import synthetic


def frame(rows):
    return pd.DataFrame(rows, columns=["repo", "group", "v"]).astype({"v": float})


def test_pooled_effect_equals_cliffs_delta():
    d = rob.metric_values(synthetic(), "lines_changed_after", "lines_changed_after")
    out = rob.clustered_effects(d, reps=200, seed=1)
    a, h = d[d["group"] == "apr"]["v"], d[d["group"] == "hpr"]["v"]
    assert out["pooled"]["effect"] == pytest.approx(rq1.cliffs_delta(a, h))
    assert out["pooled"]["lo"] < out["pooled"]["effect"] < out["pooled"]["hi"]


def test_binary_effect_is_the_rate_difference():
    d = rob.metric_values(synthetic(), "merged", "merged")
    rates = d.groupby("group")["v"].mean()
    out = rob.clustered_effects(d, reps=50, seed=1)
    assert out["pooled"]["effect"] == pytest.approx(rates["apr"] - rates["hpr"])


def test_stratified_effect_ignores_between_repository_differences():
    # Within each repository both groups have the same rate; the pooled rates differ by composition only.
    rows = [("a", "apr", 1)] * 90 + [("a", "hpr", 1)] * 10 + [("b", "apr", 0)] * 10 + [("b", "hpr", 0)] * 90
    out = rob.clustered_effects(frame(rows), reps=50, seed=1)
    assert out["pooled"]["effect"] == pytest.approx(0.8)
    assert out["stratified"]["effect"] == pytest.approx(0.0)


def test_mixed_prs_join_the_hpr_group_only_in_the_variant():
    df = synthetic(n_repos=3, per=10)
    df.loc[0, ["label", "excluded_by"]] = ["mixed", "EC3"]
    base, variant = rq1.analysis_set(df), rob.with_mixed_as_hpr(df)
    assert len(variant) == len(base) + 1
    assert variant.loc[0, "group"] == "hpr"
    assert df.loc[0, "label"] == "mixed"


def test_merge_time_from_ready_and_reweighting():
    rows = [("a", "apr", 4.0)] * 3 + [("a", "hpr", 2.0)] + [("b", "apr", 9.0)] + [("b", "hpr", 8.0)] * 9
    d = pd.DataFrame(rows, columns=["repo", "group", "time_to_merge_h"])
    d["number"] = range(len(d))
    d["merged"] = True
    d["merged_at"] = "2026-03-01T10:00:00Z"
    anchors = d[["repo", "number"]].assign(anchor_at="2026-03-01T09:00:00Z")
    out = rob.merge_time(d, anchors, reps=20, seed=1)
    assert out["from_creation"]["median_hpr"] == 8.0
    assert out["from_creation"]["median_hpr_apr_weighted"] == 2.0  # repo a holds three of the four APRs
    assert out["from_ready"]["median_apr"] == 1.0
    assert out["from_ready"]["stratified"]["effect"] == 0.0


def test_require_success_drops_only_passes_without_a_successful_check():
    d = synthetic(n_repos=1, per=4)
    d["ci_last_pass"], d["ci_first_pass"] = [1.0, 1.0, 0.0, np.nan], 1.0
    d["group"] = ["apr", "hpr", "hpr", "hpr"]
    c = d[["repo", "number"]].assign(ci_first_succeeded=1, ci_last_succeeded=[0, 2, 0, 0])
    out, dropped = rob.require_success(d, c)
    assert dropped == {"first": {"apr": 0, "hpr": 0}, "last": {"apr": 1, "hpr": 0}}
    assert out["ci_last_pass"].isna().tolist() == [True, False, False, True]  # the failure keeps its signal
    with pytest.raises(SystemExit):
        rob.require_success(d, c.iloc[1:])


def test_slope_test_is_a_boundary_mixture():
    out = rob.slope_test({"log_lik": -100.0}, {"log_lik": -100.0})
    assert out == {"chi2": 0.0, "p": 1.0}
    assert rob.slope_test({"log_lik": -100.0}, {"log_lik": -90.0})["p"] < 0.001


@pytest.mark.skipif(shutil.which("Rscript") is None, reason="Rscript not installed")
def test_random_slope_recovers_heterogeneous_effect():
    rng = np.random.default_rng(672)
    data = synthetic(n_repos=40, per=200)
    slopes = {r: s for r, s in zip(data["repo"].unique(), rng.normal(0, 1.5, 40), strict=True)}
    logit = 0.2 + (data["group"] == "apr") * data["repo"].map(slopes)
    data["merged"] = rng.random(len(data)) < 1 / (1 + np.exp(-logit))
    m = rob.fit(data, "merged", slope=True)
    assert "(1 + author_type | repo)" in " ".join(np.atleast_1d(m["formula"]))
    assert 1.0 < m["slope_variance"] ** 0.5 < 2.1
    assert rob.slope_test(rob.fit(data, "merged", slope=False), m)["p"] < 0.001
