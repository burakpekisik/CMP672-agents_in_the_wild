"""Merge-commit predicate (decision 8): parents decide, the old regex is only a fallback."""

from agents_in_the_wild.common import merge_commits
from agents_in_the_wild.common.merge_commits import is_merge_commit


def test_parent_count_decides():
    assert is_merge_commit(2, "Merge main into feature")
    assert is_merge_commit(3, "octopus")
    assert not is_merge_commit(1, "Merge branch 'main' into x")  # squashed/rewritten: one parent, not a merge
    assert not is_merge_commit(1, "Merge trunk into x")
    assert not is_merge_commit(0, "root commit")


def test_merge_with_any_message_and_extra_edits_is_excluded():
    assert is_merge_commit(2, "Resolve conflicts and bump go.mod")


def test_fallback_regex_when_parent_count_unknown_is_counted():
    merge_commits.STATS.clear()
    assert is_merge_commit(None, "Merge branch 'main' into x")
    assert is_merge_commit(float("nan"), "Merge pull request #1 from a/b")
    assert not is_merge_commit(None, "Merge main into x")  # not covered by the old regex
    assert not is_merge_commit(None, None)
    assert merge_commits.STATS["fallback_regex"] == 4 and merge_commits.STATS["by_parents"] == 0
    is_merge_commit(1, "x")
    assert merge_commits.STATS["by_parents"] == 1


def test_load_parent_counts(tmp_path):
    f = tmp_path / "p.csv"
    f.write_text("repo,number,oid,parent_count\no/r,1,a,2\no/r,1,b,1\n")
    assert merge_commits.load_parent_counts(f) == {"a": 2, "b": 1}
    assert merge_commits.load_parent_counts(tmp_path / "none.csv") == {}
