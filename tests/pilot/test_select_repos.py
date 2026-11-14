import pandas as pd
import pytest

from agents_in_the_wild.pilot.select_repos import parse_url, pilot_order, select


@pytest.mark.parametrize(
    "url, expected",
    [
        ("https://github.com/Owner/Repo", ("Owner", "Repo")),
        ("https://github.com/owner/repo/", ("owner", "repo")),
        ("https://github.com/owner/repo.git", ("owner", "repo")),
        ("http://www.github.com/o/r.js", ("o", "r.js")),
        ("https://gitlab.com/o/r", None),
        ("https://github.com/only-owner", None),
    ],
)
def test_parse_url(url, expected):
    assert parse_url(url) == expected


def _meta(**over):
    row = dict(
        key="o/r",
        listed_duplicate=False,
        status="ok",
        resolved_duplicate=False,
        renamed=False,
        primary_language="Go",
        is_fork=False,
        is_archived=False,
        stars=10,
        name_with_owner="o/r",
        default_branch="main",
        has_pom=False,
        has_build_gradle=False,
        has_build_gradle_kts=False,
        has_go_mod=True,
    )
    row.update(over)
    return row


def test_select_filters_in_order():
    meta = pd.DataFrame(
        [
            _meta(key="a/1", name_with_owner="a/1"),
            _meta(key="a/2", name_with_owner="a/2", stars=9),
            _meta(key="a/3", name_with_owner="a/3", is_archived=True),
            _meta(key="a/4", name_with_owner="a/4", is_fork=True),
            _meta(key="a/5", name_with_owner="a/5", primary_language="Python"),
            _meta(key="a/6", status="unreachable", name_with_owner=None, primary_language=None),
            _meta(key="a/1", listed_duplicate=True, name_with_owner="a/1"),
            _meta(key="b/7", name_with_owner="b/7", primary_language="Java", has_go_mod=False),
        ]
    )
    selected, f = select(meta)
    assert [
        f[k]
        for k in ["listed", "unique", "reachable", "java_or_go", "not_fork", "not_archived", "stars_ge_10"]
    ] == [8, 7, 6, 5, 4, 3, 2]
    assert set(selected["name_with_owner"]) == {"a/1", "b/7"}
    assert (f["selected_go"], f["selected_java"], f["selected_without_root_build_file"]) == (1, 1, 1)


def test_pilot_order_is_deterministic_and_input_order_independent():
    sel = pd.DataFrame([_meta(key=f"o/r{i}", name_with_owner=f"o/r{i}") for i in range(30)])
    a = pilot_order(sel)
    b = pilot_order(sel.sample(frac=1, random_state=1))
    assert a.equals(b)
    assert list(a["rank"]) == list(range(1, 31))
