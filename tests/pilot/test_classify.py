from dataclasses import asdict

from agents_in_the_wild.heuristics.agents import CommitInfo, default_markers
from agents_in_the_wild.pilot.classify import author_type, change_category, scope_filter, threshold_met

HUMAN = ("Jane Doe", "jane@example.org")
CLAUDE = "\n\nCo-authored-by: Claude <noreply@anthropic.com>"
SUGGESTION = (
    "Apply suggestions from code review\n\n"
    "Co-authored-by: Copilot <175728472+Copilot@users.noreply.github.com>"
)


def commit(subject="fix: x", author=HUMAN, body=""):
    m = default_markers()
    ci = CommitInfo(author[0], author[1], author[0], author[1], subject + body)
    return {
        "author_name": author[0],
        "author_email": author[1],
        "subject": subject,
        "marker_hits": [asdict(h) for h in m.commit_hits(ci)],
        "copilot_review_suggestion": m.is_copilot_review_suggestion(ci),
    }


def pr(commits, branch=None, **over):
    base = {
        "commits": commits,
        "own_branch": branch,
        "empty_range": False,
        "has_merge_ref": False,
        "first_commit_author_date": "2026-03-01T10:00:00+00:00",
        "build_ci_hits": [{"path": "pom.xml", "category": "build", "pattern": "pom.xml", "extension": False}],
    }
    base.update(over)
    return base


def test_threshold_variants():
    assert not threshold_met(1, 2, "gt_half") and threshold_met(1, 2, "ge_half")
    assert threshold_met(2, 3, "gt_half") and not threshold_met(0, 0, "ge_half")


def test_agent_branch_makes_apr():
    r = author_type(pr([commit()], branch="codex/fix-ci"), "gt_half")
    assert (r["label"], r["apr_basis"], r["agent_tool"]) == ("apr", "branch", "codex")


def test_first_commit_marker_makes_apr():
    r = author_type(pr([commit(body=CLAUDE), commit(), commit()]), "gt_half")
    assert (r["label"], r["apr_basis"], r["agent_tool"]) == ("apr", "first_commit", "claude_code")


def test_half_of_commits_depends_on_threshold():
    p = pr([commit(), commit(body=CLAUDE)])
    assert author_type(p, "gt_half")["label"] == "mixed"
    assert author_type(p, "ge_half")["label"] == "apr"


def test_copilot_suggestion_alone_is_mixed_not_apr():
    r = author_type(pr([commit(), commit(SUGGESTION)]), "ge_half")
    assert (r["label"], r["mixed_subtype"]) == ("mixed", "copilot_review_suggestion")


def test_bot_author():
    r = author_type(
        pr([commit(author=("dependabot[bot]", "49699333+dependabot[bot]@users.noreply.github.com"))]),
        "gt_half",
    )
    assert r["label"] == "bot"


def test_review_assistant_not_apr():
    r = author_type(pr([commit()], branch="coderabbit/docstrings"), "gt_half")
    assert r["label"] == "review_assistant"


def test_human_with_weak_marker():
    r = author_type(pr([commit(author=("Claude Martin", "cm@example.org"))]), "gt_half")
    assert r["label"] == "hpr" and r["weak_marker"]


def test_scope_filters_in_order():
    assert scope_filter(pr([], empty_range=True, has_merge_ref=True)) == "empty_range"
    assert scope_filter(pr([commit()], has_merge_ref=True)) == "has_merge_ref"
    assert (
        scope_filter(pr([commit()], first_commit_author_date="2025-12-31T23:00:00+00:00")) == "outside_window"
    )
    assert (
        scope_filter(pr([commit()], first_commit_author_date="2026-09-30T22:00:00-05:00")) == "outside_window"
    )
    assert scope_filter(pr([commit()], build_ci_hits=[])) == "not_build_ci"
    assert scope_filter(pr([commit()])) is None


def test_change_category_and_extension_only():
    hits = [
        {"path": "gradlew", "category": "build", "pattern": "gradlew", "extension": True},
        {
            "path": ".github/workflows/a.yml",
            "category": "ci",
            "pattern": ".github/workflows",
            "extension": False,
        },
    ]
    assert change_category({"build_ci_hits": hits})[:2] == ("both", False)
    assert change_category({"build_ci_hits": hits[:1]})[:2] == ("build", True)
