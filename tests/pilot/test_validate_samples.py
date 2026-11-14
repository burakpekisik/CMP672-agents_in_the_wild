import pandas as pd

from agents_in_the_wild import config
from agents_in_the_wild.pilot import validate


def _pop(prefix, n):
    return pd.DataFrame({"pr_url": [f"https://github.com/o/r/pull/{prefix}{i}" for i in range(n)]})


def test_crosscheck_sample_is_stable_when_population_grows(tmp_path, monkeypatch):
    monkeypatch.setattr(validate, "VAL", tmp_path)
    apr, hpr = _pop("1", 60), _pop("2", 60)
    first = validate.crosscheck_sample(apr, hpr)
    grown = pd.concat([apr, _pop("3", 15)], ignore_index=True)  # a rule fix adds APRs
    second = validate.crosscheck_sample(grown, hpr)
    assert set(first["pr_url"]) == set(second["pr_url"])
    assert len(second) == config.LEAKAGE_SAMPLE


def test_crosscheck_sample_replaces_only_prs_that_left(tmp_path, monkeypatch):
    monkeypatch.setattr(validate, "VAL", tmp_path)
    apr, hpr = _pop("1", 60), _pop("2", 60)
    first = validate.crosscheck_sample(apr, hpr)
    gone = first[first["label"] == "apr"]["pr_url"].iloc[0]
    second = validate.crosscheck_sample(apr[apr["pr_url"] != gone], hpr)
    assert gone not in set(second["pr_url"])
    assert len(set(first["pr_url"]) & set(second["pr_url"])) == config.LEAKAGE_SAMPLE - 1
