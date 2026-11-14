import pytest

from agents_in_the_wild.heuristics.agents import (
    REVIEW_ASSISTANT,
    STRONG,
    WEAK,
    CommitInfo,
    default_markers,
    parse_coauthors,
)


@pytest.fixture(scope="module")
def markers():
    return default_markers()


def strong(hits):
    return [h for h in hits if h.level == STRONG]


def test_parse_coauthors():
    msg = "fix: x\n\nCo-authored-by: Claude <noreply@anthropic.com>\nco-authored-by: A B <a@b.c>"
    assert parse_coauthors(msg) == [("Claude", "noreply@anthropic.com"), ("A B", "a@b.c")]


def test_claude_coauthor_is_strong(markers):
    c = CommitInfo(
        "Jane Doe",
        "jane@example.org",
        "Jane Doe",
        "jane@example.org",
        "chore: bump\n\nCo-authored-by: Claude <noreply@anthropic.com>",
    )
    s = strong(markers.commit_hits(c))
    assert any(h.tool == "claude_code" and h.field == "coauthor_email" for h in s)


def test_claude_footer_is_strong(markers):
    c = CommitInfo(
        "Jane", "jane@example.org", message="feat: y\n\n🤖 Generated with [Claude Code](https://claude.com)"
    )
    assert any(h.field == "message" and h.tool == "claude_code" for h in strong(markers.commit_hits(c)))


def test_human_named_claude_is_weak_only(markers):
    c = CommitInfo(
        "Claude Martin", "claude.martin@gmail.com", "Claude Martin", "claude.martin@gmail.com", "fix"
    )
    hits = markers.commit_hits(c)
    assert not strong(hits)
    assert any(h.level == WEAK and h.tool == "claude_code" for h in hits)


def test_email_match_is_exact_not_substring(markers):
    c = CommitInfo("X", "not-noreply@anthropic.com.evil.org", message="x")
    assert not strong(markers.commit_hits(c))


@pytest.mark.parametrize(
    "name, email, tool",
    [
        ("copilot-swe-agent[bot]", "198982749+Copilot@users.noreply.github.com", "copilot"),
        (
            "devin-ai-integration[bot]",
            "158243242+devin-ai-integration[bot]@users.noreply.github.com",
            "devin",
        ),
        ("google-labs-jules[bot]", "161369871+google-labs-jules[bot]@users.noreply.github.com", "jules"),
        ("claude[bot]", "209825114+claude[bot]@users.noreply.github.com", "claude_code"),
        ("Cursor Agent", "cursoragent@cursor.com", "cursor"),
    ],
)
def test_agent_accounts_are_strong(markers, name, email, tool):
    s = strong(markers.commit_hits(CommitInfo(name, email, message="x")))
    assert any(h.tool == tool for h in s)


def test_generic_login_needs_bot_form(markers):
    # a human GitHub user called "claude" must not count as Claude Code
    c = CommitInfo("claude", "12345+claude@users.noreply.github.com", message="x")
    assert not strong(markers.commit_hits(c))


def test_review_assistant_kind(markers):
    hits = strong(markers.branch_hits("coderabbitai/docstrings") + markers.branch_hits("coderabbit/fix"))
    assert hits and all(h.tool_kind == REVIEW_ASSISTANT for h in hits)
    assert markers.account_for("gemini-code-assist[bot]", "").tool_kind == REVIEW_ASSISTANT


@pytest.mark.parametrize(
    "branch, tool",
    [
        ("codex/fix-build", "codex"),
        ("copilot/fix-123", "copilot"),
        ("claude/issue-7", "claude_code"),
        ("cursor/ci", "cursor"),
    ],
)
def test_branch_prefixes(markers, branch, tool):
    assert [h.tool for h in markers.branch_hits(branch)] == [tool]


def test_human_branch_has_no_marker(markers):
    assert markers.branch_hits("feature/codex-support") == []


def test_copilot_review_suggestion(markers):
    c = CommitInfo(
        "Jane",
        "jane@example.org",
        message=(
            "Apply suggestions from code review\n\n"
            "Co-authored-by: Copilot <175728472+Copilot@users.noreply.github.com>"
        ),
    )
    assert markers.is_copilot_review_suggestion(c)


def test_suggestion_without_copilot_is_not_flagged(markers):
    c = CommitInfo(
        "Jane",
        "jane@example.org",
        message=("Apply suggestions from code review\n\nCo-authored-by: Bob <bob@example.org>"),
    )
    assert not markers.is_copilot_review_suggestion(c)


def test_label_markers(markers):
    assert [h.tool for h in markers.label_hits("ai-generated")] == ["generic"]
    assert markers.label_hits("amp") and not markers.label_hits("example")


def test_copilot_ids_are_distinguished(markers):
    agent = markers.account_for("copilot-swe-agent[bot]", "198982749+Copilot@users.noreply.github.com")
    review = markers.account_for("Copilot", "175728472+Copilot@users.noreply.github.com")
    assert agent.tool == "copilot" and agent.tool_kind == "coding_agent"
    assert review.tool == "copilot_review" and review.tool_kind == REVIEW_ASSISTANT


@pytest.mark.parametrize("subject", ["Update README.md", "Potential fix for pull request finding"])
def test_copilot_reviewer_coauthor_is_suggestion(markers, subject):
    c = CommitInfo(
        "Jane",
        "jane@example.org",
        message=f"{subject}\n\nCo-authored-by: Copilot <175728472+Copilot@users.noreply.github.com>",
    )
    assert markers.is_copilot_review_suggestion(c)


def test_copilot_cli_coauthor_is_not_suggestion(markers):
    c = CommitInfo(
        "Jane",
        "jane@example.org",
        message="fix: x\n\nCo-authored-by: Copilot <223556219+Copilot@users.noreply.github.com>",
    )
    assert not markers.is_copilot_review_suggestion(c)
    assert any(h.tool == "copilot" and h.level == STRONG for h in markers.commit_hits(c))


def test_hits_from_record_matches_commit_hits(markers):
    msg = "feat: y\n\nGenerated with [Claude Code](x)\n\nCo-authored-by: Claude <noreply@anthropic.com>"
    c = CommitInfo("Jane", "jane@example.org", "Jane", "jane@example.org", msg)
    from dataclasses import asdict

    rec = {
        "author_name": "Jane",
        "author_email": "jane@example.org",
        "committer_name": "Jane",
        "committer_email": "jane@example.org",
        "subject": "feat: y",
        "coauthors": [list(x) for x in c.coauthors],
        "marker_hits": [asdict(h) for h in markers.commit_hits(c)],
    }
    assert set(markers.hits_from_record(rec)) == set(markers.commit_hits(c))


def test_anthropic_code_agent_by_user_id(markers):
    acc = markers.account_for("anthropic-code-agent[bot]", "242468646+claude@users.noreply.github.com")
    assert acc is not None and acc.tool == "claude_code"
    # the generic login without that id is still not an agent
    assert markers.account_for("claude", "1+claude@users.noreply.github.com") is None
