"""Commit-range logic on a synthetic history.

    default: A - B - M1 - S - C          M1 merges PR 1 (head P1b); S squashes PR 2 (head P2b)
                  \\    /
                   P1a-P1b               PR 1 (merged with a merge commit)
              B - P2a - P2b              PR 2 (squash-merged; its commits are not on the default branch)
                         \\
                          P3a            PR 3, branched from PR 2's branch (stacked): P2a, P2b leak naively
"""

from agents_in_the_wild.pilot.scan.graph import CommitGraph

PARENTS = {
    "C": ["S"], "S": ["M1"], "M1": ["B", "P1b"], "P1b": ["P1a"], "P1a": ["B"], "B": ["A"], "A": [],
    "P2b": ["P2a"], "P2a": ["B"], "P3a": ["P2b"],
}  # fmt: skip
ORDER = ["P3a", "C", "S", "M1", "P1b", "P1a", "P2b", "P2a", "B", "A"]
REFS = {"refs/heads/main": "C", "refs/pr/1": "P1b", "refs/pr/2": "P2b", "refs/pr/3": "P3a"}


def graph():
    return CommitGraph(ORDER, PARENTS, REFS)


def test_containing_and_masks():
    g = graph()
    assert g.containing("P1b") == {"refs/heads/main", "refs/pr/1"}
    assert g.containing("P2a") == {"refs/pr/2", "refs/pr/3"}


def test_first_parent_entry_finds_merge_point():
    g = graph()
    fp = ["C", "S", "M1", "B", "A"]
    entry = g.first_parent_entry(fp)
    assert fp[entry["P1b"]] == "M1" and fp[entry["P1b"] + 1] == "B"
    assert entry["A"] == 4 and "P2a" not in entry


def test_merged_pr_range_uses_pre_merge_base():
    g = graph()
    fp = ["C", "S", "M1", "B", "A"]
    entry = g.first_parent_entry(fp)
    k = entry["P1b"]
    own = g.walk("P1b", lambda c: entry.get(c, -1) >= k + 1)
    assert own == ["P1a", "P1b"]


def test_stacked_pr_excludes_earlier_pr_head():
    g = graph()
    main = g.bit["refs/heads/main"]
    naive = g.walk("P3a", lambda c: bool(g.mask.get(c, 0) & main))
    assert naive == ["P2a", "P2b", "P3a"]  # leaked commits of squash-merged PR 2
    excl = g.mask_of(["refs/pr/1", "refs/pr/2"]) & ~g.mask["P3a"]
    safe = g.walk("P3a", lambda c: bool(g.mask.get(c, 0) & (main | excl)))
    assert safe == ["P3a"]


def test_ref_containing_head_is_not_excluded():
    g = graph()
    # PR 3's head contains PR 2's head: excluding refs/pr/3 for PR 2 would empty its range
    excl = g.mask_of(["refs/pr/3"]) & ~g.mask["P2b"]
    assert excl == 0
