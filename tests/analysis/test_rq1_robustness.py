"""RQ1 robustness: the build/CI-edit response reaches the mixed model as 0/1."""

import shutil

import pytest

from agents_in_the_wild.analysis import rq1
from agents_in_the_wild.analysis import rq1_robustness as rob
from tests.analysis.test_rq1 import synthetic


def test_buildci_response_is_binary_and_drops_unknown_paths():
    df = synthetic()
    df["buildci_changed_review"] = df["buildci_changed_review"].astype(object)
    df.loc[0, "buildci_changed_review"] = None  # follow-up paths unknown
    frame, _ = rq1.model_frame(df, "buildci_changed_review")
    assert set(frame["y"]) == {0, 1}
    assert len(frame) == len(df) - 1


@pytest.mark.skipif(shutil.which("Rscript") is None, reason="Rscript not installed")
def test_buildci_model_fits():
    m = rob.fit(synthetic(), "buildci_changed_review")
    assert rob.author_effect(m)["or"] > 0
    assert m["n_repos"] == 12
