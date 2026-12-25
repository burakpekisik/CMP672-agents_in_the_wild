"""Flattening and labelling of API data with small synthetic GraphQL nodes."""

from agents_in_the_wild.mining import api_collect
from agents_in_the_wild.mining.api_flatten import (
    api_login,
    ci_state,
    dependency_flags,
    flatten_pr,
)

CLAUDE = "\n\nCo-authored-by: Claude <noreply@anthropic.com>"
SUGGESTION = "\n\nCo-authored-by: Copilot <175728472+Copilot@users.noreply.github.com>"


def gcommit(
    oid,
    subject="fix: x",
    authored="2026-03-01T10:00:00Z",
    name="Jane Doe",
    email="jane@example.org",
    adds=3,
    dels=1,
    extra="",
    login="jane",
):
    return {
        "commit": {
            "oid": oid,
            "committedDate": authored,
            "authoredDate": authored,
            "additions": adds,
            "deletions": dels,
            "messageHeadline": subject,
            "message": subject + extra,
            "author": {"name": name, "email": email, "user": {"login": login}},
            "committer": {"name": name, "email": email, "user": {"login": login}},
        }
    }


def run(name, conclusion, started="2026-03-01T10:05:00Z", status="COMPLETED", wf="CI", dbid=1):
    return {
        "__typename": "CheckRun",
        "name": name,
        "status": status,
        "conclusion": conclusion,
        "startedAt": started,
        "completedAt": started,
        "databaseId": dbid,
        "isRequired": False,
        "checkSuite": {"app": {"slug": "github-actions"}, "workflowRun": {"workflow": {"name": wf}}},
    }


def rollup(*nodes):
    return {"state": "X", "contexts": {"totalCount": len(nodes), "nodes": list(nodes)}}


def conn(nodes):
    return {"totalCount": len(nodes), "pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": nodes}


def pr_node(commits, **over):
    node = {
        "number": 7,
        "title": "Update build",
        "body": "",
        "state": "MERGED",
        "isDraft": False,
        "createdAt": "2026-03-01T12:00:00Z",
        "closedAt": "2026-03-02T12:00:00Z",
        "mergedAt": "2026-03-02T12:00:00Z",
        "merged": True,
        "mergedBy": {"login": "maint", "__typename": "User"},
        "author": {"login": "jane", "__typename": "User"},
        "authorAssociation": "MEMBER",
        "baseRefName": "main",
        "headRefName": "fix/build",
        "headRepository": {"nameWithOwner": "o/r"},
        "additions": 10,
        "deletions": 2,
        "changedFiles": 2,
        "labels": conn([]),
        "comments": {"totalCount": 1},
        "reviewThreads": conn([{"comments": {"totalCount": 2}}, {"comments": {"totalCount": 1}}]),
        "reviews": conn([{"state": "APPROVED", "author": {"login": "maint"}, "bodyLength": 0}]),
        "commits": conn(commits),
        "firstCommit": {
            "nodes": [{"commit": {"oid": commits[0]["commit"]["oid"], "statusCheckRollup": None}}]
        },
        "lastCommit": {
            "nodes": [
                {
                    "commit": {
                        "oid": commits[-1]["commit"]["oid"],
                        "statusCheckRollup": rollup(run("b", "SUCCESS")),
                    }
                }
            ]
        },
    }
    node.update(over)
    return node


def flat(node, scan=None, git=None):
    rec = {"pr": node, "flags": {"commits_truncated": False}, "number": node["number"]}
    return flatten_pr("o/r", rec, git, scan)


def test_api_login_adds_bot_suffix():
    assert api_login({"login": "copilot-swe-agent", "__typename": "Bot"}) == "copilot-swe-agent[bot]"
    assert api_login({"login": "jane", "__typename": "User"}) == "jane"
    assert api_login(None) == ""


def test_human_pr_is_hpr_and_measures():
    c = [
        gcommit("a1"),
        gcommit("a2", authored="2026-03-01T13:00:00Z", adds=5, dels=5),
        gcommit("a3", subject="Merge branch 'main' into fix", authored="2026-03-01T14:00:00Z", adds=900),
    ]
    row = flat(pr_node(c))
    assert row["label"] == "hpr" and row["analysis_group"] == "hpr" and row["excluded_by"] is None
    assert row["followup_commits"] == 1 and row["lines_changed_after"] == 10  # sync merge ignored
    assert row["initial_lines"] == 4
    assert row["time_to_merge_h"] == 24.0
    assert row["review_comments"] == 3 and row["review_threads"] == 2 and row["review_count"] == 1
    assert row["ci_first_state"] == "no_signal" and row["ci_first_pass"] is None
    assert row["ci_last_pass"] == 1
    assert row["buildci_files_changed_review"] is None  # no git data


def test_agent_author_account_is_apr_by_pr_marker():
    c = [gcommit("a1", name="Jane", email="jane@example.org")]
    row = flat(pr_node(c, author={"login": "copilot-swe-agent", "__typename": "Bot"}))
    assert row["label"] == "apr" and row["apr_basis"] == "pr_author" and row["agent_tool"] == "copilot"


def test_branch_prefix_and_footer_markers():
    c = [gcommit("a1")]
    assert flat(pr_node(c, headRefName="codex/fix-build"))["apr_basis"] == "pr_branch"
    assert (
        flat(pr_node(c, body="x\nGenerated with [Claude Code](https://claude.com/claude-code)"))["apr_basis"]
        == "pr_footer"
    )


def test_commit_threshold_gt_vs_ge_half():
    c = [gcommit("a1"), gcommit("a2", extra=CLAUDE)]
    row = flat(pr_node(c))
    assert row["label"] == "mixed" and row["label_ge_half"] == "apr"  # exactly half marked


def test_first_commit_marker_is_apr():
    c = [gcommit("a1", extra=CLAUDE), gcommit("a2"), gcommit("a3")]
    assert flat(pr_node(c))["apr_basis"] == "first_commit"


def test_copilot_review_suggestion_is_mixed_not_apr():
    c = [gcommit("a1"), gcommit("a2", subject="Apply suggestions from code review", extra=SUGGESTION)]
    row = flat(pr_node(c))
    assert row["label"] == "mixed" and row["excluded_by"] == "EC3"


def test_bot_author_ec2_and_draft_ec1_and_open():
    c = [gcommit("a1")]
    row = flat(pr_node(c, author={"login": "dependabot", "__typename": "Bot"}))
    assert row["label"] == "bot" and row["excluded_by"] == "EC2"
    closed_draft = flat(pr_node(c, state="CLOSED", merged=False, mergedAt=None, isDraft=True))
    assert closed_draft["excluded_by"] == "EC1" and closed_draft["time_to_merge_h"] is None
    assert flat(pr_node(c, state="OPEN", closedAt=None))["excluded_by"] == "open"
    assert flat(pr_node(c, createdAt="2025-12-31T23:00:00Z"))["excluded_by"] == "outside_window"


def test_ci_state_rules():
    assert ci_state(None)["state"] == "no_signal"
    assert ci_state(rollup(run("a", "SUCCESS"), run("b", "SKIPPED"), run("c", "NEUTRAL")))["state"] == "pass"
    assert ci_state(rollup(run("a", "SUCCESS"), run("b", "TIMED_OUT")))["state"] == "fail"
    assert ci_state(rollup(run("a", "SUCCESS"), run("b", "CANCELLED")))["state"] == "unresolved"
    assert ci_state(rollup(run("a", None, status="IN_PROGRESS")))["state"] == "unresolved"
    st = {"__typename": "StatusContext", "context": "ci/x", "state": "ERROR", "isRequired": True}
    res = ci_state(rollup(run("a", "SUCCESS"), st))
    assert res["state"] == "fail" and res["failed_status"] == 1 and res["required_failed"] == 1


def test_ci_state_counts_successful_neutral_and_skipped_checks():
    res = ci_state(rollup(run("a", "SKIPPED"), run("b", "NEUTRAL")))
    assert (res["state"], res["succeeded"], res["neutral"], res["skipped"]) == ("pass", 0, 1, 1)
    status = {"__typename": "StatusContext", "context": "ci", "state": "SUCCESS", "isRequired": False}
    assert ci_state(rollup(run("a", "SUCCESS"), status))["succeeded"] == 2
    assert ci_state(None)["succeeded"] == 0


def test_ci_state_uses_latest_attempt_per_check():
    first = run("build", "FAILURE", started="2026-03-01T10:00:00Z", dbid=1)
    rerun = run("build", "SUCCESS", started="2026-03-01T10:30:00Z", dbid=2)
    other_workflow = run("build", "SUCCESS", wf="Other", dbid=3)
    res = ci_state(rollup(first, rerun, other_workflow))
    assert res["state"] == "pass" and res["checks"] == 2 and res["failed_runs"] == 0


def test_buildci_files_changed_in_followups_from_scan():
    c = [gcommit("a1"), gcommit("a2", authored="2026-03-01T13:00:00Z")]
    scan = {
        "changed_paths": ["pom.xml"],
        "changed_path_count": 1,
        "commits": {
            "a1": {"paths": ["pom.xml"], "capped": False},
            "a2": {"paths": [".github/workflows/ci.yml", "src/A.java"], "capped": False},
        },
    }
    row = flat(pr_node(c), scan=scan)
    assert row["buildci_files_changed_review"] == 1 and row["buildci_changed_review"] is True
    assert row["initial_files"] == 1
    del scan["commits"]["a2"]
    assert flat(pr_node(c), scan=scan)["buildci_files_changed_review"] is None


def test_dependency_only_needs_manifest_files_and_title():
    scan = {"changed_paths": ["go.mod", "go.sum"], "changed_path_count": 2}
    assert dependency_flags("chore(deps): bump x from 1 to 2", scan)["dependency_only"] is True
    assert dependency_flags("Fix the build", scan)["dependency_only"] is False
    mixed = {"changed_paths": ["go.mod", "main.go"], "changed_path_count": 2}
    assert dependency_flags("Bump x", mixed)["dependency_only"] is False
    assert dependency_flags("Bump x", None)["dependency_only"] is None


def test_batch_query_contains_aliases_and_rate_limit():
    q = api_collect.batch_query("o", "r", [3, 9])
    assert "rateLimit{cost remaining resetAt}" in q and "p3: pullRequest(number:3)" in q
    assert "p9: pullRequest(number:9)" in q and "isRequired(pullRequestNumber:9)" in q


def test_merge_by_parent_count_not_by_message():
    from agents_in_the_wild.heuristics.agents import default_markers
    from agents_in_the_wild.mining.api_flatten import commit_record

    c = [
        gcommit("a1"),
        gcommit("a2", authored="2026-03-01T13:00:00Z", adds=5, dels=5),
        gcommit("m1", subject="Merge main into fix", authored="2026-03-01T14:00:00Z", adds=900),
        gcommit("m2", subject="Merge branch 'main' into fix", authored="2026-03-01T15:00:00Z", adds=7),
    ]
    rec = {"pr": pr_node(c), "flags": {"commits_truncated": False}, "number": 7}
    parents = {"a1": 1, "a2": 1, "m1": 2, "m2": 1}  # m2 has a merge message but one parent
    row = flatten_pr("o/r", rec, None, None, parent_counts=parents)
    assert row["lines_changed_after"] == 18
    assert row["followup_commits"] == 2  # a2 and m2; m1 is a merge
    node = c[2]
    assert commit_record(node, default_markers(), parents)["is_merge"] is True
    assert commit_record(c[3], default_markers(), parents)["is_merge"] is False
    assert commit_record(c[3], default_markers(), {})["is_merge"] is True  # unknown count: regex fallback
